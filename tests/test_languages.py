import shutil
import tempfile
import unittest
from pathlib import Path

from escalation import i18n, report
from escalation.conversation import Case, Engine
from escalation.extract import classify, extract
from escalation.knowledge import _english_playbook

SAMPLES = {
    "pt": ["As métricas customizadas do redis não aparecem no workspace, mas as métricas padrão estão funcionando",
           "O cliente reportou que não tem dados desde ontem depois da atualização do cluster"],
    "es": ["Las métricas personalizadas de redis no aparecen en el workspace, pero las métricas predeterminadas funcionan",
           "El cliente dice que no hay datos desde ayer después de la actualización"],
    "fr": ["Les métriques personnalisées de redis n'apparaissent pas dans le workspace, mais les métriques par défaut fonctionnent",
           "Le client signale qu'il n'y a plus de données depuis hier après la mise à jour"],
    "de": ["Die benutzerdefinierten Redis-Metriken fehlen im Workspace, aber die Standardmetriken funktionieren noch",
           "Der Kunde meldet, dass seit gestern keine Daten mehr ankommen nach dem Update"],
    "it": ["Le metriche personalizzate di redis non compaiono nel workspace, ma le metriche predefinite funzionano",
           "Il cliente segnala che non ci sono dati da ieri dopo l'aggiornamento del cluster"],
    "ar": ["مقاييس redis المخصصة مفقودة في workspace لكن المقاييس الافتراضية تعمل"],
    "en": ["The customer reports that custom redis metrics are missing in the workspace but default metrics work"],
}
TRANSLATED = [code for code in SAMPLES if code != "en"]


def texts(messages):
    return "\n".join(m["text"] for m in messages)


class DetectionTests(unittest.TestCase):
    def test_short_commands_in_other_languages_are_recognized(self):
        for code, command in (("pt", "gere o escopo em HTML para colar no DFM"), ("es", "genera el alcance en HTML para pegar en DFM"),
                              ("fr", "génère le périmètre en HTML à coller dans DFM"), ("de", "erstelle den Umfang als HTML zum Einfügen in DFM")):
            self.assertEqual(i18n.detect(command), code, command)

    def test_each_language_is_recognized(self):
        for code, sentences in SAMPLES.items():
            for sentence in sentences:
                self.assertEqual(i18n.detect(sentence), code, sentence)

    def test_technical_or_short_text_is_not_classified(self):
        for text in ("redis_up node_cpu_seconds_total AKS", "pod OOMKilled restart loop", "Olá", f"`kubectl get pods` /subscriptions/abc/resourceGroups/x"):
            self.assertIsNone(i18n.detect(text), text)


class TranslationFileTests(unittest.TestCase):
    def test_translation_files_are_complete(self):
        for code in TRANSLATED:
            with self.subTest(language=code):
                if code not in i18n.available():
                    self.skipTest(f"{code}.json not present")
                self.assertEqual(i18n.check(code, _english_playbook()), [])

    def test_translations_are_real_translations(self):
        for code in TRANSLATED:
            with self.subTest(language=code):
                if code not in i18n.available():
                    self.skipTest(f"{code}.json not present")
                ui = i18n.load(code)["ui"]
                changed = sum(1 for key, value in ui.items() if value != key)
                self.assertGreater(changed / len(ui), 0.85)

    def test_patterns_recognize_the_engineer_language(self):
        for code in TRANSLATED:
            with self.subTest(language=code):
                if code not in i18n.available():
                    self.skipTest(f"{code}.json not present")
                found = extract(SAMPLES[code][0])
                self.assertIn("default_ok", found.flags)
                self.assertEqual(classify(SAMPLES[code][0]).scenario, "custom")


class LanguageFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.original = report.CASES_DIR
        report.CASES_DIR = self.tmp
        self.engine = Engine(report_builder=report.build)
        self.case = Case()
        self.engine.start(self.case)

    def tearDown(self):
        i18n.set_language("en")
        report.CASES_DIR = self.original
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _need(self, code):
        if code not in i18n.available():
            self.skipTest(f"{code}.json not present")

    def test_asks_before_switching_language_and_continues_in_it(self):
        self._need("pt")
        out = self.engine.reply(self.case, SAMPLES["pt"][1])
        self.assertEqual(len(out), 1)
        self.assertIn("português", out[0]["text"])
        values = [q["value"] for q in out[0]["quickReplies"]]
        self.assertEqual(values, ["lang:pt", "lang:en"])
        self.assertEqual(self.case.language, "en")
        out = self.engine.reply(self.case, action="lang:pt")
        self.assertEqual(self.case.language, "pt")
        self.assertEqual(self.case.suggested, "all_default")
        self.assertIn("Português", out[0]["text"])
        self.assertNotIn("What did the customer report", texts(out))

    def test_staying_in_english_is_remembered_and_not_asked_again(self):
        self._need("es")
        out = self.engine.reply(self.case, SAMPLES["es"][1])
        self.assertEqual([q["value"] for q in out[0]["quickReplies"]], ["lang:es", "lang:en"])
        out = self.engine.reply(self.case, action="lang:en")
        self.assertEqual(self.case.language, "en")
        out = self.engine.reply(self.case, SAMPLES["es"][0])
        self.assertNotIn("lang:es", texts(out) + str([m["quickReplies"] for m in out]))

    def test_typed_yes_chooses_the_detected_language(self):
        self._need("fr")
        self.engine.reply(self.case, SAMPLES["fr"][1])
        self.engine.reply(self.case, "oui")
        self.assertEqual(self.case.language, "fr")

    def test_full_flow_and_report_in_german(self):
        self._need("de")
        out = self.engine.reply(self.case, SAMPLES["de"][0])
        self.engine.reply(self.case, action="lang:de")
        self.assertEqual(self.case.language, "de")
        self.assertEqual(self.case.facts["default_status"], "ok")
        self.assertEqual(self.case.stage, "analysis")
        out = self.engine.reply(self.case, action="checklist")
        self.assertIn("az aks show", texts(out))
        self.assertNotIn("Evidence checklist for this case", texts(out))
        self.engine.reply(self.case, action="report")
        markdown = (self.tmp / self.case.id / "technical-report.md").read_text(encoding="utf-8")
        self.assertNotIn("## 1. Case summary", markdown)
        self.assertIn("## 1.", markdown)
        self.assertNotIn("Hello, thank you for the details", markdown)
        self.assertIn("Guten Tag, vielen Dank für die Angaben", markdown)
        html = (self.tmp / self.case.id / "technical-report.html").read_text(encoding="utf-8")
        self.assertIn("lang='de'", html)
        summary = self.engine.summary(self.case)
        self.assertEqual(summary["language"], "de")
        self.assertNotEqual(summary["chrome"]["send"], "Send")

    def test_arabic_report_is_right_to_left(self):
        self._need("ar")
        self.engine.reply(self.case, SAMPLES["ar"][0])
        self.engine.reply(self.case, action="lang:ar")
        self.engine.reply(self.case, action="confirm:custom")
        self.engine.reply(self.case, action="done_facts")
        self.engine.reply(self.case, action="done_facts")
        self.engine.reply(self.case, action="report")
        html = (self.tmp / self.case.id / "technical-report.html").read_text(encoding="utf-8")
        self.assertIn("dir='rtl'", html)
        self.assertTrue(self.engine.summary(self.case)["rtl"])

    def test_restart_keeps_the_chosen_language(self):
        self._need("it")
        self.engine.reply(self.case, SAMPLES["it"][1])
        self.engine.reply(self.case, action="lang:it")
        self.engine.reply(self.case, action="restart")
        self.assertEqual(self.case.language, "it")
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
