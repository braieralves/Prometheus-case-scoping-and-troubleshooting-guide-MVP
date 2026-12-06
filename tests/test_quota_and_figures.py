import json
import os
import shutil
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

os.environ["PROMETHEUS_GUIDE_AI"] = "off"
os.environ["PROMETHEUS_GUIDE_DOCS_SYNC"] = "off"

from unittest.mock import patch

from escalation import customer_requests, diagrams, docs, report, research, server
from escalation.conversation import Case, Engine
from escalation.extract import classify
from escalation.knowledge import playbook, public_doc
from escalation.reasoning import rank

AKS = "/subscriptions/00000000-1111-2222-3333-444444444444/resourceGroups/rg-aks/providers/Microsoft.ContainerService/managedClusters/aks-demo"
QUOTA = "Active Time Series % utilization is at 100% and we see throttling and data gaps. The customer asks us to raise the ingestion limit."
GROWTH = "Ingestion tripled after the node scale-out. One metric has a label with the request path, millions of series, and the cost went up."


def texts(messages):
    return "\n".join(m["text"] for m in messages)


class QuotaScenarioTests(unittest.TestCase):
    def test_quota_and_ingestion_cases_are_recognised(self):
        self.assertEqual(classify(QUOTA).scenario, "quota")
        self.assertEqual(classify(GROWTH).scenario, "ingestion")
        self.assertEqual(classify("We get 429 Too Many Requests and Events Dropped on the workspace").scenario, "quota")
        self.assertEqual(classify("There is no data at all, the workspace is empty and nothing arrives").scenario, "all_default")

    def test_the_causes_follow_the_scenario_and_the_signals(self):
        self.assertEqual(rank("quota", {"throttle"})[0].id, "throttling")
        self.assertEqual(rank("quota", {"limit_increase"})[0].id, "limit_request")
        self.assertEqual(rank("ingestion", {"high_cardinality"})[0].id, "cardinality")
        self.assertEqual(rank("ingestion", {"volume_growth", "after_scale"})[0].id, "volume_growth")
        self.assertEqual(rank("quota", {"shared_workspace"})[0].id, "shared_quota")
        self.assertNotIn("dcr", [item.id for item in rank("quota", set())])

    def test_the_plan_is_read_on_the_workspace_and_the_message_asks_for_workspace_evidence(self):
        case, engine = Case(), Engine()
        engine.start(case)
        out = engine.reply(case, QUOTA + " " + AKS)
        self.assertEqual((case.scenario, case.stage), ("quota", "analysis"))
        text = texts(out)
        for expected in ("Quota or throttling", "Events Dropped", "Prometheus docs:", "prometheus.io/docs", "Limits too low for the legitimate volume"):
            self.assertIn(expected, text)
        message = customer_requests.first_message(case)
        for expected in ("ingestion limits (quota)", "Active Time Series % Utilization", "Events Dropped and Time Series Samples Dropped", "Auto-scale"):
            self.assertIn(expected, message)
        for unrelated in ("TroubleshootError.ps1", "kubectl get pods", "A screenshot of the panel"):
            self.assertNotIn(unrelated, message)

    def test_an_ingestion_growth_case_asks_for_the_growth_date_and_the_series_sources(self):
        case, engine = Case(), Engine()
        engine.start(case)
        engine.reply(case, GROWTH)
        self.assertEqual(case.scenario, "ingestion")
        message = customer_requests.first_message(case)
        for expected in ("start to grow", "Metrics usage insights", "settings ConfigMap", "/metrics output"):
            self.assertIn(expected, message)
        self.assertNotIn("Did these metrics ever work", message)
        scope = texts(engine.case_scope_messages(case))
        self.assertIn("growth in active time series and events per minute is explained", scope)

    def test_the_causes_link_the_official_prometheus_documentation(self):
        book = playbook()
        prometheus = {key: doc for key, doc in book["public_docs"].items() if doc["url"].startswith("https://prometheus.io/docs/")}
        self.assertGreaterEqual(len(prometheus), 10)
        self.assertTrue(all(doc["title"].startswith("Prometheus docs: ") for doc in prometheus.values()))
        cardinality = next(h for h in book["hypotheses"] if h["id"] == "cardinality")
        self.assertTrue({"promInstrumentation", "promNaming", "promDataModel"} <= set(cardinality["docs"]))
        self.assertEqual(public_doc("promDataModel")["url"], "https://prometheus.io/docs/concepts/data_model/")

    def test_the_sample_limit_log_line_points_to_the_scrape_job_not_to_throttling(self):
        rules = playbook()["log_rules"]
        scrape = next(rule for rule in rules if "sample limit exceeded" in rule["match"])
        self.assertEqual(scrape["hypothesis"], "label_limits")
        throttling = next(rule for rule in rules if rule["hypothesis"] == "throttling" and "throttl" in rule["match"])
        self.assertIn("sample limit exceeded", throttling["exclude"])


class PrometheusDocsTests(unittest.TestCase):
    PAGE = """<html><body><h1>Data model</h1><p>Every time series is identified by its metric name and labels.</p>
<h2>Notation</h2><pre>api_http_requests_total{method="POST"}</pre><p>Cardinality grows with every unique label value and that is why labels should be bounded in practice, as the page explains at length.</p>
<p>On this page</p><p>Metric names and labels</p><p>© Prometheus Authors 2014-2026 | All components are available under the Apache 2 License on GitHub.</p></body></html>"""

    def test_a_prometheus_page_is_cached_without_its_footer_and_titled_by_source(self):
        title, text, _links = docs.parse(self.PAGE.replace("<p>Cardinality", "<p>" + "More text. " * 40 + "Cardinality"), "https://prometheus.io/docs/concepts/data_model/")
        self.assertEqual(title, "Prometheus docs: Data model")
        self.assertIn("api_http_requests_total", text)
        self.assertNotIn("Prometheus Authors", text)
        self.assertNotIn("On this page", text)

    def test_the_prometheus_pages_are_seeds_but_never_crawled(self):
        seeds = [d["url"] for d in playbook()["public_docs"].values() if docs.ALLOWED.match(d["url"]) or docs.PROMETHEUS.match(d["url"])]
        self.assertIn("https://prometheus.io/docs/practices/instrumentation/", seeds)
        self.assertFalse(docs.ALLOWED.match("https://prometheus.io/docs/concepts/data_model/"))
        self.assertTrue(docs.ALLOWED.match("https://learn.microsoft.com/en-us/azure/azure-monitor/reference/supported-metrics/microsoft-monitor-accounts-metrics"))


class FigureTests(unittest.TestCase):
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

    def test_every_figure_is_valid_svg_for_every_scenario(self):
        for scenario in playbook()["scenarios"]:
            case = Case(scenario=scenario, stage="analysis")
            for name in diagrams.FIGURES:
                root = ET.fromstring(diagrams.render(name, case))
                self.assertTrue(root.tag.endswith("svg"), name)
                self.assertTrue(root.find("{http://www.w3.org/2000/svg}title").text)
        self.assertIsNone(diagrams.render("../etc/passwd", self.case))

    def test_the_scope_map_marks_what_is_known_and_what_is_to_confirm(self):
        empty = diagrams.render("scope_map", self.case)
        self.assertNotIn("aks-demo", empty)
        self.engine.reply(self.case, QUOTA + " " + AKS)
        svg = diagrams.render("scope_map", self.case)
        self.assertIn("managedClusters/aks-demo", svg)
        self.assertNotIn("subscriptions/00000000", svg)  # the figure shows the end of the resource ID only
        for section in ("1. Problem Statement", "2. Support Boundaries &amp; Success Criteria", "3. Business Impact", "4. Troubleshooting Data"):
            self.assertIn(section, svg)
        self.assertIn("To confirm with the customer", svg)

    def test_the_data_path_marks_the_stage_of_the_likely_causes_and_the_tree_marks_the_scenario(self):
        self.engine.reply(self.case, QUOTA)
        path = diagrams.render("data_path", self.case)
        self.assertIn("Suspect #1", path)
        self.assertIn("5. Azure Monitor", path)
        tree = diagrams.render("scenario_tree", self.case)
        self.assertEqual(tree.count("This case"), 1)

    def test_the_limits_figure_comes_with_quota_and_ingestion_cases_only(self):
        self.assertEqual(diagrams.figure_names(Case(scenario="custom")), ["scope_map", "data_path"])
        for scenario in ("quota", "ingestion"):
            self.assertIn("quota_gauge", diagrams.figure_names(Case(scenario=scenario)))
        gauge = diagrams.render("quota_gauge", Case(scenario="quota"))
        for expected in ("1,000,000", "Auto-scale", "Events Dropped", "not customer data"):
            self.assertIn(expected, gauge)

    def test_the_plan_comes_with_the_visual_guide_and_the_guide_can_be_asked_for_again(self):
        out = self.engine.reply(self.case, QUOTA)
        text = texts(out)
        self.assertIn("Visual guide: what you need to scope this case", text)
        for name in ("scope_map", "data_path", "quota_gauge"):
            self.assertIn(f"/api/diagram?case={self.case.id}&name={name}", text)
        self.assertNotIn("name=scenario_tree", text)
        self.assertIn("guide", [q["value"] for q in out[-1]["quickReplies"]])
        for request in ("show me a diagram", "can you show the images"):
            again = texts(self.engine.reply(self.case, request))
            self.assertIn("name=scenario_tree", again, request)
        self.assertIn("name=scenario_tree", texts(self.engine.reply(self.case, action="guide")))

    def test_the_report_embeds_the_figures_and_lists_the_sources_by_origin(self):
        self.engine.reply(self.case, QUOTA + " " + AKS)
        markdown = report.build_markdown(self.case)
        self.assertIn("![", markdown)
        self.assertIn("(figures/scope_map.svg)", markdown)
        for heading in ("**Microsoft Learn (Azure Monitor)**", "**Official Prometheus documentation (prometheus.io)**", "**Internal wiki**"):
            self.assertIn(heading, markdown)
        paths = report.build(self.case)
        self.assertTrue((Path(paths["md"]).parent / "figures" / "quota_gauge.svg").exists())
        page = Path(paths["html"]).read_text(encoding="utf-8")
        self.assertIn("data:image/svg+xml;base64,", page)  # the HTML report is complete without the figures folder
        self.assertNotIn('src="figures/', page)


class FigureServerTests(unittest.TestCase):
    def test_the_figures_are_served_for_a_known_case_only(self):
        tmp = Path(tempfile.mkdtemp())
        original = report.CASES_DIR
        report.CASES_DIR = tmp
        httpd = server.serve(port=0)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            request = Request(f"http://127.0.0.1:{port}/api/chat", data=json.dumps({}).encode(), headers={"Content-Type": "application/json"})
            with urlopen(request, timeout=20) as response:
                case_id = json.load(response)["caseId"]
            with urlopen(f"http://127.0.0.1:{port}/api/diagram?case={case_id}&name=scope_map", timeout=20) as response:
                self.assertEqual(response.headers["Content-Type"], "image/svg+xml; charset=utf-8")
                ET.fromstring(response.read())
            for query in (f"case={case_id}&name=nope", "case=0123456789&name=scope_map"):
                with self.assertRaises(HTTPError) as error:
                    urlopen(f"http://127.0.0.1:{port}/api/diagram?{query}", timeout=20)
                self.assertEqual(error.exception.code, 404, query)
                error.exception.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=10)
            report.CASES_DIR = original
            shutil.rmtree(tmp, ignore_errors=True)


def setUpModule():
    # The deeper look (and with it the order of the draft message) depends on cached documentation: these tests do not.
    global _lookup_patch
    _lookup_patch = patch.object(research, "available", return_value=False)
    _lookup_patch.start()


def tearDownModule():
    _lookup_patch.stop()
