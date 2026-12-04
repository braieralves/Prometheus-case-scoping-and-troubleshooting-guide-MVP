import io
import json
import os
import shutil
import tarfile
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen

os.environ["PROMETHEUS_GUIDE_AI"] = "off"  # the server test uses the built-in conversation and never calls the model

from escalation import customer_requests, evidence, report, server, vision
from escalation.conversation import Case, Engine

POD = "ama-metrics-5c6d7f8b9-abcde"
RESOURCE_ROOT = "/subscriptions/00000000-1111-2222-3333-444444444444/resourceGroups/evidence"
AKS = RESOURCE_ROOT + "/providers/Microsoft.ContainerService/managedClusters/cluster-one"
ARC = RESOURCE_ROOT + "/providers/microsoft.kubernetes/connectedclusters/cluster-two"
AMW = RESOURCE_ROOT + "/providers/Microsoft.Monitor/accounts/workspace-one"
DCR = RESOURCE_ROOT + "/providers/Microsoft.Insights/dataCollectionRules/rule-one"
DCE = RESOURCE_ROOT + "/providers/Microsoft.Insights/dataCollectionEndpoints/endpoint-one"
FILES = {
    "debugLogs/mdsd_err_%s.log" % POD: "2026-12-01 10:00:00 Response Code: 403 InvalidAccess token=abc123SECRET value\n2026-12-01 10:01:00 ok\n" * 2,
    "debugLogs/%s_addontokenadapter.log" % POD: "time=1 level=info msg=started\nImdsAuthClient failed: 401 Unauthorized\n",
    "debugLogs/%s_promcollector.log" % POD: "ts=1 msg=\"Scrape failed\" target=http://10.0.0.5:8080/metrics err=\"dial tcp 10.0.0.5:8080: connect: connection refused\"\n",
    "debugLogs/nested/MetricsExtensionConsoleDebugLog_%s.log" % POD: "ThrottlingException: ingestion limit exceeded 429 Too Many Requests\n",
    "TroubleshootDump.txt": "ClusterResourceId: '/subscriptions/x/resourceGroups/rg/providers/Microsoft.ContainerService/managedClusters/aks1'\nNo entries with Microsoft-PrometheusMetrics found in the Data Collection Rule\n",
    "cluster/pods.txt": "NAME READY STATUS RESTARTS\n%s   1/2   CrashLoopBackOff   9   2d\nama-metrics-node-xx   2/2   Running   0   2d\n" % POD,
    "cluster/describe.txt": "Last State: Terminated\n  Reason: OOMKilled\n  Exit Code: 137\n",
    "config/ama-metrics-settings-configmap.yaml": "default-scrape-settings-enabled: |-\n  kubelet = true\n  nodeexporter = false\nminimal-ingestion-profile: true\n",
    "azure/dcr.json": json.dumps({"properties": {"dataFlows": [{"streams": ["Microsoft-InsightsMetrics"]}]}}),
    "azure/aks.json": json.dumps({"azureMonitorProfile": {"metrics": {"enabled": False}}}),
    "azure/image.png": b"\x89PNG\r\n\x1a\n\x00\x00\x00binary",
}


def build_zip(files: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


class AnalyzeTests(unittest.TestCase):
    def test_collects_resource_ids_from_every_text_file_before_trimming_logs(self):
        storage = RESOURCE_ROOT + "/providers/Microsoft.Storage/storageAccounts/store/blobServices/default/containers/logs"
        files = {
            "a/cluster.log": AKS + "\n" + "healthy\n" * 100 + "Reason: OOMKilled\n",
            "b/config.json": json.dumps({"workspace": AMW, "endpoint": DCE}).replace("/", "\\/"),
            "c/utf16.txt": ARC.upper().encode("utf-16"),
            "d/duplicate.txt": AKS.lower(),
            "e/other.log": f"GET https://management.azure.com{storage}?api-version=2023-01-01\n",
        }
        with patch.object(evidence, "KEEP_TAIL", 64):
            result = evidence.analyze("resources.zip", build_zip(files))
        self.assertEqual(result.resource_ids, [AKS, AMW, DCE, ARC.upper(), storage])
        self.assertTrue(any(f.hypothesis == "pods" for f in result.findings))

    def test_finds_problems_in_folders_subfolders_and_files(self):
        result = evidence.analyze("debugLogs.zip", build_zip(FILES))
        self.assertEqual(result.files, len(FILES))
        self.assertGreaterEqual(result.folders, 4)
        self.assertEqual(result.unreadable, 0)
        self.assertEqual([(i.path, i.status, i.reason) for i in result.images], [("azure/image.png", "skipped", "ai off")])
        self.assertIn("TroubleshootDump.txt", result.key_files)
        found = {(f.hypothesis, f.severity) for f in result.findings}
        for expected in (("ampls", "CRITICAL"), ("auth", "CRITICAL"), ("custom_target", "WARNING"), ("throttling", "CRITICAL"), ("pods", "CRITICAL"),
                         ("settings", "WARNING"), ("dcr", "CRITICAL")):
            self.assertIn(expected, found)
        titles = {f.title for f in result.findings}
        self.assertIn("The DCR has no Prometheus data flow", titles)
        self.assertIn("Managed Prometheus is disabled in the cluster's Azure Monitor profile", titles)
        self.assertIn("No Prometheus DCR is associated with the cluster", titles)
        ampls = next(f for f in result.findings if f.hypothesis == "ampls")
        self.assertTrue(ampls.evidence[0].startswith("debugLogs/mdsd_err_"))
        self.assertNotIn("abc123SECRET", " ".join(ampls.evidence))
        self.assertIn("token=***", " ".join(ampls.evidence))
        self.assertIn("+", ampls.evidence[-1] + "+")
        self.assertEqual(result.findings[0].severity, "CRITICAL")

    def test_tar_gz_and_single_gz(self):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            data = (ARC + "\nReason: OOMKilled\n").encode()
            info = tarfile.TarInfo("logs/describe.txt")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        result = evidence.analyze("logs.tar.gz", buffer.getvalue())
        self.assertEqual([f.hypothesis for f in result.findings], ["pods"])
        self.assertEqual(result.resource_ids, [ARC])
        import gzip
        single = evidence.analyze("describe.txt.gz", gzip.compress((ARC + "\nBack-off restarting failed container\n").encode()))
        self.assertEqual(single.findings[0].title, "A collector pod is in CrashLoopBackOff")
        self.assertEqual(single.resource_ids, [ARC])

    def test_unsupported_and_oversized_archives_are_rejected(self):
        with self.assertRaises(evidence.EvidenceError):
            evidence.analyze("notes.bin", b"just text")
        original = evidence.MAX_FILES
        evidence.MAX_FILES = 2
        try:
            with self.assertRaises(evidence.EvidenceError):
                evidence.analyze("a.zip", build_zip({"a.txt": "1", "b.txt": "2", "c.txt": "3"}))
        finally:
            evidence.MAX_FILES = original

    def test_several_attached_files_are_analyzed_together_including_plain_text_and_reports(self):
        report_text = "TECHNICAL REPORT\n[CRITICAL] Scrape targets are failing, so their metrics are missing\n  Evidence:\n  * job redis target 10.0.0.5:8080 connection refused\n"
        result = evidence.analyze_files([
            ("mdsd_err_%s.log" % POD, b"2026-12-01 10:00:00 Response Code: 403 InvalidAccess\n"),
            ("technical-report.txt", report_text.encode()),
            ("cluster.json", json.dumps({"id": AKS}).encode()),
            ("logs.zip", build_zip({"describe.txt": "Reason: OOMKilled\n"})),
        ])
        self.assertEqual(result.files, 4)
        titles = {f.title for f in result.findings}
        self.assertIn("Scrape targets are failing, so their metrics are missing", titles)
        self.assertTrue({"ampls", "pods"} <= {f.hypothesis for f in result.findings})
        self.assertEqual(result.resource_ids, [AKS])

    def test_nothing_is_written_to_disk_for_unsafe_names(self):
        before = set(Path(tempfile.gettempdir()).glob("evil*"))
        result = evidence.analyze("x.zip", build_zip({"../../evil.txt": "Reason: OOMKilled\n"}))
        self.assertEqual(result.findings[0].hypothesis, "pods")
        self.assertEqual(set(Path(tempfile.gettempdir()).glob("evil*")), before)


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.original = report.CASES_DIR
        report.CASES_DIR = self.tmp
        self.engine = Engine(report_builder=report.build)
        self.case = Case()
        self.engine.start(self.case)

    def tearDown(self):
        report.CASES_DIR = self.original
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_uploaded_ids_detect_platform_and_persist_in_both_report_formats(self):
        for cluster, platform, label in ((AKS, "aks", "AKS"), (ARC.upper(), "arc", "Azure Arc-enabled Kubernetes")):
            with self.subTest(platform=platform):
                case = Case()
                self.engine.start(case)
                out = self.engine.analyze_archive(case, "resources.zip", build_zip({
                    "nested/cluster.txt": cluster,
                    "azure/resources.json": json.dumps([AMW, DCR, DCE]),
                }))
                self.assertEqual(case.facts["platform"], platform)
                self.assertEqual(case.facts["amw_id"], AMW)
                self.assertEqual(case.facts["dcr_id"], DCR)
                self.assertIn("report", [q["value"] for message in out for q in message["quickReplies"]])
                self.assertEqual(self.engine.summary(case)["clusterId"], cluster)
                self.engine.reply(case, action="report")
                for fmt in ("md", "html"):
                    text = (self.tmp / case.id / f"technical-report.{fmt}").read_text(encoding="utf-8")
                    self.assertIn(label, text)
                    for resource_id in (cluster, AMW, DCR, DCE):
                        self.assertIn(resource_id, text)
                self.assertCountEqual(case.to_dict()["facts"]["resource_ids"], [cluster, AMW, DCR, DCE])

    def test_multiple_uploads_keep_all_ids_without_duplicates(self):
        self.engine.analyze_archive(self.case, "cluster.zip", build_zip({"cluster.txt": AKS}))
        self.engine.analyze_archive(self.case, "monitor.zip", build_zip({"resources.txt": AKS.lower() + "\n" + AMW + "\n" + DCE}))
        self.assertEqual(self.case.facts["resource_ids"], [AKS, AMW, DCE])

    def test_mixed_cluster_types_are_reported_without_guessing_a_platform(self):
        self.engine.analyze_archive(self.case, "mixed.zip", build_zip({"clusters.txt": AKS + "\n" + ARC}))
        self.assertIsNone(self.case.facts["platform"])
        markdown = report.build_markdown(self.case)
        self.assertIn(AKS, markdown)
        self.assertIn(ARC, markdown)

    def test_text_uploads_and_structured_reports_capture_arc_and_other_ids(self):
        for text in (ARC + "\n" + DCE, "TECHNICAL REPORT\n" + ARC + "\n" + DCE + "\n[WARNING] Collector restarted"):
            with self.subTest(text=text):
                case = Case(stage="analysis")
                self.engine.reply(case, text)
                self.assertEqual(case.facts["platform"], "arc")
                self.assertEqual(self.engine.summary(case)["clusterId"], ARC)
                self.assertIn(DCE, report.build_markdown(case))

    def test_upload_gives_a_scope_and_suggestions_not_an_investigation(self):
        self.engine.reply(self.case, "No prometheus data at all on the AKS cluster")
        out = self.engine.analyze_archive(self.case, "debugLogs.zip", build_zip(FILES))
        text = "\n".join(m["text"] for m in out)
        self.assertIn("Evidence analyzed: debugLogs.zip", text)
        self.assertIn("Key files found", text)
        self.assertIn("Troubleshooting scope (from the evidence)", text)
        self.assertIn("[CRITICAL] Data is refused with 403 InvalidAccess", text)
        self.assertIn("Suggestions for the first checks", text)
        self.assertIn("Draft message to the customer", text)
        self.assertIn("Internal wiki:", text)
        self.assertIn("Public docs:", text)
        for investigation in ("Fix:", "updated order of causes", "Start with", "Focus the troubleshooting on"):
            self.assertNotIn(investigation, text)
        self.assertNotIn("abc123SECRET", text)
        self.assertTrue(self.case.findings)
        self.engine.reply(self.case, action="report")
        markdown = (self.tmp / self.case.id / "technical-report.md").read_text(encoding="utf-8")
        self.assertIn("## Evidence reviewed", markdown)
        self.assertNotIn("abc123SECRET", markdown)

    def test_suggestions_point_to_the_mdsd_and_collector_logs(self):
        files = {"debuglogs/%s_promcollector.log" % POD: 'ts=1 msg="Scrape failed" target=http://10.0.0.5:8080/metrics err="dial tcp 10.0.0.5:8080: connect: connection refused"\n'}
        self.engine.reply(self.case, "Custom redis metrics are missing on AKS, default metrics are fine")
        text = "\n".join(m["text"] for m in self.engine.analyze_archive(self.case, "debuglogs.zip", build_zip(files)))
        self.assertIn("cat /opt/microsoft/linuxmonagent/mdsd.err", text)
        self.assertIn("mdsd.info and mdsd.warn", text)
        self.assertIn("kubectl logs <ama-metrics pod> -n kube-system -c prometheus-collector", text)

    def test_attached_files_wait_for_the_engineers_next_message(self):
        self.engine.reply(self.case, "No prometheus data at all on the AKS cluster")
        before = len(self.case.transcript)
        self.assertEqual(self.case.findings, [])
        out = self.engine.reply(self.case, "please review these", files=[("debugLogs.zip", build_zip(FILES)), ("notes.txt", b"Reason: OOMKilled\n")])
        self.assertTrue(self.case.findings)
        self.assertIn("Evidence analyzed: debugLogs.zip, notes.txt", out[0]["text"])
        self.assertEqual(self.case.transcript[before]["text"], "please review these\nAttached: debugLogs.zip, notes.txt")

    def test_the_case_scope_follows_the_das_scoping_template_and_fills_in_with_the_evidence(self):
        def scope_of(out):
            return next(m["text"] for m in out if "DASScopingTemplate" in m["text"])

        out = self.engine.reply(self.case, "Custom redis_up metrics are missing on AKS, default metrics are fine")
        self.assertFalse(any("DASScopingTemplate" in m["text"] for m in out), "the scope is only shown when the engineer asks for it")
        self.assertIn("scope", [q["value"] for q in out[-1]["quickReplies"]])
        first = scope_of(self.engine.reply(self.case, action="scope"))
        headings = ["#[BEGIN DASScopingTemplate]", "1. Problem Statement", "What is the issue", "Where (resources)", "When the issue start", "Start:", "Who is requesting support",
                    "2. Support Boundaries & Success Criteria", "3. Business Impact", "4. Troubleshooting Data", "#[END DASScopingTemplate]"]
        positions = [first.index(heading) for heading in headings]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("**1. Problem Statement**\n**What is the issue**", first)
        for bold in ("**Where (resources)**", "**When the issue start**", "**Who is requesting support**", "**2. Support Boundaries & Success Criteria**", "**3. Business Impact**", "**4. Troubleshooting Data**"):
            self.assertIn(bold, first)
        self.assertTrue(first.startswith("**Case scope") or "use all the suggestions provided" in first, "the engineer is told to use all the suggestions")
        self.assertIn("To confirm with the customer: the cluster resource ID", first)
        self.assertIn("Nothing received yet.", first)
        self.assertIn("redis_up", first)
        out = self.engine.reply(self.case, "please review these", files=[("debugLogs.zip", build_zip(FILES))])
        self.assertFalse(any("DASScopingTemplate" in m["text"] for m in out))
        filled = scope_of(self.engine.reply(self.case, action="scope"))
        self.assertIn("AKS cluster: /subscriptions/x/resourceGroups/rg/providers/Microsoft.ContainerService/managedClusters/aks1", filled)
        self.assertIn("[CRITICAL] Data is refused with 403 InvalidAccess", filled)
        self.assertIn("Problems logged between", filled)
        self.assertNotIn("Nothing received yet.", filled)
        self.engine.reply(self.case, action="report")
        markdown = (self.tmp / self.case.id / "technical-report.md").read_text(encoding="utf-8")
        self.assertIn("## Case scope (DAS scoping template)", markdown)
        self.assertIn("#[BEGIN DASScopingTemplate]", markdown)

    def test_the_steps_in_the_sidebar_follow_the_conversation(self):
        self.assertEqual(self.engine.summary(self.case)["steps"], [])
        self.engine.reply(self.case, "Custom redis_up metrics are missing on AKS, default metrics are fine")
        self.assertEqual(self.engine.summary(self.case)["steps"], ["issue", "scenario", "plan"])
        self.engine.reply(self.case, action="scope")
        self.assertEqual(self.engine.summary(self.case)["steps"], ["issue", "scenario", "plan", "scope"], "the report is not a step unless it was generated")
        files_first = Case()
        self.engine.start(files_first)
        self.engine.reply(files_first, "Nothing arrives in the workspace on AKS", files=[("debugLogs.zip", build_zip(FILES))])
        self.assertEqual(self.engine.summary(files_first)["steps"], ["files", "issue", "scenario", "plan"])
        self.assertEqual(files_first.stage, "analysis")
        self.engine.reply(files_first, action="report")
        self.assertEqual(self.engine.summary(files_first)["steps"][-1], "report")

    def test_every_option_stays_available_in_any_order_until_a_new_case_is_started(self):
        self.engine.reply(self.case, "No prometheus data at all on the AKS cluster")
        for action in ("scope", "report", "checklist", "report", "scope", "checklist", "scope"):
            out = self.engine.reply(self.case, action=action)
            values = [q["value"] for q in out[-1]["quickReplies"]]
            self.assertTrue({"scope", "report", "checklist"} <= set(values), (action, values))
        self.assertTrue(self.case.reported)
        out = self.engine.reply(self.case, "How do I fix this?")
        self.assertTrue({"scope", "report", "checklist"} <= {q["value"] for q in out[-1]["quickReplies"]})
        self.engine.reply(self.case, action="restart")
        self.assertEqual((self.case.stage, self.case.reported, self.case.steps), ("understanding", False, []))

    def test_known_issues_are_suggested_with_the_likely_causes(self):
        text = "\n".join(m["text"] for m in self.engine.reply(self.case, "No Prometheus data from the AKS cluster since the upgrade"))
        self.assertIn("Known issues:", text)
        self.assertIn("workitems/edit/", text)
        self.assertNotIn("Seen before in AVA posts", text)

    def test_a_dashboard_screenshot_gets_the_har_file_suggestion(self):
        dashboard = "A Grafana dashboard where nearly all panels show No data."

        def analysis(images):
            return [vision.ImageResult(path, "analyzed", dashboard, "No data") for path, _data, _mime in images]

        png = b"\x89PNG\r\n\x1a\n" + b"fake-image-data"
        with patch.object(vision, "analyze_images", analysis):
            out = self.engine.reply(self.case, "cx cannot see data in grafana dashboard", files=[("panel.png", png)])
        text = "\n".join(m["text"] for m in out)
        self.assertIn("Dashboard screenshot: collect a HAR file", text)
        self.assertIn("A HAR file recorded in the browser while the dashboard loads", text)
        scope = next(m["text"] for m in self.engine.reply(self.case, action="scope") if "DASScopingTemplate" in m["text"])
        self.assertIn("HAR file", scope)
        terminal = Case()
        self.engine.start(terminal)
        with patch.object(vision, "analyze_images", lambda images: [vision.ImageResult(p, "analyzed", "A terminal with a 403 error.", "403") for p, _d, _m in images]):
            other = "\n".join(m["text"] for m in self.engine.reply(terminal, "No data at all on AKS", files=[("t.png", png)]))
        self.assertNotIn("collect a HAR file", other)

    def test_the_message_for_the_customer_follows_the_scenario_and_leaves_out_what_is_known(self):
        def message(text, files=None, platform_note=""):
            case = Case()
            self.engine.start(case)
            self.engine.reply(case, text, files=files)
            return customer_requests.first_message(case)

        everything = message("No Prometheus data at all in the workspace of the AKS cluster")
        self.assertIn("why no Prometheus metrics arrive", everything)
        self.assertIn("TroubleshootError.ps1", everything)
        self.assertNotIn("Which exact metric(s) or job(s) are missing", everything)
        self.assertNotIn("custom scrape configuration", everything)
        partial = message("Only the node metrics are missing on AKS, other jobs are fine")
        self.assertIn("why some of the default Prometheus metrics are missing", partial)
        custom = message("The custom redis_up metric is missing on AKS, default metrics are fine")
        self.assertIn("why the custom Prometheus metrics are missing", custom)
        self.assertIn("custom scrape configuration", custom)
        self.assertNotIn("TroubleshootError.ps1", custom)
        self.assertNotIn("Which exact metric(s) or job(s) are missing", custom, "the metric is already named")
        known = Case()
        self.engine.start(known)
        self.engine.reply(known, f"No data at all on the cluster {AKS} and workspace {AMW}")
        text = customer_requests.first_message(known)
        self.assertNotIn("the cluster resource ID (Portal", text)
        self.assertNotIn("The resource ID of the Azure Monitor workspace", text)

    def test_the_engineer_can_ask_for_things_in_their_own_words(self):
        self.engine.reply(self.case, "No prometheus data at all on the AKS cluster")
        cases = {
            "generate the scope in HTML to paste in DFM": ("<p style=", "background-color:yellow"),
            "can you give me the scope": ("#[BEGIN DASScopingTemplate]", None),
            "show me the checklist": ("Evidence checklist for this case", None),
            "what do I need to ask the customer?": ("Evidence checklist for this case", None),
            "write the email to the customer": ("Draft message to the customer", None),
            "I need the technical report": ("technical report is ready", None),
        }
        for command, (expected, also) in cases.items():
            with self.subTest(command=command):
                text = "\n".join(m["text"] for m in self.engine.reply(self.case, command))
                self.assertIn(expected, text)
                if also:
                    self.assertIn(also, text)
        self.assertEqual(self.case.issue_texts, ["No prometheus data at all on the AKS cluster"], "requests for output are not part of the issue")

    def test_the_ai_can_show_the_scope_the_checklist_or_the_message_for_any_wording(self):
        from escalation import brain as brain_module
        import json as json_module

        def model_for(action, **extra):
            return lambda prompt: json_module.dumps({"reply": "Here you go.", "understanding": {"scenario": "all_default", "confidence": "high"}, "action": action, **extra})

        for action, extra, expected in (("show_scope", {"format": "html"}, "<p style="), ("show_scope", {}, "#[BEGIN DASScopingTemplate]"),
                                        ("show_checklist", {}, "Evidence checklist for this case"), ("show_requests", {}, "Draft message to the customer")):
            with self.subTest(action=action, extra=extra):
                engine = Engine(report_builder=report.build, brain=brain_module.Brain(model_for(action, **extra)))
                case = Case(stage="analysis", scenario="all_default")
                out = engine.reply(case, "I need this to paste in DFM, please, as complete as possible, with everything we already know about the whole case and a bit more")
                self.assertIn(expected, "\n".join(m["text"] for m in out))
                self.assertEqual(case.issue_texts, [], "a request for output is not part of the issue")

    def test_scope_checklist_and_message_follow_the_case_and_never_the_same_default(self):
        def build(text, **facts):
            case = Case()
            self.engine.start(case)
            self.engine.reply(case, text)
            scope = next(m["text"] for m in self.engine.reply(case, action="scope") if "DASScopingTemplate" in m["text"])
            checklist = self.engine.reply(case, action="checklist")[0]["text"]
            return scope, checklist, customer_requests.first_message(case)

        nothing = build("No Prometheus data at all in the workspace of the AKS cluster")
        custom = build("The custom redis_up metric is missing on AKS, default metrics are fine")
        partial = build("Only the node metrics are missing on AKS, other jobs are fine")
        for position in range(3):
            self.assertEqual(len({nothing[position], custom[position], partial[position]}), 3)
        self.assertIn("the default jobs (kubelet, cadvisor, node, kube-state-metrics) report up = 1", nothing[0])
        self.assertIn("redis_up are queryable in the Azure Monitor workspace and the custom job reports up = 1", custom[0])
        self.assertIn("the customer's application and exporters", custom[0])
        self.assertNotIn("the customer's application and exporters", nothing[0])
        self.assertIn("custom scrape", custom[1].lower())
        self.assertNotIn("custom scrape", nothing[1].lower())
        self.assertNotIn("Cloud Shell", custom[0], "the script is not asked for custom metrics")
        self.assertIn("Cloud Shell", nothing[0])

    def test_the_draft_message_comes_after_the_deeper_look(self):
        from escalation import research as lookup
        result = {"ai": False, "summary": "", "analysis": [], "scoping": [], "links": [{"title": "A page", "url": "https://example.test/page"}]}
        with patch.object(lookup, "available", return_value=True), patch.object(lookup, "run", return_value=result):
            case = Case()
            self.engine.start(case)
            plan = "\n".join(m["text"] for m in self.engine.reply(case, "No Prometheus data at all in the workspace of the AKS cluster"))
            self.assertTrue(case.research_pending)
            self.assertNotIn("Draft message to the customer", plan, "the draft waits for the deeper look")
            out = self.engine.research(case)
        self.assertIn("A deeper look at this case", out[0]["text"])
        self.assertIn("Draft message to the customer", out[1]["text"])
        self.assertTrue({"scope", "report", "checklist"} <= {q["value"] for q in out[-1]["quickReplies"]})
        with patch.object(lookup, "available", return_value=True), patch.object(lookup, "run", return_value=None):
            again = Case()
            self.engine.start(again)
            self.engine.reply(again, "No Prometheus data at all in the workspace of the AKS cluster")
            self.assertIn("Draft message to the customer", self.engine.research(again)[0]["text"], "without a deeper look the draft still comes")

    def test_asking_for_the_fix_keeps_to_the_purpose_of_the_guide(self):
        self.engine.reply(self.case, "No prometheus data at all on the AKS cluster")
        for question in ("How do I fix this?", "what is the solution for this case"):
            with self.subTest(question=question):
                out = self.engine.reply(self.case, question)
                self.assertEqual(len(out), 1)
                self.assertIn("does not troubleshoot or resolve the issue", out[0]["text"])

    def test_bad_archive_gives_a_message(self):
        out = self.engine.analyze_archive(self.case, "x.zip", b"not an archive")
        self.assertIn("could not be analyzed", out[0]["text"])

    def test_clean_archive_says_so(self):
        out = self.engine.analyze_archive(self.case, "ok.zip", build_zip({"logs/a.log": "all good\n"}))
        self.assertIn("No known problem pattern", out[0]["text"])

    def test_log_messages_are_kept_complete_and_local_or_in_cluster_errors_do_not_look_like_network_problems(self):
        long_error = '{"level":"error","msg":"Exporting failed","error":"dial tcp 127.0.0.1:55680: connect: connection refused","stacktrace":"%s"}' % ("frame\\n\\t" * 120)
        files = {
            "debuglogs/ama-metrics-node-aaaaa_promcollector.log": long_error + "\nFailed to reach Target Allocator endpoint with HTTPS, retrying in 30s (1/2) - Get \"https://ama-metrics-operator-targets.kube-system.svc.cluster.local:443/scrape_configs\": tls: failed to verify certificate: x509: certificate signed by unknown authority\n",
            "debuglogs/mdsd_info_ama-metrics-node-aaaaa.log": "2026-12-03T16:07:06.5Z: Failed from MCS path [https://global.handler.control.monitor.azure.com][locations/canadacentral/subscriptions/s/resourcegroups/rg/providers/Microsoft.ContainerService/managedClusters/c/agentConfigurations], error from Mcs [Error in SSL handshake]\n",
        }
        out = self.engine.analyze_archive(self.case, "debuglogs.zip", build_zip(files))
        text = "\n".join(m["text"] for m in out)
        self.assertTrue(any(long_error in item for finding in self.case.findings for item in finding["evidence"]), "the log message is kept complete for the report")
        titles = {f["title"] for f in self.case.findings}
        self.assertIn("A TLS error blocks the connection to Azure Monitor", titles)
        self.assertIn("The collector cannot hand its data to the Metrics Extension", titles)
        self.assertNotIn("The agent cannot reach the Azure Monitor endpoints", titles)
        self.assertNotIn("Scrape targets are failing", titles)
        self.assertIn("Troubleshooting scope (from the evidence)", text)
        self.assertIn("mdsd (downloads the configuration and sends the data)", text)

    def test_follow_up_message_quotes_the_evidence_and_asks_for_what_that_cause_needs(self):
        files = {
            "debuglogs/ama-metrics-node-aaaaa_promcollector.log": "2026/12/03 16:08:45 2026-12-03T16:08:45 No configuration present for the AKS resource\n",
            "debuglogs/mdsd_info_ama-metrics-node-aaaaa.log": "2026-12-03T16:07:06.5Z: Failed from MCS path [https://global.handler.control.monitor.azure.com][locations/canadacentral/subscriptions/s/resourcegroups/rg/providers/Microsoft.ContainerService/managedClusters/c/agentConfigurations], error from Mcs [Error in SSL handshake]\n",
            "debuglogs/mdsd_warn_ama-metrics-node-aaaaa.log": "2026-12-03T16:09:26.5Z: Could not obtain configuration from https://global.handler.control.monitor.azure.com after first round of tries. ErrorCode:1310977\n",
        }
        self.engine.analyze_archive(self.case, "debuglogs.zip", build_zip(files))
        message = customer_requests.first_message(self.case)
        self.assertIn("error from Mcs [Error in SSL handshake]", message)
        self.assertIn("expected while the agent cannot download it", message)
        self.assertIn("curl -v https://canadacentral.handler.control.monitor.azure.com", message)
        self.assertIn("TLS inspection", message)
        self.assertNotIn("az monitor data-collection rule association list", message)
        self.assertNotIn("Run the public troubleshooting script", message)

    def test_first_message_before_any_evidence_depends_on_the_likely_causes(self):
        def draft(text):
            case = Case()
            self.engine.start(case)
            self.engine.reply(case, text)
            return customer_requests.first_message(case)

        custom = draft("Custom redis metrics are missing on AKS but the default metrics work")
        everything = draft("No Prometheus data at all in the workspace on AKS, it never worked since we enabled it")
        self.assertNotEqual(custom, everything)
        self.assertIn("please also send", everything)
        self.assertIn("please also send", custom)
        self.assertIn("kubectl get podmonitors.azmonitoring.coreos.com,servicemonitors.azmonitoring.coreos.com -A -o yaml", custom)
        self.assertIn("run for both ama-metrics pods", custom)

        case = Case()
        self.engine.start(case)
        text = "\n".join(m["text"] for m in self.engine.reply(case, "Custom redis metrics are missing on AKS but the default metrics work"))
        self.assertNotIn("paste the results here", text)


class ServerTests(unittest.TestCase):
    def test_upload_endpoint(self):
        tmp = Path(tempfile.mkdtemp())
        original = report.CASES_DIR
        report.CASES_DIR = tmp
        httpd = server.serve(port=0)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            def post(path, data, kind="application/octet-stream"):
                request = Request(f"http://127.0.0.1:{port}{path}", data=data, headers={"Content-Type": kind})
                try:
                    with urlopen(request, timeout=30) as response:
                        return response.status, json.load(response)
                except Exception as error:  # noqa: BLE001
                    return error.code, json.load(error)

            _, first = post("/api/chat", b"{}", "application/json")
            case_id = first["caseId"]
            status, answer = post(f"/api/upload?case={case_id}&name=debugLogs.zip", build_zip(FILES))
            self.assertEqual(status, 200)
            self.assertEqual(answer["attached"], ["debugLogs.zip"])
            self.assertNotIn("messages", answer, "attaching a file does not start the analysis")
            status, answer = post(f"/api/upload?case={case_id}&name=notes.txt", b"Reason: OOMKilled\n")
            self.assertEqual(answer["attached"], ["debugLogs.zip", "notes.txt"])
            status, answer = post(f"/api/upload/remove?case={case_id}&name=notes.txt", b"")
            self.assertEqual(answer["attached"], ["debugLogs.zip"])
            status, answer = post("/api/chat", json.dumps({"caseId": case_id, "message": "scope this case"}).encode(), "application/json")
            self.assertEqual(status, 200)
            self.assertIn("Evidence analyzed", answer["messages"][0]["text"])
            cluster_id = "/subscriptions/x/resourceGroups/rg/providers/Microsoft.ContainerService/managedClusters/aks1"
            self.assertEqual(answer["summary"]["platform"], "AKS")
            self.assertEqual(answer["summary"]["clusterId"], cluster_id)
            saved_case = json.loads((tmp / case_id / "case.json").read_text(encoding="utf-8"))
            self.assertEqual(saved_case["facts"]["resource_ids"], [cluster_id])
            status, answer = post("/api/chat", json.dumps({"caseId": case_id, "message": "again"}).encode(), "application/json")
            self.assertNotIn("Evidence analyzed", "\n".join(m["text"] for m in answer["messages"]), "the files are analyzed once")
            self.assertEqual(post("/api/upload?case=../../x&name=a.zip", b"x")[0], 400)
            self.assertEqual(post(f"/api/upload?case={case_id}&name=a.zip", b"")[0], 400)
        finally:
            httpd.shutdown()
            httpd.server_close()
            report.CASES_DIR = original
            shutil.rmtree(tmp, ignore_errors=True)


_lookup_patch = None


def setUpModule():
    # The deeper look (and with it the order of the draft message) depends on cached documentation: these tests do not.
    global _lookup_patch
    from unittest.mock import patch as _patch
    from escalation import research as _research
    _lookup_patch = _patch.object(_research, "available", return_value=False)
    _lookup_patch.start()


def tearDownModule():
    _lookup_patch.stop()


if __name__ == "__main__":
    unittest.main()
