import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

os.environ["PROMETHEUS_GUIDE_AI"] = "off"  # the server test must not start the real model

from escalation import brain, llm, report, server
from escalation.conversation import Case, Engine

AKS = "/subscriptions/00000000-1111-2222-3333-444444444444/resourceGroups/rg/providers/Microsoft.ContainerService/managedClusters/aks-redis"
REDIS = "customer have a redis running in an aks cluster and need to scrape redis metrics but the metrics are not scraped"


def answer(reply="Redis on AKS, so we are in custom-metrics territory.", action="chat", suggestions=None, **understanding):
    base = {"scenario": "custom", "confidence": "high", "platform": "aks", "default_metrics": None, "missing_metrics": [], "working_metrics": [], "jobs": [], "signals": []}
    return json.dumps({"reply": reply, "understanding": {**base, **understanding}, "action": action, "suggestions": suggestions or []})


class Model:
    """A fake model that returns the queued answers and remembers the prompts it received."""

    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return self.answers.pop(0) if self.answers else None


class BrainCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.original = report.CASES_DIR
        report.CASES_DIR = self.tmp
        self.case = Case()

    def tearDown(self):
        report.CASES_DIR = self.original
        shutil.rmtree(self.tmp, ignore_errors=True)

    def engine(self, *answers):
        self.model = Model(*answers)
        engine = Engine(report_builder=report.build, brain=brain.Brain(self.model))
        engine.start(self.case)
        return engine


class ConversationTests(BrainCase):
    def test_free_text_is_understood_and_answered_like_a_colleague(self):
        engine = self.engine(answer(signals=["custom_cfg", "not_a_signal"]))
        out = engine.reply(self.case, REDIS)
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0]["ai"])
        self.assertIn("custom-metrics territory", out[0]["text"])
        self.assertNotIn("Case summary so far", out[0]["text"])
        self.assertEqual((self.case.scenario, self.case.facts["platform"], self.case.stage), ("custom", "aks", "understanding"))
        self.assertIn("custom_cfg", self.case.flags)
        self.assertNotIn("not_a_signal", self.case.flags)
        self.assertIn("ASC", self.model.prompts[0])
        self.assertIn("Query Prometheus Endpoint", self.model.prompts[0])
        self.assertIn("Do not ask questions", self.model.prompts[0])

    def test_one_clarifying_question_can_carry_suggestions(self):
        engine = self.engine(answer("Is this about the default metrics or only your own?", suggestions=["Only our own", "Everything is missing", "I don't know yet"], scenario=None, confidence="low"))
        out = engine.reply(self.case, "metrics are missing")
        self.assertEqual([q["value"] for q in out[0]["quickReplies"]], ["say:Only our own", "say:Everything is missing", "say:I don't know yet"])

    def test_the_first_message_goes_straight_to_the_plan_and_the_model_only_writes_the_lead_in(self):
        engine = self.engine(answer("Redis on AKS, so I'm treating this as custom metrics. Below: the likely causes and a first message for the customer.", "show_plan",
                                    missing_metrics=["redis_up"], signals=["podmonitor"]), answer("It means the target is never discovered."))
        out = engine.reply(self.case, REDIS)
        text = "\n".join(m["text"] for m in out)
        self.assertTrue(out[0]["ai"])
        self.assertIn("Scenario: **Custom metrics missing**", text)
        self.assertIn("Most likely causes", text)
        self.assertIn("Draft message to the customer", text)
        self.assertIn("The custom scrape configuration", text)
        self.assertIn("A general collection problem can't be ruled out yet", text)
        self.assertEqual(self.case.stage, "analysis")
        self.assertEqual(self.case.facts["metrics"], ["redis_up"])
        self.assertIn('"plan_already_shown": false', self.model.prompts[0])
        out = engine.reply(self.case, "what does that mean?")
        self.assertEqual([m["text"] for m in out], ["It means the target is never discovered."])
        self.assertIn('"plan_already_shown": true', self.model.prompts[1])
        self.assertIn("likely_causes_in_order", self.model.prompts[1])

    def test_working_default_metrics_change_the_ranking_and_the_scope_text(self):
        engine = self.engine(answer("Defaults are fine.", "show_plan", default_metrics="ok"))
        text = "\n".join(m["text"] for m in engine.reply(self.case, REDIS + ", default metrics are fine"))
        self.assertIn("default_ok", self.case.flags)
        self.assertIn("Default metrics are flowing", text)
        self.assertNotIn("can't be ruled out", text)

    def test_nothing_collected_at_all_reclassifies_as_complete_default_metrics_missing(self):
        engine = self.engine(answer(default_metrics="none"))
        engine.reply(self.case, REDIS + ", and nothing else arrives either")
        self.assertEqual(self.case.scenario, "all_default")

    def test_values_from_the_model_are_validated(self):
        engine = self.engine(answer(scenario="made_up", platform="gcp", default_metrics="maybe", missing_metrics=["ok_metric", "bad name; drop"], jobs=["x"]))
        engine.reply(self.case, "something is wrong with my metrics")
        self.assertIsNone(self.case.scenario)
        self.assertIsNone(self.case.facts["platform"])
        self.assertIsNone(self.case.facts["default_status"])
        self.assertEqual(self.case.facts["metrics"], ["ok_metric"])
        self.assertEqual(self.case.facts["jobs"], [])

    def test_the_plan_is_not_shown_before_the_scenario_is_known(self):
        engine = self.engine(answer("Tell me more.", "show_plan", scenario=None, confidence="low", platform=None))
        out = engine.reply(self.case, "it does not work")
        self.assertEqual(len(out), 1)
        self.assertNotIn("Scope", out[0]["text"])

    def test_low_confidence_keeps_the_scenario_as_a_guess_only(self):
        engine = self.engine(answer(confidence="low"))
        engine.reply(self.case, "some metrics are missing")
        self.assertIsNone(self.case.scenario)
        self.assertEqual(self.case.suggested, "custom")

    def test_the_report_and_restart_can_be_requested_in_natural_language(self):
        engine = self.engine(answer("Sure, writing it now.", "generate_report"), answer("Starting fresh.", "restart"))
        out = engine.reply(self.case, "I think we are done here, can you wrap this up for the case notes")
        self.assertIn("/api/report?case=", "\n".join(m["text"] for m in out))
        self.assertTrue((self.tmp / self.case.id / "technical-report.md").exists())
        out = engine.reply(self.case, "ok now another customer please")
        self.assertIn("What did the customer report", out[0]["text"])
        self.assertEqual(self.case.stage, "understanding")

    def test_a_plain_text_answer_is_used_and_broken_json_falls_back(self):
        engine = self.engine("Sure! Tell me which namespace the exporter runs in.")
        out = engine.reply(self.case, REDIS)
        self.assertEqual(out[0]["text"], "Sure! Tell me which namespace the exporter runs in.")
        engine = self.engine('{"reply": "broken')
        self.case = Case()
        engine.start(self.case)
        out = engine.reply(self.case, REDIS)
        self.assertIn("I couldn't reach the AI assistant", out[0]["text"])
        self.assertIn("Draft message to the customer", "\n".join(m["text"] for m in out))
        out = engine.reply(self.case, "an extra detail")
        self.assertNotIn("I couldn't reach", "\n".join(m["text"] for m in out))

    def test_buttons_commands_and_pasted_evidence_never_wait_for_the_model(self):
        engine = self.engine()
        engine.reply(self.case, action="confirm:custom")
        engine.reply(self.case, "new case")
        engine.reply(self.case, "generate the report")
        out = engine.reply(self.case, "TECHNICAL REPORT\n[CRITICAL] Scrape targets are failing, so their metrics are missing\n  Evidence:\n   * job redis: connection refused")
        self.assertIn("critical", "\n".join(m["text"] for m in out).lower())
        self.assertEqual(self.model.prompts, [])

    def test_the_language_changes_only_after_the_engineer_agrees(self):
        engine = self.engine(answer("Entendi, Redis no AKS."))
        message = "As métricas customizadas do redis não aparecem no workspace, mas as métricas padrão estão funcionando"
        out = engine.reply(self.case, message)
        self.assertEqual((self.case.language, self.model.prompts), ("en", []), "the language is asked about first and nothing changes yet")
        self.assertEqual([q["value"] for q in out[0]["quickReplies"]], ["lang:pt", "lang:en"])
        out = engine.reply(self.case, action="lang:pt")
        self.assertEqual(self.case.language, "pt")
        self.assertIn("Reply in Português", self.model.prompts[0])
        self.assertEqual(out[-1]["text"], "Entendi, Redis no AKS.")

    def test_english_commands_never_switch_the_language(self):
        engine = self.engine(answer("Sure."), answer("Sure."), answer("Sure."))
        for command in ("generate the scope in HTML to paste in DFM", "show me the scope in html", "give me the scope as a table to paste in the case notes"):
            out = engine.reply(self.case, command)
            self.assertEqual(self.case.language, "en", command)
            self.assertIsNone(self.case.pending_language, command)
            self.assertEqual(out[0]["text"], "Sure.")


class PrivacyTests(BrainCase):
    def test_resource_ids_and_secrets_never_reach_the_model(self):
        engine = self.engine(answer(), answer())
        engine.reply(self.case, f"cluster {AKS} refuses data, token=abc123SECRET is in the logs")
        engine.reply(self.case, "and what about the workspace?")
        for prompt in self.model.prompts:
            self.assertNotIn("00000000-1111-2222", prompt)
            self.assertNotIn("abc123SECRET", prompt)
        self.assertIn("<AKS cluster resource ID>", self.model.prompts[0])
        self.assertIn("<AKS cluster resource ID>", self.model.prompts[1])
        self.assertEqual(self.case.facts["aks_id"], AKS)


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.exe = patch.object(llm, "_executable", return_value="C:\\tools\\copilot.exe")
        self.exe.start()

    def tearDown(self):
        self.exe.stop()

    def test_the_model_is_called_locked_down_and_with_its_own_configuration_folder(self):
        seen = {}

        def run(command, **kwargs):
            seen.update(command=command, **kwargs)
            return subprocess.CompletedProcess(command, 0, stdout="  hello \n", stderr="")

        with patch("subprocess.run", run):
            self.assertEqual(llm.complete("the prompt"), "hello")
        command = seen["command"]
        self.assertEqual(command[:4], ["C:\\tools\\copilot.exe", "-p", "the prompt", "--model"])
        self.assertEqual(command[command.index("--model") + 1], "claude-sonnet-5.5")
        for flag in ("-s", "--no-custom-instructions", "--disable-builtin-mcps", "--no-ask-user", "--available-tools", "--no-auto-update"):
            self.assertIn(flag, command)
        self.assertNotIn("--allow-all", command)
        self.assertNotIn("--allow-all-tools", command)
        self.assertTrue(seen["env"]["COPILOT_HOME"].endswith(os.path.join("prometheus-guide-copilot", "home")))
        self.assertEqual(seen["env"]["COPILOT_PLUGIN_DIR_ONLY"], "true")
        self.assertIs(seen["stdin"], subprocess.DEVNULL)

    def test_failures_return_none_with_a_reason(self):
        with patch("subprocess.run", lambda command, **kwargs: subprocess.CompletedProcess(command, 1, stdout="", stderr="not logged in")):
            self.assertIsNone(llm.complete("p"))
        self.assertIn("copilot login", llm.status()["lastError"])

        def slow(command, **kwargs):
            raise subprocess.TimeoutExpired(command, 1)

        with patch("subprocess.run", slow):
            self.assertIsNone(llm.complete("p"))
        self.assertIn("did not answer", llm.status()["lastError"])
        self.assertIsNone(llm.complete("x" * (llm.MAX_PROMPT + 1)))
        with patch.object(llm, "_executable", return_value=None):
            self.assertIsNone(llm.complete("p"))

    def test_the_model_can_be_switched_off(self):
        with patch.dict(os.environ, {"PROMETHEUS_GUIDE_AI": "off"}):
            self.assertFalse(llm.enabled())
            self.assertIsNone(brain.default())
        with patch.dict(os.environ, {"PROMETHEUS_GUIDE_AI": ""}):
            self.assertTrue(llm.enabled())
            self.assertIsInstance(brain.default(), brain.Brain)


class StatusEndpointTests(unittest.TestCase):
    def tearDown(self):
        llm._selected, llm._off = "", False

    def test_the_model_can_be_chosen_from_the_menu_and_the_choice_is_used(self):
        with patch.object(llm, "_executable", return_value="C:\\tools\\copilot.exe"), patch.dict(os.environ, {"PROMETHEUS_GUIDE_AI": ""}):
            self.assertIn("gpt-5.6-sol", [item["id"] for item in llm.status()["models"]])
            self.assertFalse(llm.select("not-a-model"))
            self.assertTrue(llm.select("gpt-5.6-sol"))
            seen = {}

            def run(command, **kwargs):
                seen["command"] = command
                return subprocess.CompletedProcess(command, 0, stdout="hello", stderr="")

            with patch("subprocess.run", run):
                llm.complete("the prompt")
            self.assertEqual(seen["command"][seen["command"].index("--model") + 1], "gpt-5.6-sol")
            self.assertTrue(llm.select("off"))
            self.assertFalse(llm.enabled())
            self.assertIsNone(brain.default())
            self.assertTrue(llm.status()["off"])

    def test_the_ui_can_switch_the_model_and_unknown_models_are_refused(self):
        httpd = server.serve(port=0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"

        def post(model):
            request = Request(base + "/api/ai/model", data=json.dumps({"model": model}).encode(), headers={"Content-Type": "application/json"})
            try:
                with urlopen(request, timeout=10) as response:
                    return response.status, json.load(response)
            except HTTPError as error:
                return error.code, json.load(error)

        try:
            with patch.object(llm, "_executable", return_value="C:\\tools\\copilot.exe"), patch.dict(os.environ, {"PROMETHEUS_GUIDE_AI": ""}):
                self.assertEqual(post("not-a-model")[0], 400)
                status, body = post("gpt-5.6-sol")
                self.assertEqual((status, body["model"], body["enabled"]), (200, "gpt-5.6-sol", True))
                self.assertEqual(post("off")[1]["enabled"], False)
            self.assertEqual(post("gpt-5.6-sol")[0], 400)  # the AI is not available at all (AI switched off in these tests)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_a_second_copy_cannot_share_the_port_with_a_running_one(self):
        first = server.serve(port=0)
        try:
            with self.assertRaises(OSError):
                server.serve(port=first.server_address[1])
        finally:
            first.server_close()

    def test_the_ui_can_ask_whether_ai_is_on(self):
        httpd = server.serve(port=0)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            with urlopen(f"http://127.0.0.1:{httpd.server_address[1]}/api/ai/status", timeout=10) as response:
                status = json.load(response)
            self.assertEqual((status["enabled"], status["model"]), (False, "claude-sonnet-5.5"))
        finally:
            httpd.shutdown()
            httpd.server_close()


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
