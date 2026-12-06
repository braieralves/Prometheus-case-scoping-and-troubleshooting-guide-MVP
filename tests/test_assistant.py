import json
import os
import re
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import Request, urlopen

os.environ["PROMETHEUS_GUIDE_AI"] = "off"  # these tests use the built-in conversation and never call the model

from escalation import analyzer, mdhtml, report, server
from escalation.conversation import Case, Engine
from escalation.extract import classify, extract
from escalation.knowledge import playbook
from escalation.reasoning import rank

FIXTURE = Path(__file__).parent / "fixtures" / "sample-technical-report.txt"
AKS = "/subscriptions/00000000-1111-2222-3333-444444444444/resourceGroups/rg-aks/providers/Microsoft.ContainerService/managedClusters/aks-demo"
AMW = "/subscriptions/00000000-1111-2222-3333-444444444444/resourceGroups/prometheus-rg/providers/microsoft.monitor/accounts/amw-demo"


def texts(messages):
    return "\n".join(m["text"] for m in messages)


class PlaybookTests(unittest.TestCase):
    def test_every_reference_resolves(self):
        book = playbook()
        for hyp in book["hypotheses"]:
            for key in hyp["wiki"]:
                self.assertIn(key, book["wiki"], f"{hyp['id']} -> wiki {key}")
            for key in hyp["docs"]:
                self.assertIn(key, book["public_docs"], f"{hyp['id']} -> doc {key}")
            for issue in hyp["known_issues"]:
                self.assertIn(issue, book["known_issues"], f"{hyp['id']} -> known issue {issue}")
            for scenario in hyp["weights"]:
                self.assertIn(scenario, book["scenarios"])
        for doc in book["public_docs"].values():
            self.assertRegex(doc["url"], r"^https://(learn\.microsoft\.com/en-us/|prometheus\.io/docs/|github\.com/Azure/prometheus-collector/)")
        for rule in book["analysis_map"]:
            if rule["hypothesis"]:
                self.assertIn(rule["hypothesis"], {h["id"] for h in book["hypotheses"]})
            re.compile(rule["match"])
        for group in book["customer_requests"]:
            for key in group.get("wiki", []):
                self.assertIn(key, book["wiki"], f"{group['id']} -> wiki {key}")
            for key in group.get("docs", []):
                self.assertIn(key, book["public_docs"], f"{group['id']} -> doc {key}")

    def test_the_scenarios_are_defined(self):
        self.assertEqual(set(playbook()["scenarios"]), {"all_default", "partial_default", "custom", "quota", "ingestion"})


class ExtractTests(unittest.TestCase):
    def test_resource_ids_metrics_and_flags(self):
        found = extract(f"Cluster {AKS} sends to {AMW}. redis_up and `node_cpu_seconds_total` are missing since the upgrade, private cluster with AMPLS, got 403 InvalidAccess")
        self.assertEqual(found.aks_id, AKS)
        self.assertEqual(found.amw_id, AMW)
        self.assertIn("redis_up", found.metrics)
        self.assertIn("node_cpu_seconds_total", found.metrics)
        for flag in ("private_network", "ampls", "error_403", "after_change"):
            self.assertIn(flag, found.flags)

    def test_negation_is_respected(self):
        found = extract("Custom redis metrics missing. Private cluster, no AMPLS and not using a proxy. node_cpu_seconds_total looks fine")
        self.assertIn("private_network", found.flags)
        self.assertNotIn("ampls", found.flags)
        self.assertNotIn("firewall_proxy", found.flags)
        self.assertNotIn("node_job", found.flags)
        self.assertIn("node_job", extract("node_cpu_seconds_total is missing everywhere").flags)

    def test_healthy_metrics_are_not_treated_as_missing(self):
        found = extract("redis_up is missing in Grafana but node_cpu_seconds_total looks fine")
        self.assertEqual(found.metrics, ["redis_up"])
        self.assertEqual(found.healthy_metrics, ["node_cpu_seconds_total"])
        self.assertIn("default_ok", found.flags)

    def test_default_metrics_flowing_demotes_pipeline_causes_for_custom_cases(self):
        flags = extract("Custom redis exporter metrics missing, private cluster with a firewall, default metrics are fine").flags
        ranking = [r.id for r in rank("custom", flags)]
        self.assertEqual(ranking[0], "custom_target")
        self.assertNotIn("ampls", ranking[:3])

    def test_classification_of_the_three_scenarios(self):
        self.assertEqual(classify("There is no data at all, the workspace is empty and nothing arrives").scenario, "all_default")
        self.assertEqual(classify("Only the node job is gone, the other jobs are fine, some metrics missing").scenario, "partial_default")
        self.assertEqual(classify("Our custom redis exporter metrics from a PodMonitor are not showing up").scenario, "custom")


class RankingTests(unittest.TestCase):
    def test_signals_change_the_ranking(self):
        self.assertEqual(rank("all_default", {"ampls", "error_403"})[0].id, "ampls")
        self.assertEqual(rank("partial_default", {"node_job"})[0].id, "node_tls")
        self.assertEqual(rank("partial_default", {"labels_missing"})[0].id, "ksm_labels")
        self.assertEqual(rank("custom", {"podmonitor"})[0].id, "custom_cfg")
        self.assertEqual(rank("partial_default", {"intermittent"})[0].id, "throttling")


class AnalyzerTests(unittest.TestCase):
    def test_parses_findings_ids_and_status(self):
        parsed = analyzer.parse_report(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(parsed.aks_id, AKS)
        self.assertEqual(parsed.amw_id, AMW)
        self.assertEqual(parsed.status, "Complete")
        titles = {(f.severity, f.title) for f in parsed.findings}
        self.assertIn(("CRITICAL", "Scrape targets are failing, so their metrics are missing"), titles)
        self.assertEqual(len(parsed.findings), 6)
        scrape = next(f for f in parsed.findings if f.severity == "CRITICAL")
        self.assertEqual(scrape.hypothesis, "custom_target")
        self.assertTrue(any("connection refused" in e for e in scrape.evidence))
        evidence = analyzer.evidence_by_hypothesis(parsed)
        self.assertIn("custom_target", evidence)
        self.assertIn("throttling", evidence)

    def test_rejects_plain_text(self):
        self.assertFalse(analyzer.looks_like_report("my metrics are missing since yesterday"))
        self.assertFalse(analyzer.looks_like_troubleshoot_dump("my metrics are missing since yesterday"))

    def test_parses_the_public_troubleshooting_script_output(self):
        dump = (f"ClusterResourceId: '{AKS}'\nChecking resource group details...\n"
                "AKS Cluster ResourceId: 'x has Managed Prometheus enabled in the AKS-RP\n"
                "No entries with Microsoft-PrometheusMetrics found in the Data Collection Rule\n"
                "ama-metrics replicaset pods not scheduled or failed to schedule.\n")
        self.assertTrue(analyzer.looks_like_troubleshoot_dump(dump))
        parsed = analyzer.parse_any(dump)
        self.assertEqual(parsed.aks_id, AKS)
        severities = {(f.severity, f.hypothesis) for f in parsed.findings}
        self.assertEqual(severities, {("INFO", ""), ("CRITICAL", "dcr"), ("CRITICAL", "pods")})
        self.assertEqual(set(analyzer.evidence_by_hypothesis(parsed)), {"dcr", "pods"})


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.original = report.CASES_DIR
        report.CASES_DIR = self.tmp
        self.engine = Engine(report_builder=report.build)
        self.case = Case()

    def tearDown(self):
        report.CASES_DIR = self.original
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_description_goes_straight_to_scope_how_to_start_and_the_customer_message(self):
        out = self.engine.start(self.case)
        self.assertIn("What did the customer report", texts(out))
        out = self.engine.reply(self.case, "The customer says only the node metrics are missing in Grafana since the AKS upgrade. Other jobs are fine.")
        text = texts(out)
        self.assertEqual((self.case.scenario, self.case.stage, self.case.facts["platform"]), ("partial_default", "analysis", "aks"))
        self.assertIn("Scenario: **Partial default metrics missing**", text)
        self.assertIn("Most likely causes", text)
        self.assertIn("1. ", text)
        self.assertIn("node job", text.lower())
        self.assertIn("Internal wiki:", text)
        self.assertIn("Public docs:", text)
        self.assertIn("Draft message to the customer", text)
        self.assertIn("TroubleshootError.ps1", text)
        self.assertNotIn("az k8s-extension show", text)
        self.assertNotIn("Request from the customer", text)
        self.assertIn("report", [q["value"] for q in out[-1]["quickReplies"]])
        self.assertLess(len(text), 8000)
        out = self.engine.reply(self.case, action="report")
        self.assertIn("/api/report?case=", texts(out))
        markdown = (self.tmp / self.case.id / "technical-report.md").read_text(encoding="utf-8")
        for section in ("## Case summary", "## Most likely causes", "## Draft message to the customer"):
            self.assertIn(section, markdown)
        for removed in ("## Scope", "## Ask the customer", "## References", "Request from the customer", "Architecture reference", "Escalation guidance"):
            self.assertNotIn(removed, markdown)
        self.assertLess(len(markdown), 12000)
        self.assertIn("Missing Prometheus Metrics for Only Node Scrape Job", markdown)
        self.assertIn("https://learn.microsoft.com/en-us/azure/azure-monitor/containers/", markdown)
        html = (self.tmp / self.case.id / "technical-report.html").read_text(encoding="utf-8")
        self.assertIn("<h2>Case summary</h2>", html)
        self.assertIn("<pre><code>Hello, thank you for the details", html)

    def test_the_first_message_for_the_customer_is_short_and_numbered(self):
        self.engine.start(self.case)
        text = texts(self.engine.reply(self.case, "No prometheus data at all in the workspace of the AKS cluster"))
        message = text.split("Draft message to the customer**", 1)[1].split("```text\n", 1)[1].split("\n```", 1)[0]
        numbered = [line for line in message.splitlines() if line[:2].strip(".").isdigit() or line[:3].strip(".").isdigit()]
        self.assertTrue(5 <= len(numbered) <= 8, numbered)
        self.assertIn("TroubleshootError.ps1 -ClusterResourceId", message)
        self.assertIn("TroubleshootDump.txt", message)
        self.assertIn("debugLogs.zip", message)
        self.assertIn("the cluster resource ID", message)
        self.assertIn("Thank you!", message)
        dump = "No entries with Microsoft-PrometheusMetrics found in the Data Collection Rule\nama-metrics daemonset pod not scheduled or failed to schedule."
        out = self.engine.reply(self.case, dump)
        self.assertIn("2 critical", texts(out))
        self.assertIn("No Prometheus DCR is associated with the cluster", texts(out))

    def test_arc_cases_do_not_get_the_aks_only_script(self):
        self.engine.start(self.case)
        text = texts(self.engine.reply(self.case, "No prometheus data at all on an Arc-enabled Kubernetes cluster"))
        self.assertIn("the script supports AKS only", text)
        self.assertIn("kubectl get pods -n kube-system", text)
        self.assertIn("connected cluster resource ID", text)
        self.assertNotIn("TroubleshootError.ps1 -ClusterResourceId", text)

    def test_unknown_platform_lists_both_variants(self):
        self.engine.start(self.case)
        text = texts(self.engine.reply(self.case, "We enabled Managed Prometheus but there is no data in the workspace at all"))
        self.assertNotIn("Could you paste", text)
        for expected in ("AKS: the cluster resource ID", "Arc-enabled Kubernetes: the connected cluster resource ID", "TroubleshootError.ps1", "the script supports AKS only",
                         "The resource ID of the Azure Monitor workspace"):
            self.assertIn(expected, text)

    def test_the_full_checklist_is_one_button_away(self):
        self.engine.start(self.case)
        out = self.engine.reply(self.case, "We enabled Managed Prometheus on Arc-enabled Kubernetes but there is no data at all")
        self.assertIn("checklist", [q["value"] for q in out[-1]["quickReplies"]])
        text = texts(self.engine.reply(self.case, action="checklist"))
        for expected in ("Evidence checklist for this case", "Essentials", "az connectedk8s show", "az monitor data-collection rule association list", "DCR, DCR association or DCE"):
            self.assertIn(expected, text)
        self.assertNotIn("Resource identifiers", text, "the checklist follows the causes of this case, not the generic list of everything")

    def test_an_unclear_description_still_gets_a_plan_with_a_way_to_switch_scenario(self):
        self.engine.start(self.case)
        out = self.engine.reply(self.case, "metrics are missing")
        self.assertEqual(self.case.stage, "analysis")
        self.assertTrue(self.case.guessed)
        switch = [q["value"] for q in out[-1]["quickReplies"] if q["value"].startswith("scenario:")]
        self.assertEqual(len(switch), 4)
        guess = self.case.scenario
        out = self.engine.reply(self.case, action=switch[0])
        self.assertNotEqual(self.case.scenario, guess)
        self.assertFalse(self.case.guessed)
        self.assertNotIn("scenario:", str([q["value"] for q in out[-1]["quickReplies"]]))

    def test_dont_know_says_what_to_find_out_and_points_to_asc(self):
        self.engine.start(self.case)
        for answer in ("I don't know", "not sure"):
            out = self.engine.reply(self.case, answer)
            text = texts(out)
            self.assertIn("find out from the customer", text)
            self.assertIn("sum(up) by (cluster, job)", text)
            self.assertIn("ASC (Azure Monitor Workspace > Query Prometheus Endpoint)", text)
            self.assertEqual(self.case.stage, "understanding")
        out = self.engine.reply(self.case, "Our custom redis exporter metrics are missing on AKS")
        self.assertEqual(self.case.stage, "analysis")

    def test_arc_is_detected_from_the_issue_text(self):
        self.engine.start(self.case)
        self.engine.reply(self.case, "Arc-enabled Kubernetes customer, no prometheus data at all")
        self.assertEqual(self.case.facts["platform"], "arc")

    def test_custom_metrics_start_with_the_asc_check_when_default_metrics_are_unknown(self):
        self.engine.start(self.case)
        text = texts(self.engine.reply(self.case, "Our custom redis exporter metrics are missing on AKS, scraped through a PodMonitor"))
        self.assertEqual(self.case.scenario, "custom")
        self.assertIn("A general collection problem can't be ruled out yet", text)
        self.assertIn("ASC (Azure Monitor Workspace > Query Prometheus Endpoint)", text)
        self.assertIn("The custom scrape configuration", text)
        self.assertNotIn("Are the default metrics", text)

    def test_custom_metrics_with_working_default_metrics(self):
        self.engine.start(self.case)
        text = texts(self.engine.reply(self.case, "Custom redis_up metric is missing on AKS but node_cpu_seconds_total looks fine"))
        self.assertEqual(self.case.facts["default_status"], "ok")
        self.assertIn("Default metrics are flowing", text)
        self.assertNotIn("can't be ruled out", text)

    def test_known_issues_are_suggested_with_the_causes_and_the_two_network_pages_are_always_there(self):
        self.engine.start(self.case)
        text = texts(self.engine.reply(self.case, "Our custom redis metrics are missing on an AKS cluster, scraped with a PodMonitor"))
        self.assertIn("known issues:", text.lower())
        self.engine.reply(self.case, action="report")
        markdown = (self.tmp / self.case.id / "technical-report.md").read_text(encoding="utf-8")
        self.assertIn("Known issues:", markdown)
        for content in (text, markdown):
            self.assertIn("[Missing Logs and Metrics in Container Insights and Prometheus - Firewall rules - Overview](https://dev.azure.com/supportability/AzureMonitor/_wiki/wikis/AzureMonitor.wiki/1521294/Missing-Logs-and-Metrics-in-Container-Insights-and-Prometheus-Firewall-rules)", content)
            self.assertIn("[Missing Logs and Metrics in Container Insights and Prometheus using AMPLS - Overview](https://dev.azure.com/Supportability/AzureMonitor/_wiki/wikis/AzureMonitor.wiki/1522655/Missing-Logs-and-Metrics-in-Container-Insights-and-Prometheus-using-AMPLS)", content)

    def test_custom_case_and_report_analysis(self):
        self.engine.start(self.case)
        self.engine.reply(self.case, f"Our custom redis exporter metrics are missing on AKS, scraped through a ConfigMap job, default metrics are fine. {AKS} {AMW}")
        self.assertEqual(self.case.stage, "analysis")
        out = self.engine.reply(self.case, FIXTURE.read_text(encoding="utf-8"))
        text = texts(out)
        self.assertIn("1 critical, 2 warning, 3 informational", text)
        self.assertIn("Scrape targets are failing", text)
        self.assertIn("Suggestions for the first checks", text)
        self.assertNotIn("updated order of causes", text)
        self.assertNotIn("Next steps:", text)
        ranking = rank("custom", self.case.flags, self.case.evidence)
        self.assertEqual(ranking[0].id, "custom_target")
        self.engine.reply(self.case, action="report")
        markdown = (self.tmp / self.case.id / "technical-report.md").read_text(encoding="utf-8")
        self.assertIn("## Evidence reviewed", markdown)
        self.assertIn("Scrape targets are failing", markdown)

    def test_new_information_can_change_the_top_suspect(self):
        self.engine.start(self.case)
        self.engine.reply(self.case, "No data at all after enabling Managed Prometheus")
        out = self.engine.reply(self.case, "The customer just told me mdsd.err shows Response Code: 403 InvalidAccess and they use AMPLS")
        self.assertIn("Private Link Scope", texts(out))

    def test_restart(self):
        self.engine.start(self.case)
        self.engine.reply(self.case, "custom metrics missing")
        out = self.engine.reply(self.case, action="restart")
        self.assertEqual(self.case.stage, "understanding")
        self.assertIn("What did the customer report", texts(out))


class MarkdownTests(unittest.TestCase):
    def test_converts_tables_lists_code_and_links(self):
        out = mdhtml.convert("# T\n\n| a | b |\n|---|---|\n| 1 | [x](https://e.com) |\n\n- one\n- `two`\n\n```\ncode <b>\n```\n")
        self.assertIn("<table>", out)
        self.assertIn('<a href="https://e.com"', out)
        self.assertIn("<li><code>two</code></li>", out)
        self.assertIn("code &lt;b&gt;", out)


class ServerTests(unittest.TestCase):
    def test_chat_report_and_validation(self):
        tmp = Path(tempfile.mkdtemp())
        original = report.CASES_DIR
        report.CASES_DIR = tmp
        httpd = server.serve(port=0)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        def post(payload):
            request = Request(f"http://127.0.0.1:{port}/api/chat", data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
            with urlopen(request, timeout=20) as response:
                return json.load(response)

        try:
            first = post({})
            case_id = first["caseId"]
            self.assertRegex(case_id, r"^[a-f0-9]{10}$")
            self.assertIn("What did the customer report", texts(first["messages"]))
            second = post({"caseId": case_id, "message": "No prometheus data at all in the workspace"})
            self.assertTrue(second["messages"][-1]["quickReplies"])
            self.assertIn("Draft message to the customer", texts(second["messages"]))
            done = post({"caseId": case_id, "action": "report"})
            self.assertIn("/api/report?case=", texts(done["messages"]))
            with urlopen(f"http://127.0.0.1:{port}/api/report?case={case_id}&format=html", timeout=20) as response:
                self.assertIn("Technical report", response.read().decode())
            with urlopen(f"http://127.0.0.1:{port}/", timeout=20) as response:
                self.assertIn("Case Scoping", response.read().decode())
            from urllib.error import HTTPError
            with self.assertRaises(HTTPError) as error:
                urlopen(f"http://127.0.0.1:{port}/api/report?case=../../etc&format=html", timeout=20)
            self.assertEqual(error.exception.code, 400)
            error.exception.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=10)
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
