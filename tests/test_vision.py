import json
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
import io
from pathlib import Path
from unittest.mock import patch

os.environ["PROMETHEUS_GUIDE_AI"] = "off"  # these tests never start the real model

from escalation import brain, evidence, llm, report, vision
from escalation.conversation import Case, Engine

PNG = b"\x89PNG\r\n\x1a\n" + b"fake-image-data"
AKS = "/subscriptions/00000000-1111-2222-3333-444444444444/resourceGroups/rg/providers/Microsoft.ContainerService/managedClusters/aks-shot"
SUMMARY = "A terminal where the collector is refused with a 403 on the AKS cluster."
SHOT_TEXT = f"Response Code: 403 InvalidAccess\ncluster: {AKS}\ntoken=abc123SECRET"


def zip_of(files: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def fake_analysis(images):
    return [vision.ImageResult(path, "analyzed", SUMMARY, SHOT_TEXT) for path, _data, _mime in images]


class DescribeTests(unittest.TestCase):
    def test_images_are_recognized_by_content_not_by_name(self):
        self.assertEqual(vision.image_mime(PNG), "image/png")
        self.assertEqual(vision.image_mime(b"\xff\xd8\xff\xe0data"), "image/jpeg")
        self.assertEqual(vision.image_mime(b"GIF89a....."), "image/gif")
        self.assertEqual(vision.image_mime(b"RIFF\x00\x00\x00\x00WEBPVP8 "), "image/webp")
        self.assertIsNone(vision.image_mime(b"plain text"))

    def test_images_are_skipped_when_the_ai_is_off(self):
        results = vision.analyze_images([("a.png", PNG, "image/png")])
        self.assertEqual([(r.status, r.reason) for r in results], [("skipped", "ai off")])

    def test_the_image_is_attached_for_one_call_and_deleted_afterwards(self):
        seen = {}

        def complete(prompt, attachments):
            (file,) = attachments
            seen.update(prompt=prompt, name=file.name, exists=file.exists(), content=file.read_bytes(), file=file)
            return 'Here: {"summary": "Grafana shows no data for redis_up.", "visible_text": "No data\\nredis_up"}'

        result = vision.analyze_images([("shots/panel.png", PNG, "image/png")], complete)[0]
        self.assertTrue(seen["exists"])
        self.assertEqual(seen["content"], PNG)
        self.assertTrue(seen["name"].endswith(".png"))
        self.assertIn("panel.png", seen["prompt"])
        self.assertFalse(seen["file"].exists())
        self.assertEqual((result.status, result.summary, result.text), ("analyzed", "Grafana shows no data for redis_up.", "No data\nredis_up"))

    def test_a_plain_text_answer_is_used_and_failures_are_reported_per_image(self):
        plain = vision.analyze_images([("a.png", PNG, "image/png")], lambda prompt, attachments: "A terminal with a 403 error.")[0]
        self.assertEqual((plain.status, plain.summary), ("analyzed", "A terminal with a 403 error."))
        with patch.object(llm, "_last_error", "the Copilot CLI failed; run `copilot login`"):
            failed = vision.analyze_images([("a.png", PNG, "image/png")], lambda prompt, attachments: None)[0]
        self.assertEqual(failed.status, "failed")
        self.assertIn("copilot login", failed.reason)

    def test_limits_keep_the_number_and_size_of_images_bounded(self):
        images = [(f"{i}.png", PNG, "image/png") for i in range(vision.MAX_IMAGES + 2)]
        images.append(("big.png", PNG + b"0" * vision.MAX_IMAGE_BYTES, "image/png"))
        calls = []
        results = vision.analyze_images(images, lambda prompt, attachments: calls.append(1) or '{"summary": "x"}')
        self.assertEqual(len(calls), vision.MAX_IMAGES)
        self.assertEqual([r.status for r in results].count("analyzed"), vision.MAX_IMAGES)
        self.assertEqual([r.path for r in results], [path for path, _data, _mime in images])


class RunnerTests(unittest.TestCase):
    def test_attachments_are_passed_to_the_copilot_cli(self):
        seen = {}

        def run(command, **kwargs):
            seen["command"] = command
            return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")

        with patch.object(llm, "_executable", return_value="C:\\tools\\copilot.exe"), patch("subprocess.run", run):
            self.assertEqual(llm.complete("describe", [Path("C:/temp/one.png"), Path("C:/temp/two.png")]), "ok")
        command = seen["command"]
        attached = [command[i + 1] for i, part in enumerate(command) if part == "--attachment"]
        self.assertEqual([Path(a).name for a in attached], ["one.png", "two.png"])
        self.assertNotIn("--allow-all", command)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.original = report.CASES_DIR
        report.CASES_DIR = self.tmp
        self.case = Case()

    def tearDown(self):
        report.CASES_DIR = self.original
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_screenshot_text_is_checked_like_a_log_and_ids_are_collected(self):
        with patch.object(vision, "analyze_images", fake_analysis):
            result = evidence.analyze("evidence.zip", zip_of({"customer/terminal.png": PNG, "notes.txt": "all good"}))
        self.assertEqual(result.unreadable, 0)
        self.assertEqual([image.path for image in result.images], ["customer/terminal.png"])
        self.assertEqual(result.resource_ids, [AKS])
        finding = next(f for f in result.findings if f.hypothesis == "ampls")
        self.assertTrue(finding.evidence[0].startswith("customer/terminal.png (screenshot): "))
        self.assertNotIn("abc123SECRET", json.dumps([f.__dict__ for f in result.findings]) + result.images[0].text)

    def test_a_single_screenshot_without_a_description_starts_the_analysis(self):
        engine = Engine(report_builder=report.build)
        engine.start(self.case)
        with patch.object(vision, "analyze_images", fake_analysis):
            out = engine.analyze_archive(self.case, "panel.png", PNG)
        text = "\n".join(m["text"] for m in out)
        self.assertIn("Screenshots reviewed", text)
        self.assertIn(SUMMARY, text)
        self.assertIn("Draft message to the customer", text)
        self.assertEqual((self.case.facts["platform"], self.case.stage), ("aks", "analysis"))
        self.assertEqual(self.case.images[0]["path"], "panel.png")
        engine.reply(self.case, action="report")
        for fmt in ("md", "html"):
            content = (self.tmp / self.case.id / f"technical-report.{fmt}").read_text(encoding="utf-8")
            self.assertIn("Screenshots reviewed", content)
            self.assertIn(SUMMARY, content)
            self.assertNotIn("abc123SECRET", content)

    def test_with_the_ai_the_screenshot_gets_a_natural_lead_in_and_the_masked_description(self):
        prompts = []

        def model(prompt):
            prompts.append(prompt)
            return json.dumps({"reply": "That screenshot shows a 403 on AKS, so I'm treating this as a complete default metrics problem.",
                               "understanding": {"scenario": "all_default", "confidence": "high", "platform": "aks"}, "action": "show_plan"})

        engine = Engine(report_builder=report.build, brain=brain.Brain(model))
        engine.start(self.case)
        with patch.object(vision, "analyze_images", fake_analysis):
            out = engine.analyze_archive(self.case, "panel.png", PNG)
        self.assertIn("That screenshot shows a 403 on AKS", "\n".join(m["text"] for m in out))
        self.assertIn("(Screenshot from the customer)", prompts[0])
        self.assertNotIn("00000000-1111-2222", prompts[0])
        self.assertNotIn("abc123SECRET", prompts[0])
        self.assertEqual(self.case.scenario, "all_default")

    def test_a_grafana_screenshot_with_the_engineers_words_gives_the_plan_for_missing_metrics(self):
        grafana = "A Grafana dashboard in edit mode, job = node, with Apache panels. Nearly all panels show N/A or No data."

        def grafana_analysis(images):
            return [vision.ImageResult(path, "analyzed", grafana, "Uptime N/A\nApache Up / Down") for path, _data, _mime in images]

        engine = Engine(report_builder=report.build)
        engine.start(self.case)
        with patch.object(vision, "analyze_images", grafana_analysis):
            out = engine.reply(self.case, "cx cannot see data in grafana dashboard", files=[("panel_empty2.png", PNG)])
        text = "\n".join(m["text"] for m in out)
        self.assertEqual((self.case.scenario, self.case.stage), ("all_default", "analysis"))
        self.assertIn("Scenario: **Complete default metrics missing**", text)
        self.assertIn("Most likely causes", text)
        self.assertIn("Draft message to the customer", text)
        self.assertNotIn("Only Node Scrape Job", text)
        self.assertEqual(self.case.issue_texts, ["customer cannot see data in grafana dashboard"], "cx means customer")
        self.assertEqual(self.case.facts["jobs"], [], "the screenshot does not pick a job")

    def test_after_the_plan_a_screenshot_only_adds_to_the_case(self):
        engine = Engine(report_builder=report.build)
        engine.start(self.case)
        engine.reply(self.case, "No prometheus data at all in the workspace")
        with patch.object(vision, "analyze_images", fake_analysis):
            out = engine.analyze_archive(self.case, "panel.png", PNG)
        self.assertNotIn("Draft message to the customer", "\n".join(m["text"] for m in out))
        self.assertEqual(self.case.facts["platform"], "aks")
        self.assertEqual(len(self.case.images), 1)
        with patch.object(vision, "analyze_images", fake_analysis):
            engine.analyze_archive(self.case, "panel.png", PNG)
        self.assertEqual(len(self.case.images), 1)

    def test_without_the_ai_the_engineer_is_told_how_to_read_screenshots(self):
        engine = Engine(report_builder=report.build)
        engine.start(self.case)
        out = engine.analyze_archive(self.case, "panel.png", PNG)
        text = "\n".join(m["text"] for m in out)
        self.assertIn("1 screenshot(s) were not analyzed because the AI assistant is off", text)
        self.assertNotIn("Screenshots reviewed", text)
        self.assertEqual(self.case.stage, "understanding")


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
