import json
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request, urlopen

os.environ["PROMETHEUS_GUIDE_AI"] = "off"
os.environ["PROMETHEUS_GUIDE_DOCS_SYNC"] = "off"

from escalation import brain, docs, report, research, server
from escalation.conversation import Case, Engine

REDIS = "customer have a redis running in an aks cluster and need to scrape redis metrics but the metrics are not scraped"
PAGE = """<html><body><nav>skip me</nav><main><h1>Custom scrape jobs</h1><p>Intro text.</p>
<h2 id="ms--in-this-article">In this article</h2><ul><li>toc noise</li></ul>
<h2>ConfigMap</h2><p>Create the <code>ama-metrics-prometheus-config</code> ConfigMap.</p><pre>scrape_configs: []</pre>
<a href="/en-us/azure/azure-monitor/containers/prometheus-metrics-scrape-crd?view=x#top">CRDs</a>
<div id="ms--feedback">Was this page helpful?</div></main></body></html>"""


def chunk(source, title, heading, text, url=None):
    terms = {}
    for term in research._terms(text):
        terms[term] = terms.get(term, 0) + 1
    for term in research._terms(title + " " + heading):
        terms[term] = terms.get(term, 0) + 3
    return research.Chunk(source, title, url or f"https://example.com/{title}", heading, text, terms)


CHUNKS = [
    chunk("docs", "Custom scrape jobs", "ConfigMap", "The ConfigMap named ama-metrics-prometheus-config holds the custom scrape job for your exporter."),
    chunk("docs", "Default metrics", "Targets", "The default targets are kubelet, cadvisor and node exporter."),
    chunk("docs", "Limits", "Ingestion", "Ingestion limits apply to the workspace and the data collection rule."),
    chunk("wiki", "Lab custom metrics", "Redis exporter", "Deploy the Redis exporter and scrape it on port 9121 with the ConfigMap job."),
    chunk("wiki", "TSG node scrape", "Checks", "Check the node targets and kubelet certificates."),
]


def answer(**extra):
    data = {"summary": "Redis needs an exporter.", "analysis": [{"point": "The ConfigMap must be named ama-metrics-prometheus-config.", "source": "D1"}],
            "scoping": [{"point": "Ask for the exporter deployment.", "source": "W1"}]}
    data.update(extra)
    return json.dumps(data)


class DocsParsing(unittest.TestCase):
    def test_article_is_extracted_without_navigation_toc_and_footer(self):
        title, text, links = docs.parse(PAGE, "https://learn.microsoft.com/en-us/azure/azure-monitor/containers/prometheus-metrics-scrape-configmap")
        self.assertEqual(title, "Custom scrape jobs")
        self.assertIn("## ConfigMap", text)
        self.assertIn("`ama-metrics-prometheus-config`", text)
        self.assertIn("scrape_configs: []", text)
        self.assertNotIn("skip me", text)
        self.assertNotIn("Was this page helpful", text)
        self.assertEqual(links, ["https://learn.microsoft.com/en-us/azure/azure-monitor/containers/prometheus-metrics-scrape-crd"])


class Retrieval(unittest.TestCase):
    def test_the_most_specific_matching_chunk_comes_first_per_source(self):
        query = research.build_query([REDIS], [], ["custom scrape job configmap"])
        self.assertEqual(research.retrieve(query, "docs", 3, CHUNKS)[0].title, "Custom scrape jobs")
        self.assertEqual(research.retrieve(query, "wiki", 3, CHUNKS)[0].title, "Lab custom metrics")

    def test_stemming_keeps_names_and_joins_word_forms(self):
        self.assertEqual(research._terms("Redis scraped scraping scrapes"), ["redis", "scrap", "scrap", "scrap"])

    def test_metric_and_job_names_weigh_more_than_free_text(self):
        query = research.build_query(["scrape"], ["redis_up"], ["scrape"])
        self.assertGreater(query["redis"], query["scrap"])


class Synthesis(unittest.TestCase):
    def run_research(self, raw):
        with patch.object(research, "corpus", return_value=CHUNKS):
            return research.run(research.build_query([REDIS], [], []), "case", "en", lambda prompt: raw)

    def test_points_cite_retrieved_excerpts_and_carry_their_links(self):
        result = self.run_research(answer())
        self.assertTrue(result["ai"])
        self.assertEqual(result["analysis"][0]["title"], "Custom scrape jobs")
        self.assertEqual(result["scoping"][0]["url"], "https://example.com/Lab custom metrics")
        self.assertEqual(result["summary"], "Redis needs an exporter.")

    def test_uncited_or_wrongly_cited_points_are_dropped(self):
        raw = answer(analysis=[{"point": "No source."}, {"point": "Wiki cited as docs.", "source": "W1"}, {"point": "Unknown.", "source": "D9"}],
                     scoping=[{"point": "Docs cited as wiki.", "source": "D1"}])
        result = self.run_research(raw)
        self.assertFalse(result["ai"])
        self.assertEqual((result["analysis"], result["scoping"]), ([], []))

    def test_without_a_usable_answer_the_related_pages_are_listed(self):
        for raw in (None, "not json"):
            result = self.run_research(raw)
            self.assertFalse(result["ai"])
            self.assertTrue(result["links"])
            self.assertEqual(len({link["url"] for link in result["links"]}), len(result["links"]))

    def test_nothing_cached_means_no_research(self):
        with patch.object(research, "corpus", return_value=[]):
            self.assertIsNone(research.run({"redis": 1.0}, "case", "en", lambda prompt: answer()))


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.original = report.CASES_DIR
        report.CASES_DIR = self.tmp
        patcher = patch.multiple(research, corpus=lambda: CHUNKS, available=lambda: True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.prompts = []

    def tearDown(self):
        report.CASES_DIR = self.original
        shutil.rmtree(self.tmp, ignore_errors=True)

    def model(self, prompt):
        self.prompts.append(prompt)
        return answer()

    def test_plan_marks_research_and_the_deeper_look_follows_with_a_masked_prompt(self):
        engine = Engine(report_builder=report.build, brain=brain.Brain(self.model))
        case = Case()
        engine.start(case)
        engine._dispatch(case, REDIS + " /subscriptions/00000000-1111-2222-3333-444444444444/resourceGroups/rg/providers/Microsoft.ContainerService/managedClusters/aks-redis", "")
        self.assertTrue(case.research_pending)
        out = engine.research(case)
        self.assertFalse(case.research_pending)
        self.assertIn("What the public documentation says", out[0]["text"])
        self.assertIn("[Custom scrape jobs](https://example.com/Custom scrape jobs)", out[0]["text"])
        self.assertIn("Suggestions to scope the case (wiki)", out[0]["text"])
        self.assertNotIn("00000000-1111", self.prompts[0])
        self.assertIn("ONLY the numbered excerpts", self.prompts[0])
        markdown = report.build_markdown(case)
        self.assertIn("## A deeper look at this case", markdown)
        self.assertIn("The ConfigMap must be named", markdown)

    def test_without_the_ai_the_related_pages_are_listed_and_the_report_skips_the_section(self):
        engine = Engine(report_builder=report.build)
        case = Case()
        engine.start(case)
        engine._dispatch(case, REDIS, "")
        out = engine.research(case)
        self.assertIn("Pages that match what you described:", out[0]["text"])
        self.assertNotIn("A deeper look at this case", report.build_markdown(case))

    def test_a_scenario_switch_during_the_search_discards_the_stale_result(self):
        engine = Engine(report_builder=report.build, brain=brain.Brain(lambda prompt: (setattr(case, "scenario", "all_default"), answer())[1]))
        case = Case()
        engine.start(case)
        engine._dispatch(case, REDIS, "")
        self.assertEqual(engine.research(case), [])
        self.assertIsNone(case.research)


class ServerTests(unittest.TestCase):
    def test_chat_flags_the_research_and_the_endpoint_returns_it_once(self):
        with patch.multiple(research, corpus=lambda: CHUNKS, available=lambda: True):
            httpd = server.serve(port=0)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            port = httpd.server_address[1]

            def post(path, payload):
                request = Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
                with urlopen(request, timeout=20) as response:
                    return json.loads(response.read())

            try:
                first = post("/api/chat", {})
                data = post("/api/chat", {"caseId": first["caseId"], "message": REDIS})
                self.assertTrue(data["research"])
                found = post("/api/research", {"caseId": data["caseId"]})
                self.assertIn("Pages that match what you described:", found["messages"][0]["text"])
                self.assertEqual(post("/api/research", {"caseId": data["caseId"]})["messages"], [])
            finally:
                httpd.shutdown()
                httpd.server_close()
                shutil.rmtree(Path(report.CASES_DIR) / data["caseId"], ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
