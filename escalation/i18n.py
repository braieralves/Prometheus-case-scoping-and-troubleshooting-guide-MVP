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


# ---------------------------------------------------------------------------------------------- playbook overlay
def _merge(base, overlay):
    if overlay is None:
        return base
    if isinstance(base, dict) and isinstance(overlay, dict):
        merged = dict(base)
        for key, value in overlay.items():
            merged[key] = _merge(base[key], value) if key in base else value
        return merged
    if isinstance(base, list) and isinstance(overlay, list) and len(base) == len(overlay):
        return [_merge(b, o) for b, o in zip(base, overlay)]
    return overlay


def localize_playbook(book: dict, code: str) -> dict:
    overlay = load(code).get("playbook")
    return _merge(book, overlay) if overlay else book


# Fields of the playbook that are translated; everything else (ids, weights, URLs, regexes, commands' flags) is shared.
def playbook_template(book: dict) -> dict:
    def pick(obj: dict, keys: tuple[str, ...]) -> dict:
        return {k: copy.deepcopy(obj[k]) for k in keys if k in obj}

    template: dict = {}
    template["scenarios"] = {key: pick(value, ("label", "summary", "examples", "decision_hint")) for key, value in book["scenarios"].items()}
    template["hypotheses"] = [pick(h, ("id", "title", "why", "confirm")) for h in book["hypotheses"]]
    template["customer_questions"] = [pick(q, ("id", "q", "why")) for q in book["customer_questions"]]
    template["customer_requests"] = [
        {**pick(g, ("id", "title", "intro")), "items": [pick(i, ("what", "how")) for i in g["items"]]} for g in book["customer_requests"]]
    template["default_metrics_check"] = dict(book["default_metrics_check"])
    template["facts"] = [pick(f, ("key", "label", "ask", "how_to_get")) for f in book["facts"]]
    template["analysis_map"] = [pick(r, ("meaning", "next")) for r in book["analysis_map"]]
    template["wiki"] = {key: pick(value, ("why",)) for key, value in book["wiki"].items()}
    template["starter_project"] = {"prerequisites": list(book["starter_project"]["prerequisites"]),
                                   "outputs": [[name, what] for name, what in book["starter_project"]["outputs"]]}
    return template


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
          "metrics missing customer cluster cannot can't doesn't don't no data all after before still also does".split(),
    "pt": "o a os as um uma de do da dos das em no na nos nas que não nao com para por mais mas foi são sao está esta estão estao eu você voce ele ela eles elas isso isto muito também tambem "
          "cliente métricas metricas ainda depois antes tem têm tinha pelo pela seu sua nosso quando onde porque como já ja só so olá ola obrigado preciso".split(),
    "es": "el la los las un una de del en que no con para por más mas pero fue son está esta están estan yo usted ella ellos ellas eso esto muy también tambien cliente métricas metricas todavía "
          "todavia después despues antes tiene tienen tenía su sus nuestro cuando donde porque como ya solo hola gracias necesito".split(),
    "fr": "le la les un une des du de en et est sont était etait ce cette ces que qui ne pas avec pour par plus mais je vous il elle ils elles très tres aussi client métriques metriques encore "
          "après apres avant a ont avait son sa ses notre quand où ou parce comme déjà deja seulement bonjour merci besoin".split(),
    "de": "der die das den dem ein eine einen und ist sind war waren nicht mit für fuer von auf aus bei nach aber ich sie er es wir ihr sehr auch kunde metriken noch dann vor hat haben hatte sein "
          "seine unser wenn wo weil wie schon nur hallo danke brauche kann".split(),
    "it": "il lo la i gli le un una uno di del della dei delle in che non con per più piu ma è e sono era erano questo questa io lei lui loro molto anche cliente metriche ancora dopo prima ha hanno "
          "aveva suo sua nostro quando dove perché perche come già gia solo ciao grazie ho bisogno".split(),
}
_SHARED = {"a", "e", "o", "no", "en", "de", "la", "le", "un", "una", "es", "es", "i", "ou", "ce", "se", "para", "por", "no", "con", "del", "uno", "ha", "sa", "son"}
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
        "playbook": playbook_template(book),
        "patterns": {
            "flags": {name: "" for name in FLAGS},
            "scenario_hints": {name: [] for name in SCENARIO_HINTS},
            "negation": "", "conjunction": "", "yes": "", "no": "", "done": "", "report": "", "restart": "",
            "none_words": "", "ok_words": "", "some_words": "", "healthy": "", "broken": "", "default_ok": "",
        },
    }


_PROTECTED = re.compile(r"`[^`]+`|(?<![\w-])--?[a-z][\w-]*|<[\w .-]+>|\b(?:kubectl|az)\b|\b\w+_\w+\b|[\w.-]+\.(?:txt|log|yaml|json|ps1)\b|https?://\S+|\{\w+\}")


def _protected(text: str) -> list[str]:
    return sorted(token.strip("`") for token in _PROTECTED.findall(text))


def _shape(base, other, path: str, errors: list[str]) -> None:
    if isinstance(base, dict):
        if not isinstance(other, dict) or set(base) != set(other):
            errors.append(f"{path}: keys differ")
            return
        for key in base:
            _shape(base[key], other[key], f"{path}.{key}", errors)
    elif isinstance(base, list):
        if not isinstance(other, list) or len(base) != len(other):
            errors.append(f"{path}: list length differs")
            return
        for index, (b, o) in enumerate(zip(base, other)):
            _shape(b, o, f"{path}[{index}]", errors)
    elif isinstance(base, str):
        if not isinstance(other, str) or not other.strip():
            errors.append(f"{path}: missing translation")
        elif path.endswith((".id", ".key")):
            if base != other:
                errors.append(f"{path}: must not change")
        elif _protected(base) != _protected(other):
            errors.append(f"{path}: code, commands, flags or placeholders changed: {sorted(set(_protected(base)) ^ set(_protected(other)))[:6]}")


def check(code: str, book: dict) -> list[str]:
    """Problems found in knowledge/i18n/<code>.json compared with the English source (empty list when it is complete)."""
    path = I18N_DIR / f"{code}.json"
    if not path.exists():
        return [f"{path.name} does not exist"]
    data = json.loads(path.read_text(encoding="utf-8"))
    source = template(book)
    errors: list[str] = []
    ui = data.get("ui", {})
    for key in source["ui"]:
        if key not in ui:
            errors.append(f"ui: missing {key[:60]!r}")
            continue
        value = ui[key]
        if not value.strip():
            errors.append(f"ui: empty translation for {key[:60]!r}")
        elif placeholders(key) != placeholders(value):
            errors.append(f"ui: placeholders differ for {key[:60]!r}")
        elif _protected(key) != _protected(value):
            errors.append(f"ui: code, commands or flags changed in {key[:60]!r}: {sorted(set(_protected(key)) ^ set(_protected(value)))[:6]}")
        elif key[:1].isspace() != value[:1].isspace() or key[-1:].isspace() != value[-1:].isspace():
            errors.append(f"ui: leading/trailing space differs for {key[:60]!r}")
        elif "|" in value and "|" not in key:
            errors.append(f"ui: '|' would break Markdown tables in {key[:60]!r}")
    chrome_source = source["chrome"]
    for key, english in chrome_source.items():
        value = data.get("chrome", {}).get(key)
        if not value or placeholders(english) != placeholders(value):
            errors.append(f"chrome: bad or missing {key}")
    _shape(source["playbook"], data.get("playbook", {}), "playbook", errors)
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


if __name__ == "__main__":
    from .knowledge import _english_playbook

    if "--template" in sys.argv:
        target = I18N_DIR / "_template.json"
        target.write_text(json.dumps(template(_english_playbook()), ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"Wrote {target} ({len(ui_strings())} UI strings)")
    if "--check" in sys.argv:
        problems = check(sys.argv[sys.argv.index("--check") + 1], _english_playbook())
        print("OK" if not problems else "\n".join(problems[:80]) + (f"\n... {len(problems)} problems" if len(problems) > 80 else ""))
        sys.exit(1 if problems else 0)
