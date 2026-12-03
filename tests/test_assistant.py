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
            self.assertRegex(doc["url"], r"^https://(learn\.microsoft\.com/en-us/|github\.com/Azure/prometheus-collector/)")
        for rule in book["analysis_map"]:
            if rule["hypothesis"]:
                self.assertIn(rule["hypothesis"], {h["id"] for h in book["hypotheses"]})
            re.compile(rule["match"])
        for group in book["customer_requests"]:
            for key in group.get("wiki", []):
                self.assertIn(key, book["wiki"], f"{group['id']} -> wiki {key}")
            for key in group.get("docs", []):
                self.assertIn(key, book["public_docs"], f"{group['id']} -> doc {key}")

    def test_three_scenarios_are_defined(self):
        self.assertEqual(set(playbook()["scenarios"]), {"all_default", "partial_default", "custom"})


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

    def test_full_partial_case_flow(self):
        out = self.engine.start(self.case)
        self.assertIn("What did the customer report", texts(out))
        out = self.engine.reply(self.case, "The customer says only the node metrics are missing in Grafana since the AKS upgrade. Other jobs are fine.")
        self.assertIn("Case summary so far", texts(out))
        self.assertEqual(self.case.suggested, "partial_default")
        out = self.engine.reply(self.case, action="confirm:partial_default")
        self.assertEqual(self.case.scenario, "partial_default")
        self.assertEqual(self.case.facts["platform"], "aks")
        text = texts(out)
        self.assertNotIn("resource ID?", text)
        self.assertIn("exact metric or job name", text)
        out = self.engine.reply(self.case, "metric node_cpu_seconds_total, private cluster with a firewall, started after the upgrade")
        text = texts(out)
        self.assertEqual(self.case.stage, "analysis")
        self.assertIn("Most likely causes", text)
        self.assertIn("1. ", text)
        self.assertIn("What to ask the customer", text)
        self.assertIn("Request from the customer", text)
        self.assertIn("az aks show", text)
        self.assertNotIn("az k8s-extension show", text)
        self.assertIn("node job", text.lower())
        self.assertLess(len(text), 12000)
        out = self.engine.reply(self.case, action="report")
        self.assertIn("/api/report?case=", texts(out))
        markdown = (self.tmp / self.case.id / "technical-report.md").read_text(encoding="utf-8")
        for section in ("## Case summary", "## Scope", "## Most likely causes", "## Ask the customer", "## References", "## Draft message to the customer"):
            self.assertIn(section, markdown)
        for removed in ("Architecture reference", "How to analyze", "Escalation guidance"):
            self.assertNotIn(removed, markdown)
        self.assertLess(len(markdown), 12000)
        self.assertIn("Missing Prometheus Metrics for Only Node Scrape Job", markdown)
        self.assertIn("https://learn.microsoft.com/en-us/azure/azure-monitor/containers/prometheus-metrics-troubleshoot", markdown)
        html = (self.tmp / self.case.id / "technical-report.html").read_text(encoding="utf-8")
        self.assertIn("<h2>Case summary</h2>", html)

    def test_aks_cases_prefer_the_public_script_and_list_fallback_commands(self):
        self.engine.start(self.case)
        self.engine.reply(self.case, "No prometheus data at all in the workspace of the AKS cluster")
        self.engine.reply(self.case, action="confirm:all_default")
        out = self.engine.reply(self.case, action="done_facts")
        text = texts(out)
        self.assertIn("TroubleshootError.ps1 -ClusterResourceId", text)
        self.assertIn("TroubleshootDump.txt", text)
        self.assertIn("debugLogs.zip", text)
        self.assertIn("If the customer cannot run the script", text)
        self.assertIn("kubectl cp kube-system/<pod>:/opt/microsoft/linuxmonagent/mdsd.err", text)
        self.assertIn("Public docs:", text)
        self.assertLess(text.index("TroubleshootError.ps1"), text.index("If the customer cannot run the script"))
        dump = "No entries with Microsoft-PrometheusMetrics found in the Data Collection Rule\nama-metrics daemonset pod not scheduled or failed to schedule."
        out = self.engine.reply(self.case, dump)
        self.assertIn("2 critical", texts(out))
        self.assertIn("No Prometheus DCR is associated with the cluster", texts(out))

    def test_arc_cases_do_not_get_the_aks_only_script(self):
        self.engine.start(self.case)
        self.engine.reply(self.case, "No prometheus data at all on an Arc-enabled Kubernetes cluster")
        self.engine.reply(self.case, action="confirm:all_default")
        text = texts(self.engine.reply(self.case, action="done_facts"))
        self.assertIn("supports AKS only", text)
        self.assertNotIn("TroubleshootError.ps1 -ClusterResourceId", text)
        self.assertNotIn("If the customer cannot run the script", text)

    def test_dont_know_in_the_scenario_step_says_what_to_find_out(self):
        self.engine.start(self.case)
        self.engine.reply(self.case, "The customer says there are no metrics at all, or maybe only some are missing")
        for answer in ("I don't know", "not sure"):
            out = self.engine.reply(self.case, answer)
            text = texts(out)
            self.assertIn("find out from the customer", text)
            self.assertIn("sum(up) by (cluster, job)", text)
            self.assertEqual(self.case.stage, "understanding")
            values = [q["value"] for q in out[-1]["quickReplies"]]
            self.assertIn(f"confirm:{self.case.suggested}", values)
        out = self.engine.reply(self.case, action=f"confirm:{self.case.suggested}")
        self.assertEqual(self.case.stage, "facts")

    def test_dont_know_button_and_other_questions(self):
        self.engine.start(self.case)
        out = self.engine.reply(self.case, "metrics are missing")
        self.assertIn("unknown", [q["value"] for q in out[-1]["quickReplies"]])
        out = self.engine.reply(self.case, action="unknown")
        self.assertIn("find out from the customer", texts(out))
        self.engine.reply(self.case, action="confirm:all_default")
        out = self.engine.reply(self.case, "I don't know")
        self.assertIn("both AKS and Arc", texts(out))
        out = self.engine.reply(self.case, "no idea")
        self.assertEqual(self.case.stage, "analysis")

    def test_resource_ids_are_requested_from_the_customer_not_the_engineer(self):
        self.engine.start(self.case)
        self.engine.reply(self.case, "We enabled Managed Prometheus but there is no data in the workspace at all")
        out = self.engine.reply(self.case, action="confirm:all_default")
        self.assertNotIn("Could you paste", texts(out))
        self.assertIn("Azure Arc-enabled Kubernetes", texts(out))
        out = self.engine.reply(self.case, action="platform:arc")
        out = self.engine.reply(self.case, action="done_facts")
        text = texts(out)
        for expected in ("Resource identifiers", "Screenshots", "Cluster state and configuration", "Azure resource configuration",
                         "az connectedk8s show", "az k8s-extension show", "az monitor data-collection rule association list", "DCR and DCE resource IDs"):
            self.assertIn(expected, text)
        self.assertNotIn("az aks show", text)
        self.assertNotIn("Custom metrics: scrape configuration", text)

    def test_unknown_platform_lists_both_variants(self):
        self.engine.start(self.case)
        self.engine.reply(self.case, "No prometheus data at all in the workspace")
        self.engine.reply(self.case, action="confirm:all_default")
        out = self.engine.reply(self.case, action="skip:platform")
        out = self.engine.reply(self.case, action="done_facts")
        self.assertIn("az aks show", texts(out))
        self.assertIn("az k8s-extension show", texts(out))

    def test_arc_is_detected_from_the_issue_text(self):
        self.engine.start(self.case)
        self.engine.reply(self.case, "Arc-enabled Kubernetes customer, no prometheus data at all")
        self.assertEqual(self.case.facts["platform"], "arc")

    def test_custom_metrics_ask_whether_default_metrics_are_collected(self):
        self.engine.start(self.case)
        self.engine.reply(self.case, "Our custom redis exporter metrics are missing on AKS, scraped through a PodMonitor")
        out = self.engine.reply(self.case, action="confirm:custom")
        self.assertEqual(self.case.stage, "default_check")
        self.assertIn("default metrics", texts(out))
        self.assertTrue(out[-1]["quickReplies"])
        out = self.engine.reply(self.case, "No, nothing is collected at all")
        self.assertEqual(self.case.scenario, "all_default")
        self.assertEqual(self.case.facts["default_status"], "none")
        self.assertIn("complete default metrics missing", texts(out))
        self.assertEqual(self.case.stage, "facts")
        out = self.engine.reply(self.case, action="done_facts")
        text = texts(out)
        self.assertIn("Custom metrics: scrape configuration", text)
        self.assertIn("PodMonitor and ServiceMonitor definitions", text)
        self.assertNotIn(rank(self.case.scenario, self.case.ranking_flags())[0].id, ("custom_cfg", "custom_target"))
        self.assertEqual(rank(self.case.scenario, self.case.flags)[0].id, "custom_cfg")

    def test_custom_metrics_with_unknown_default_status_asks_the_customer(self):
        self.engine.start(self.case)
        self.engine.reply(self.case, "Our custom redis exporter metrics are missing on AKS")
        self.engine.reply(self.case, action="confirm:custom")
        out = self.engine.reply(self.case, action="default:unsure")
        self.assertEqual(self.case.scenario, "custom")
        self.assertIn("sum(up) by (cluster, job)", texts(out))
        out = self.engine.reply(self.case, action="done_facts")
        self.assertIn("Are the default metrics", texts(out))

    def test_custom_metrics_skip_the_check_when_default_metrics_are_known_to_work(self):
        self.engine.start(self.case)
        self.engine.reply(self.case, "Custom redis_up metric is missing on AKS but node_cpu_seconds_total looks fine")
        self.engine.reply(self.case, action="confirm:custom")
        self.assertEqual(self.case.stage, "facts")
        self.assertEqual(self.case.facts["default_status"], "ok")

    def test_custom_case_and_report_analysis(self):
        self.engine.start(self.case)
        self.engine.reply(self.case, f"Our custom redis exporter metrics are missing on AKS, scraped through a ConfigMap job, default metrics are fine. {AKS} {AMW}")
        self.engine.reply(self.case, action="confirm:custom")
        self.engine.reply(self.case, action="done_facts")
        self.assertEqual(self.case.stage, "analysis")
        out = self.engine.reply(self.case, FIXTURE.read_text(encoding="utf-8"))
        text = texts(out)
        self.assertIn("1 critical, 2 warning, 3 informational", text)
        self.assertIn("Scrape targets are failing", text)
        self.assertIn("Scrape targets are failing", text)
        self.assertIn("updated order of causes", text)
        ranking = rank("custom", self.case.flags, self.case.evidence)
        self.assertEqual(ranking[0].id, "custom_target")
        self.engine.reply(self.case, action="report")
        markdown = (self.tmp / self.case.id / "technical-report.md").read_text(encoding="utf-8")
        self.assertIn("## Evidence reviewed", markdown)
        self.assertIn("Scrape targets are failing", markdown)

    def test_new_information_can_change_the_top_suspect(self):
        self.engine.start(self.case)
        self.engine.reply(self.case, "No data at all after enabling Managed Prometheus")
        self.engine.reply(self.case, action="confirm:all_default")
        self.engine.reply(self.case, action="done_facts")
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
            post({"caseId": case_id, "action": "confirm:all_default"})
            post({"caseId": case_id, "action": "done_facts"})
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


if __name__ == "__main__":
    unittest.main()
