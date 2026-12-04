"""Languages: detection of the engineer's language, UI/playbook translations and multilingual text patterns.

The guide stays deterministic. English text in the code is the key: ``_("English template {x}", x=1)`` returns the
translation for the current language when ``knowledge/i18n/<code>.json`` has one, and the English text otherwise.
"""
from __future__ import annotations

import ast
import copy
import json
import re
import sys
import threading
from functools import lru_cache
from pathlib import Path

I18N_DIR = Path(__file__).resolve().parent.parent / "knowledge" / "i18n"
SOURCE_DIR = Path(__file__).resolve().parent

LANGUAGES = {"en": "English", "pt": "Português", "es": "Español", "fr": "Français", "de": "Deutsch", "it": "Italiano", "ar": "العربية"}
RTL = {"ar"}

# Asked when the engineer writes in a language other than the current one: "ask" and "yes" are in the detected language,
# "stay" is the label of the button that keeps the current language.
LANGUAGE_PROMPT = {
    "en": {"ask": "I noticed you are writing in **English**. Do you prefer to continue in English?", "yes": "Yes, continue in English", "stay": "Stay in English"},
    "pt": {"ask": "Percebi que você está escrevendo em **português**. Prefere continuar em português?", "yes": "Sim, continuar em português", "stay": "Continuar em português"},
    "es": {"ask": "Noto que está escribiendo en **español**. ¿Prefiere continuar en español?", "yes": "Sí, continuar en español", "stay": "Continuar en español"},
    "fr": {"ask": "Je remarque que vous écrivez en **français**. Préférez-vous continuer en français ?", "yes": "Oui, continuer en français", "stay": "Continuer en français"},
    "de": {"ask": "Ich habe bemerkt, dass Sie auf **Deutsch** schreiben. Möchten Sie auf Deutsch fortfahren?", "yes": "Ja, auf Deutsch fortfahren", "stay": "Auf Deutsch bleiben"},
    "it": {"ask": "Ho notato che sta scrivendo in **italiano**. Preferisce continuare in italiano?", "yes": "Sì, continuare in italiano", "stay": "Continua in italiano"},
    "ar": {"ask": "لاحظت أنك تكتب باللغة **العربية**. هل تفضّل المتابعة بالعربية؟", "yes": "نعم، المتابعة بالعربية", "stay": "البقاء على العربية"},
}

_state = threading.local()


def set_language(code: str | None) -> None:
    _state.code = code if code in LANGUAGES else "en"


def get_language() -> str:
    return getattr(_state, "code", "en")


@lru_cache(maxsize=None)
def load(code: str) -> dict:
    path = I18N_DIR / f"{code}.json"
    if code == "en" or not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def available() -> list[str]:
    return [code for code in LANGUAGES if code == "en" or (I18N_DIR / f"{code}.json").exists()]


def N_(text: str) -> str:
    """Marks an English text for translation without translating it now (translate later with ``_``)."""
    return text


def _(template: str, **values) -> str:
    text = load(get_language()).get("ui", {}).get(template) or template
    if values:
        try:
            return text.format(**values)
        except (KeyError, IndexError, ValueError):
            return template.format(**values)
    return text


def chrome(code: str | None = None) -> dict:
    """Labels of the web UI (page title, buttons, step names, sidebar labels) in the given language."""
    english = _load_english_chrome()
    return {**english, **load(code or get_language()).get("chrome", {})}


@lru_cache(maxsize=1)
def _load_english_chrome() -> dict:
    return json.loads((I18N_DIR / "chrome.en.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------------------------- playbook translations
# The playbook is translated string by string: knowledge/i18n/<code>.json has {"playbook": {english text: translation}},
# so adding or rewording an entry in the English playbook only needs the new texts translated.
def _replace(obj, mapping: dict):
    if isinstance(obj, str):
        return mapping.get(obj, obj)
    if isinstance(obj, list):
        return [_replace(item, mapping) for item in obj]
    if isinstance(obj, dict):
        return {key: _replace(value, mapping) for key, value in obj.items()}
    return obj


def localize_playbook(book: dict, code: str) -> dict:
    mapping = load(code).get("playbook")
    return _replace(book, mapping) if mapping else book


def _collect_strings(obj, found: dict, key: str | None = None) -> None:
    if isinstance(obj, str):
        if key not in ("id", "key") and obj.strip():
            found.setdefault(obj)
    elif isinstance(obj, dict):
        for name, value in obj.items():
            _collect_strings(value, found, name)
    elif isinstance(obj, list):
        for value in obj:
            _collect_strings(value, found, key)


def playbook_template(book: dict) -> dict:
    """The translatable part of the playbook (prose and commands shown to the engineer); ids, weights, URLs and regexes are shared."""
    def pick(obj: dict, keys: tuple[str, ...]) -> dict:
        return {k: copy.deepcopy(obj[k]) for k in keys if k in obj}

    template: dict = {}
    template["scenarios"] = {key: pick(value, ("label", "summary", "decision_hint", "public")) for key, value in book["scenarios"].items()}
    template["hypotheses"] = [pick(h, ("title", "why", "confirm", "public", "ask")) for h in book["hypotheses"]]
    template["customer_questions"] = [pick(q, ("q",)) for q in book["customer_questions"]]
    template["customer_requests"] = [{**pick(g, ("title",)), "items": [pick(i, ("what", "how", "msg")) for i in g["items"]]} for g in book["customer_requests"]]
    template["default_metrics_check"] = dict(book["default_metrics_check"])
    template["facts"] = [pick(f, ("label", "ask", "how_to_get")) for f in book["facts"]]
    template["analysis_map"] = [pick(r, ("meaning", "next")) for r in book["analysis_map"]]
    template["script_rules"] = [pick(r, ("title", "meaning", "next")) for r in book.get("script_rules", [])]
    template["log_rules"] = [pick(r, ("title", "meaning", "fix", "ask")) for r in book.get("log_rules", [])]
    template["wiki"] = {key: pick(value, ("why",)) for key, value in book["wiki"].items()}
    return template


def playbook_strings(book: dict) -> list[str]:
    found: dict[str, None] = {}
    _collect_strings(playbook_template(book), found)
    return list(found)


# ---------------------------------------------------------------------------------------------- patterns
@lru_cache(maxsize=None)
def pattern(section: str, name: str | None = None, lang: str | None = None) -> str:
    """Regex alternatives for one pattern: for the given language, or for every language when none is given."""
    parts: list[str] = []
    for code in LANGUAGES:
        if lang is not None and code != lang:
            continue
        data = load(code).get("patterns", {}).get(section)
        if data is None:
            continue
        value = data.get(name) if name is not None else data
        if isinstance(value, str) and value:
            parts.append(value)
    return "|".join(parts)


def scenario_hints(scenario: str, lang: str | None = None) -> list[tuple[str, float]]:
    hints: list[tuple[str, float]] = []
    for code in LANGUAGES:
        if lang is not None and code != lang:
            continue
        for regex, weight in load(code).get("patterns", {}).get("scenario_hints", {}).get(scenario, []):
            hints.append((regex, float(weight)))
    return hints


def combine(english: str, section: str, name: str | None = None, lang: str | None = None) -> str:
    extra = pattern(section, name, lang)
    return f"(?:{english})|(?:{extra})" if extra else english


def language_of(text: str) -> str:
    """Language used to read the engineer's text: the one detected in it, else the one in use."""
    code = detect(text)
    return code if code in available() else get_language()


# ---------------------------------------------------------------------------------------------- detection
STOPWORDS = {
    "en": "the and is are was were this that with for not from have has had but they their there what when where which would could should about because while been being into only some "
          "metrics missing customer cluster cannot can't doesn't don't no data all after before still also does to of it my me our your how show give generate create paste scope checklist "
          "please send html table format need want can cx".split(),
    "pt": "o a os as um uma de do da dos das em no na nos nas que não nao com para por mais mas foi são sao está esta estão estao eu você voce ele ela eles elas isso isto muito também tambem "
          "cliente métricas metricas ainda depois antes tem têm tinha pelo pela seu sua nosso quando onde porque como já ja só so olá ola obrigado preciso "
          "gere gerar escopo colar mostre mostrar relatório relatorio resumo preciso quero".split(),
    "es": "el la los las un una de del en que no con para por más mas pero fue son está esta están estan yo usted ella ellos ellas eso esto muy también tambien cliente métricas metricas todavía "
          "todavia después despues antes tiene tienen tenía su sus nuestro cuando donde porque como ya solo hola gracias necesito "
          "genera generar alcance pegar muestra muéstrame informe quiero".split(),
    "fr": "le la les un une des du de en et est sont était etait ce cette ces que qui ne pas avec pour par plus mais je vous il elle ils elles très tres aussi client métriques metriques encore "
          "après apres avant a ont avait son sa ses notre quand où ou parce comme déjà deja seulement bonjour merci besoin "
          "génère générer périmètre perimetre coller montre rapport veux".split(),
    "de": "der die das den dem ein eine einen und ist sind war waren nicht mit für fuer von auf aus bei nach aber ich sie er es wir ihr sehr auch kunde metriken noch dann vor hat haben hatte sein "
          "seine unser wenn wo weil wie schon nur hallo danke brauche kann "
          "erstelle erzeuge umfang einfügen einfuegen zeige bericht möchte".split(),
    "it": "il lo la i gli le un una uno di del della dei delle in che non con per più piu ma è e sono era erano questo questa io lei lui loro molto anche cliente metriche ancora dopo prima ha hanno "
          "aveva suo sua nostro quando dove perché perche come già gia solo ciao grazie ho bisogno "
          "da genera crea ambito incollare mostra rapporto voglio".split(),
}
_SHARED = {"a", "e", "o", "no", "en", "de", "la", "le", "un", "una", "es", "es", "i", "ou", "ce", "se", "para", "por", "no", "con", "del", "uno", "ha", "sa", "son", "in", "da", "me", "genera", "can"}
_ACCENTS = {"pt": "ãõçâêôáéíóúà", "es": "ñ¿¡áéíóúü", "fr": "çœàâêîôûëïèéù", "de": "äöüß", "it": "àèéìòù"}
_ARABIC = re.compile(r"[\u0600-\u06FF]")
_STRIP = re.compile(r"```.*?```|`[^`]*`|https?://\S+|/subscriptions/\S+|\b\w*_\w*\b|[A-Za-z0-9]{8}-[0-9a-f-]{27,}", re.S | re.I)


def detect(text: str, minimum_hits: int = 2) -> str | None:
    """Best guess of the language of the text, or None when it is too short, mostly technical, or unclear."""
    cleaned = _STRIP.sub(" ", text)
    letters = [c for c in cleaned if c.isalpha()]
    if len(letters) < 6:
        return None
    arabic = len(_ARABIC.findall(cleaned))
    if arabic >= 4 and arabic / len(letters) > 0.3:
        return "ar"
    tokens = re.findall(r"[^\W\d_]+", cleaned.lower())
    if not tokens:
        return None
    scores: dict[str, float] = {}
    for code, words in STOPWORDS.items():
        vocabulary = set(words)
        hits = sum(1 for token in tokens if token in vocabulary and (token not in _SHARED or code == "en"))
        score = float(hits)
        if code != "en":
            score += 0.5 * sum(1 for token in tokens if any(ch in token for ch in _ACCENTS[code]))
        scores[code] = score
    best, runner_up = sorted(scores, key=scores.get, reverse=True)[:2]
    if scores[best] < minimum_hits or scores[best] < scores[runner_up] * 1.25:
        return None
    return best


# ---------------------------------------------------------------------------------------------- extraction of translatable strings
def _collect_ui(tree: ast.AST, found: dict[str, None]) -> None:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("_", "N_") and node.args:
            argument = node.args[0]
            if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                found.setdefault(argument.value)


def ui_strings() -> list[str]:
    found: dict[str, None] = {}
    for file in sorted(SOURCE_DIR.glob("*.py")):
        if file.name == "i18n.py":
            continue
        _collect_ui(ast.parse(file.read_text(encoding="utf-8")), found)
    from .reasoning import FLAG_LABELS  # local import: reasoning imports this module

    for label in FLAG_LABELS.values():
        found.setdefault(label)
    return list(found)


def placeholders(text: str) -> list[str]:
    return sorted(re.findall(r"\{(\w+)\}", text))


def template(book: dict) -> dict:
    """Skeleton of a language file: every English text to translate, plus the pattern sections to fill."""
    from .extract import FLAGS, SCENARIO_HINTS  # local import: extract imports this module

    return {
        "ui": {text: text for text in ui_strings()},
        "chrome": _load_english_chrome(),
        "playbook": {text: text for text in playbook_strings(book)},
        "patterns": {
            "flags": {name: "" for name in FLAGS},
            "scenario_hints": {name: [] for name in SCENARIO_HINTS},
            "negation": "", "conjunction": "", "yes": "", "no": "", "done": "", "report": "", "restart": "",
            "none_words": "", "ok_words": "", "some_words": "", "healthy": "", "broken": "", "default_ok": "", "resolution": "", "scope": "", "checklist": "", "message": "",
        },
    }


_PROTECTED = re.compile(r"`[^`]+`|(?<![\w-])--?[a-z][\w-]*|<[\w .-]+>|\b(?:kubectl|az)\b|\b\w+_\w+\b|[\w.-]+\.(?:txt|log|yaml|json|ps1)\b|https?://\S+|\{\w+\}")


def _protected(text: str) -> list[str]:
    return sorted(token.strip("`") for token in _PROTECTED.findall(text))


def _check_text(english: str, value: str, label: str, errors: list[str]) -> None:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{label}: empty translation for {english[:60]!r}")
    elif placeholders(english) != placeholders(value):
        errors.append(f"{label}: placeholders differ for {english[:60]!r}")
    elif _protected(english) != _protected(value):
        errors.append(f"{label}: code, commands or flags changed in {english[:60]!r}: {sorted(set(_protected(english)) ^ set(_protected(value)))[:6]}")
    elif english[:1].isspace() != value[:1].isspace() or english[-1:].isspace() != value[-1:].isspace():
        errors.append(f"{label}: leading/trailing space differs for {english[:60]!r}")
    elif "|" in value and "|" not in english:
        errors.append(f"{label}: '|' would break Markdown tables in {english[:60]!r}")


def check(code: str, book: dict) -> list[str]:
    """Problems found in knowledge/i18n/<code>.json compared with the English source (empty list when it is complete)."""
    path = I18N_DIR / f"{code}.json"
    if not path.exists():
        return [f"{path.name} does not exist"]
    data = json.loads(path.read_text(encoding="utf-8"))
    source = template(book)
    errors: list[str] = []
    for section in ("ui", "playbook"):
        translated = data.get(section, {})
        for english in source[section]:
            if english not in translated:
                errors.append(f"{section}: missing {english[:60]!r}")
            else:
                _check_text(english, translated[english], section, errors)
    chrome_source = source["chrome"]
    for key, english in chrome_source.items():
        value = data.get("chrome", {}).get(key)
        if not value or placeholders(english) != placeholders(value):
            errors.append(f"chrome: bad or missing {key}")
    patterns = data.get("patterns", {})
    for section, english in source["patterns"].items():
        value = patterns.get(section)
        if value is None:
            errors.append(f"patterns: missing {section}")
        elif section == "flags":
            for name in english:
                _check_regex(value.get(name, ""), f"patterns.flags.{name}", errors, allow_empty=True)
        elif section == "scenario_hints":
            for name in english:
                for index, item in enumerate(value.get(name, [])):
                    if not (isinstance(item, list) and len(item) == 2 and isinstance(item[1], (int, float))):
                        errors.append(f"patterns.scenario_hints.{name}[{index}]: expected [regex, weight]")
                    else:
                        _check_regex(item[0], f"patterns.scenario_hints.{name}[{index}]", errors)
                if not value.get(name):
                    errors.append(f"patterns.scenario_hints.{name}: empty")
        else:
            _check_regex(value, f"patterns.{section}", errors)
    return errors


def _check_regex(value: str, label: str, errors: list[str], allow_empty: bool = False) -> None:
    if not value:
        if not allow_empty:
            errors.append(f"{label}: empty")
        return
    try:
        compiled = re.compile(value, re.I)
    except re.error as error:
        errors.append(f"{label}: invalid regex ({error})")
        return
    if compiled.search(""):
        errors.append(f"{label}: matches the empty string")


def todo(code: str, book: dict) -> dict:
    """English texts that still need a translation in knowledge/i18n/<code>.json (or whose translation broke code/placeholders)."""
    path = I18N_DIR / f"{code}.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    source = template(book)
    result: dict = {}
    for section in ("ui", "playbook"):
        translated = data.get(section, {})
        pending = {}
        for english in source[section]:
            problems: list[str] = []
            if english in translated:
                _check_text(english, translated[english], section, problems)
            if english not in translated or problems:
                pending[english] = ""
        result[section] = pending
    result["chrome"] = {key: english for key, english in source["chrome"].items() if not data.get("chrome", {}).get(key)}
    return result


def apply(code: str, answers: dict, book: dict) -> None:
    """Merge translated texts into the language file and drop texts that no longer exist in the English source."""
    path = I18N_DIR / f"{code}.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"ui": {}, "chrome": {}, "playbook": {}, "patterns": {}}
    source = template(book)
    for section in ("ui", "playbook"):
        merged = {**data.get(section, {}), **{k: v for k, v in answers.get(section, {}).items() if v}}
        data[section] = {english: merged[english] for english in source[section] if english in merged}
    data["chrome"] = {**data.get("chrome", {}), **{k: v for k, v in answers.get("chrome", {}).items() if v}}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    from .knowledge import _english_playbook

    if "--template" in sys.argv:
        target = I18N_DIR / "_template.json"
        target.write_text(json.dumps(template(_english_playbook()), ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"Wrote {target} ({len(ui_strings())} UI strings)")
    if "--todo" in sys.argv:
        code = sys.argv[sys.argv.index("--todo") + 1]
        work = I18N_DIR / "_work"
        work.mkdir(exist_ok=True)
        pending = todo(code, _english_playbook())
        (work / f"todo_{code}.json").write_text(json.dumps(pending, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{code}: {sum(len(v) for v in pending.values())} texts to translate -> {work / f'todo_{code}.json'}")
    if "--apply" in sys.argv:
        code = sys.argv[sys.argv.index("--apply") + 1]
        answers = json.loads((I18N_DIR / "_work" / f"done_{code}.json").read_text(encoding="utf-8"))
        apply(code, answers, _english_playbook())
        print(f"{code}: merged")
    if "--check" in sys.argv:
        problems = check(sys.argv[sys.argv.index("--check") + 1], _english_playbook())
        print("OK" if not problems else "\n".join(problems[:80]) + (f"\n... {len(problems)} problems" if len(problems) > 80 else ""))
        sys.exit(1 if problems else 0)
