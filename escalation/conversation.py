"""The case scoping flow: a staged dialogue that guides the support engineer through scoping and troubleshooting the case."""
from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field

from . import analyzer, customer_requests, diagrams, evidence, i18n, research as lookup, wiki
from . import scope as case_scope
from .brain import _mask, _short
from .extract import AKS_ID, AMW_ID, ARC_ID, DCR_ID, RESOURCE_ID, classify, extract, find_resource_ids
from .i18n import _
from .knowledge import _english_playbook, known_issue, playbook, public_doc, wiki_entry
from .reasoning import FLAG_LABELS, Ranked, flag_label, rank


def _start_words(english: str, section: str) -> re.Pattern:
    extra = i18n.pattern(section)
    body = f"{english}|{extra}" if extra else english
    return re.compile(rf"^\s*(?:{body})(?![^\W\d_])", re.I)


YES = _start_words(r"yes|yep|yeah|correct|right|exactly|that'?s (?:it|right|correct)|confirm(?:ed)?|sounds right|ok(?:ay)?", "yes")
NO = _start_words(r"no|nope|nah|not really|stay in english", "no")
DONE = _start_words(r"that'?s all|that is all|nothing else|no more|done|skip|continue|go ahead|proceed|next", "done")
REPORT = re.compile(i18n.combine(r"\b(generate|create|build|give me|make|write)\b.*\breport\b|^\s*report\s*$", "report"), re.I)
RESTART = re.compile(i18n.combine(r"\b(new case|start over|restart|reset)\b", "restart"), re.I)
AKS_WORD = re.compile(r"\baks\b|azure kubernetes", re.I)
ARC_WORD = re.compile(r"\barc\b|arc-enabled|aks edge", re.I)
NONE_WORDS = re.compile(i18n.combine(r"\b(no|none|nothing|not at all|missing too|also missing|all missing|everything is missing)\b", "none_words"), re.I)
OK_WORDS = re.compile(i18n.combine(r"\b(yes|yep|fine|working|ok|okay|healthy|flowing|visible|collected|arriv\w+)\b", "ok_words"), re.I)
SOME_WORDS = re.compile(i18n.combine(r"\b(some|partial|partly|only)\b", "some_words"), re.I)
LONG_TEXT = 800
CX = re.compile(r"\bcx\b", re.I)
# What the engineer can ask for in their own words (the AI model understands more; these work without it, in every language of the guide).
SCOPE_ASK = re.compile(i18n.combine(r"\b(scope|scoping|das template|problem statement|boundaries)\b", "scope"), re.I)
CHECKLIST_ASK = re.compile(i18n.combine(
    r"\b(checklist|evidence (list|details)|(what|which) (data|evidence|logs?|information|files?)\b.{0,40}\b(ask|collect|request|gather|need|send)|"
    r"what (do|should|can|to) (i |we )?(need to |have to |must )?(ask|collect|request|gather)|what to (ask|collect|request|gather))", "checklist"), re.I)
MESSAGE_ASK = re.compile(i18n.combine(
    r"\b(draft|message|e-?mail|mail|reply|response|template)\b.{0,30}\b(customer|client)\b|\b(customer|client)\b.{0,20}\b(message|e-?mail|reply)\b", "message"), re.I)
HTML_ASK = re.compile(r"\bhtml\b", re.I)
GUIDE_ASK = re.compile(i18n.combine(r"\b(show|give|display|see|need|want|generate|explain|draw|create)\b.{0,30}\b(images?|diagrams?|pictures?|visuals?|figures?|illustrations?)\b|\b(visual guide|diagrams?)\b", "guide"), re.I)
REPORT_WORD = re.compile(r"(?<![\w.-])report(?![\w.-])", re.I)
RESOLUTION = re.compile(i18n.combine(
    r"\b(?:how\s+(?:do|can|could|should|to)\s+(?:i\s+|we\s+|you\s+)?(?:fix|solve|resolve|repair)|what(?:'s|\s+is)\s+the\s+(?:fix|solution|resolution|workaround)|"
    r"(?:give|tell|show|suggest)\s+(?:me\s+)?(?:a\s+|the\s+)?(?:fix|solution|resolution|workaround)|(?:fix|solve|resolve)\s+(?:it|this|the\s+(?:issue|problem|case))|"
    r"what\s+(?:should|do)\s+(?:i|we)\s+do\s+to\s+(?:fix|solve|resolve)|root\s+cause)\b", "resolution"), re.I)
DONT_KNOW = re.compile(r"\b(?:i\s*(?:do\s*not|don'?t)\s*know|not\s+sure|no\s+idea|dunno|unsure|unknown|n[aã]o\s+sei|no\s+s[eé]|ni\s+idea|je\s+ne\s+sais\s+pas|je\s+sais\s+pas|"
                       r"wei(?:ss|ß)\s+(?:ich\s+)?nicht|keine\s+ahnung|non\s+so|boh)\b|لا\s+أ?عرف|لست\s+متأكد|مش\s+عارف", re.I)


def msg(text: str, replies: list[tuple[str, str]] | None = None) -> dict:
    return {"role": "assistant", "text": text, "quickReplies": [{"label": l, "value": v} for l, v in (replies or [])]}


@dataclass
class Case:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    created: float = field(default_factory=time.time)
    stage: str = "intro"
    issue_texts: list[str] = field(default_factory=list)
    suggested: str | None = None
    scenario: str | None = None
    facts: dict = field(default_factory=lambda: {"aks_id": None, "arc_id": None, "amw_id": None, "dcr_id": None, "resource_ids": [], "platform": None, "default_status": None, "metrics": [], "jobs": [], "notes": []})
    flags: set[str] = field(default_factory=set)
    skipped: set[str] = field(default_factory=set)
    optional_asked: bool = False
    evidence: dict[str, list[str]] = field(default_factory=dict)
    findings: list[dict] = field(default_factory=list)
    report_status: str | None = None
    transcript: list[dict] = field(default_factory=list)
    reported: bool = False
    language: str = "en"
    language_asked: set[str] = field(default_factory=set)
    pending_language: dict | None = None
    ai_notice: bool = False
    guessed: bool = False
    images: list[dict] = field(default_factory=list)
    research_pending: bool = False
    research: dict | None = None
    scope: dict | None = None
    steps: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        data = dict(self.__dict__)
        data["flags"] = sorted(self.flags)
        data["skipped"] = sorted(self.skipped)
        data["language_asked"] = sorted(self.language_asked)
        return data

    @property
    def issue_text(self) -> str:
        return "\n".join(self.issue_texts)

    def all_text(self) -> str:
        return "\n".join(self.issue_texts + self.facts["notes"])

    def ranking_flags(self) -> set[str]:
        """Signals used for ranking; custom-job signals do not count when no metrics at all are collected (the pipeline comes first)."""
        if self.facts.get("default_status") == "none":
            return self.flags - {"custom_cfg", "podmonitor", "servicemonitor", "config_error", "scrape_failed", "basic_auth", "error_404"}
        return self.flags


class Engine:
    """Stateless dialogue logic; all state lives in the Case."""

    def __init__(self, report_builder=None, brain=None):
        self.report_builder = report_builder
        self.brain = brain

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _scenario_label(key: str) -> str:
        return playbook()["scenarios"][key]["label"]

    def _merge(self, case: Case, text: str) -> list[str]:
        """Merge extracted entities into the case and return short acknowledgements of what was new."""
        found = extract(text)
        notes = self._merge_resource_ids(case, find_resource_ids(text))
        for key in ("metrics", "jobs", "healthy_metrics"):
            fresh = [v for v in getattr(found, key) if v not in case.facts.setdefault(key, [])]
            if fresh:
                case.facts[key].extend(fresh)
                names = ", ".join(f"`{v}`" for v in fresh)
                notes.append({"metrics": _("metric name(s) {names}", names=names), "jobs": _("job name(s) {names}", names=names),
                              "healthy_metrics": _("working metric name(s) {names}", names=names)}[key])
        new_flags = found.flags - case.flags
        case.flags |= found.flags
        if not case.facts.get("platform"):
            platform_text = RESOURCE_ID.sub(" ", text.replace("\\/", "/"))
            if ARC_WORD.search(platform_text):
                case.facts["platform"] = "arc"
                notes.append(_("platform (Arc-enabled Kubernetes)"))
            elif AKS_WORD.search(platform_text):
                case.facts["platform"] = "aks"
                notes.append(_("platform (AKS)"))
        if "default_ok" in found.flags and not case.facts.get("default_status"):
            case.facts["default_status"] = "ok"
        if new_flags:
            case.facts["notes"].append(text.strip())
        return notes

    @staticmethod
    def _merge_resource_ids(case: Case, resource_ids: list[str]) -> list[str]:
        stored = case.facts.setdefault("resource_ids", [])
        seen = {value.casefold() for value in stored}
        notes: list[str] = []
        for resource_id in resource_ids:
            if resource_id.casefold() not in seen:
                stored.append(resource_id)
                seen.add(resource_id.casefold())
        text = "\n".join(stored)
        for key, pattern, label in (
            ("aks_id", AKS_ID, _("cluster resource ID")),
            ("arc_id", ARC_ID, _("cluster resource ID")),
            ("amw_id", AMW_ID, _("Azure Monitor workspace ID")),
            ("dcr_id", DCR_ID, _("DCR ID")),
        ):
            match = pattern.search(text)
            if match and not case.facts.get(key):
                case.facts[key] = match.group(0)
                notes.append(label)
        platforms = [platform for platform, pattern in (("aks", AKS_ID), ("arc", ARC_ID)) if pattern.search(text)]
        if len(platforms) == 1 and case.facts.get("platform") != platforms[0]:
            case.facts["platform"] = platforms[0]
            notes.append(_("platform (AKS)") if platforms[0] == "aks" else _("platform (Arc-enabled Kubernetes)"))
        return notes

    def _ranking(self, case: Case) -> list[Ranked]:
        return rank(case.scenario or "all_default", case.ranking_flags(), case.evidence)

    # ------------------------------------------------------------------ entry points
    def start(self, case: Case) -> list[dict]:
        i18n.set_language(case.language)
        out = [
            msg(_("Hi! I'm here to help you scope a Managed Prometheus missing-metrics case on AKS or Azure Arc-enabled Kubernetes. "
                  "I'll work out what to ask the customer, what to collect and what to check first, and I can write the technical report at the end. "
                  "You don't need resource IDs: you can't access the customer's resources, so I'll tell you what to request from them.\n\n"
                  "What did the customer report? Tell me in your own words what is missing, where they see it, and anything they already tried.")),
        ]
        case.stage = "understanding"
        return self._record(case, out)

    def reply(self, case: Case, text: str = "", action: str = "", files: list[tuple[str, bytes]] | None = None) -> list[dict]:
        i18n.set_language(case.language)
        text = (text or "").strip()
        if len(text) <= LONG_TEXT:
            text = CX.sub("customer", text)  # engineers write "cx" for the customer
        if files:
            case.transcript.append({"role": "user", "text": (text + "\n" if text else "") + "Attached: " + ", ".join(name for name, _data in files)})
            return self.analyze_files(case, files, text)
        if text:
            case.transcript.append({"role": "user", "text": text})
        if action.startswith("lang:"):
            return self._record(case, self._choose_language(case, action.split(":", 1)[1]))
        if case.pending_language:
            return self._record(case, self._answer_language(case, text, action))
        asked = self._maybe_ask_language(case, text, action)
        if asked:
            return self._record(case, asked)
        return self._record(case, self._process(case, text, action))

    def _intent(self, case: Case, text: str, action: str) -> str | None:
        """What a short message asks for once the plan was given: the scope (as HTML or text), the report, the customer message or the checklist."""
        if action or not text or len(text) > 120 or case.stage == "understanding":
            return None
        if SCOPE_ASK.search(text):
            return "scope_html" if HTML_ASK.search(text) else "scope"
        if REPORT.search(text) or REPORT_WORD.search(text):
            return "report"
        if MESSAGE_ASK.search(text):
            return "message"
        if CHECKLIST_ASK.search(text):
            return "checklist"
        if GUIDE_ASK.search(text):
            return "guide"
        return None

    def _process(self, case: Case, text: str, action: str) -> list[dict]:
        """What the engineer wrote or pressed, once the language is settled (the language is never changed without asking)."""
        intent = self._intent(case, text, action)
        if intent:
            return {"scope": lambda: self.case_scope_messages(case), "scope_html": lambda: self.case_scope_messages(case, html=True),
                    "report": lambda: self._report(case), "message": lambda: self.requests_messages(case),
                    "checklist": lambda: self.checklist_messages(case), "guide": lambda: self.guide_messages(case, full=True)}[intent]()
        if text and not action and case.stage == "analysis" and len(text) < LONG_TEXT and RESOLUTION.search(text) and not REPORT.search(text):
            return self._resolution_reply(case)
        notice: list[dict] = []
        if self.brain and text and not action:
            if self.brain.looks_like_evidence(text):
                return self._analyze_report(case, text)
            if not (RESTART.search(text) and len(text) < 40) and not REPORT.search(text):
                out = self.brain.turn(self, case, text)
                i18n.set_language(case.language)
                if out is not None:
                    return out
                if not case.ai_notice:
                    case.ai_notice = True
                    notice = [msg(_("I couldn't reach the AI assistant, so I'm using the built-in guide for now."))]
        return notice + self._dispatch(case, text, action)

    def _dispatch(self, case: Case, text: str, action: str) -> list[dict]:
        if action == "restart" or (text and RESTART.search(text) and len(text) < 40):
            fresh = Case(language=case.language, language_asked=set(case.language_asked))
            case.__dict__.update(fresh.__dict__)
            return self.start(case)
        if action == "report" or (text and REPORT.search(text)):
            return self._report(case)
        if action == "checklist":
            return self.checklist_messages(case)
        if action == "requests":
            return self.requests_messages(case)
        if action == "scope":
            return self.case_scope_messages(case)
        if action == "scope_html":
            return self.case_scope_messages(case, html=True)
        if action == "guide":
            return self.guide_messages(case, full=True)
        if action.startswith(("confirm:", "scenario:")):
            case.guessed = False
            return self._confirm_scenario(case, action.split(":", 1)[1])
        handler = {"understanding": self._understanding, "analysis": self._analysis, "done": self._analysis}.get(case.stage, self._understanding)
        return handler(case, text, action)

    # ------------------------------------------------------------------ language
    @staticmethod
    def _maybe_ask_language(case: Case, text: str, action: str) -> list[dict] | None:
        """When the engineer writes in another language than the current one, ask which language to continue in."""
        if not text or action or len(text) > LONG_TEXT or analyzer.looks_like_report(text) or analyzer.looks_like_troubleshoot_dump(text):
            return None
        code = i18n.detect(text)
        if not code or code == case.language or code in case.language_asked or code not in i18n.available():
            return None
        case.language_asked.add(code)
        case.pending_language = {"code": code, "text": text, "action": action}
        prompt = i18n.LANGUAGE_PROMPT[code]
        stay = i18n.LANGUAGE_PROMPT[case.language]["stay"]
        return [msg(prompt["ask"], [(prompt["yes"], f"lang:{code}"), (stay, f"lang:{case.language}")])]

    def _choose_language(self, case: Case, code: str) -> list[dict]:
        pending, case.pending_language = case.pending_language, None
        if code in i18n.available():
            case.language = code
        i18n.set_language(case.language)
        out = [msg(_("Continuing in {language}.", language=i18n.LANGUAGES[case.language]))]
        if pending and pending.get("text"):
            out += self._process(case, pending["text"], pending.get("action", ""))
        elif case.stage == "intro":
            out += self.start(case)
        return out

    def _answer_language(self, case: Case, text: str, action: str) -> list[dict]:
        """The engineer typed something instead of pressing a language button."""
        code = case.pending_language["code"]
        if text and NO.match(text):
            return self._choose_language(case, case.language)
        if text and not YES.match(text):
            # Typing a full answer in the new language counts as choosing it; the text is processed as a normal reply.
            return self._choose_language(case, code)
        pending = case.pending_language
        pending["text"] = ""
        return self._choose_language(case, code)

    @staticmethod
    def _record(case: Case, messages: list[dict]) -> list[dict]:
        case.transcript.extend({"role": "assistant", "text": m["text"]} for m in messages)
        return messages

    def _step(self, case: Case, key: str) -> None:
        """Records a step of the conversation once, in the order it happened (the sidebar lists only the steps that took place)."""
        self._derive_steps(case)
        if key not in case.steps:
            case.steps.append(key)

    @staticmethod
    def _derive_steps(case: Case) -> None:
        for key, happened in (("issue", bool(case.issue_texts)), ("scenario", bool(case.scenario))):
            if happened and key not in case.steps:
                case.steps.append(key)

    def summary(self, case: Case) -> dict:
        """Compact view of the case for the UI sidebar."""
        i18n.set_language(case.language)
        self._derive_steps(case)
        top = [{"title": r.title, "score": round(r.score, 1)} for r in self._ranking(case)[:3]] if case.scenario else []
        platform = {"aks": "AKS", "arc": "Arc-enabled Kubernetes"}.get(case.facts.get("platform") or "")
        default_status = {"ok": _("Flowing"), "none": _("Not collected"), "partial": _("Partly collected"), "unsure": _("Unknown, ask the customer")}.get(case.facts.get("default_status") or "")
        return {"steps": list(case.steps), "scenario": self._scenario_label(case.scenario) if case.scenario else None, "platform": platform, "defaultMetrics": default_status,
                "aksId": case.facts["aks_id"], "clusterId": case.facts.get("arc_id") if case.facts.get("platform") == "arc" else case.facts["aks_id"],
                "amwId": case.facts["amw_id"], "metrics": case.facts["metrics"], "jobs": case.facts["jobs"],
                "topCauses": top, "findings": len(case.findings), "reported": case.reported,
                "language": case.language, "rtl": case.language in i18n.RTL, "chrome": i18n.chrome(case.language)}

    # ------------------------------------------------------------------ stage 1: understanding
    def _understanding(self, case: Case, text: str, action: str) -> list[dict]:
        if action == "rephrase":
            return [msg(_("Enter the case description again, or add what was missed. Everything entered so far is evaluated together."))]
        if action == "unknown" or (text and len(text) < 60 and DONT_KNOW.search(text)):
            return self._dont_know(case)
        if case.suggested and YES.match(text):
            return self._confirm_scenario(case, case.suggested)
        if not text:
            return [msg(_("Nothing was entered. What did the customer report?"))]
        case.issue_texts.append(text)
        self._merge(case, text)
        result = classify(case.issue_text)
        case.suggested = result.scenario
        case.guessed = result.ambiguous  # the plan is shown anyway; buttons let the engineer switch the scenario
        return self._confirm_scenario(case, result.scenario)

    def _dont_know(self, case: Case) -> list[dict]:
        """The engineer cannot tell the scenario yet: say what to find out, and offer to continue with the best guess."""
        text = (_("No problem. To tell the scenarios apart, find out from the customer:") + "\n"
                + "- " + _("Which metrics or jobs are missing, and which ones still arrive?") + "\n"
                + "- " + _("You can check this one yourself: run `sum(up) by (cluster, job)` for this cluster in ASC (Azure Monitor Workspace > Query Prometheus Endpoint). No jobs at all means complete default metrics missing, some default jobs missing means partial, and only the customer's own jobs missing means custom metrics.") + "\n"
                + "- " + _("You can also check this yourself: in the workspace Metrics (or ASC > Azure Monitor Metrics), Active Time Series % Utilization or Events Per Minute Received % Utilization at 100%, or dropped events, means a quota problem; a sudden growth in series or cost, even below the limits, is an ingestion volume case.") + "\n"
                + "- " + _("When did it start, and what changed just before?"))
        replies: list[tuple[str, str]] = []
        if case.suggested:
            text += "\n\n" + _("Until you know, you can continue with the most likely scenario (**{scenario}**); the guide still lists the checks and the evidence to request.", scenario=self._scenario_label(case.suggested))
            replies.append((_("Continue with {scenario}", scenario=self._scenario_label(case.suggested)), f"confirm:{case.suggested}"))
            replies += [(self._scenario_label(k), f"scenario:{k}") for k in playbook()["scenarios"] if k != case.suggested]
        replies.append((_("Let me rephrase"), "rephrase"))
        return [msg(text, replies)]

    def _confirm_scenario(self, case: Case, key: str) -> list[dict]:
        if key not in playbook()["scenarios"]:
            return [msg(_("Unknown scenario. Pick one of the options above."))]
        case.scenario = key
        return self._deliver_plan(case)

    # ------------------------------------------------------------------ scope, how to start and the first message to the customer
    def _deliver_plan(self, case: Case) -> list[dict]:
        case.stage = "analysis"
        case.optional_asked = True
        case.research_pending = lookup.available()
        ranking = self._ranking(case)
        text = self.scope_text(case, ranking) + "\n\n" + "\n".join(self.network_pages())
        out = [msg(text)] + self.guide_messages(case) + self.har_messages(case)
        if case.research_pending:  # the deeper look comes next and the draft message for the customer follows it
            out[-1]["quickReplies"] = [{"label": label, "value": value} for label, value in self._options()]
            return out
        return out + self.requests_messages(case)

    def guide_messages(self, case: Case, full: bool = False) -> list[dict]:
        """The figures that explain what is needed to scope the case: the scope map and the data path (and the limits for quota cases), or all of them on request."""
        names = list(diagrams.FIGURES) if full else diagrams.figure_names(case)
        lines = [_("The scope map shows the four sections of the DAS scoping template and what is still to confirm with the customer. The data path shows where the data can be lost and marks where the likely causes of this case live.")]
        if "quota_gauge" in names:
            lines.append(_("The limits figure shows how to read the workspace utilization and how the limits can be raised."))
        if "scenario_tree" in names:
            lines.append(_("The decision tree shows how two checks in ASC tell the scenarios apart."))
        ordered = [n for n in names if n == "scenario_tree"] + [n for n in names if n != "scenario_tree"]
        return [msg("**" + _("Visual guide: what you need to scope this case") + "**\n" + " ".join(lines) + "\n\n" + diagrams.markdown(case, ordered),
                    self._options() if full else None)]

    def har_messages(self, case: Case) -> list[dict]:
        """When the screenshots come from a dashboard: collect a HAR file before concluding that metrics are missing."""
        if not customer_requests.dashboard_case(case):
            return []
        return [msg("**" + _("Dashboard screenshot: collect a HAR file") + "**\n"
                    + _("The screenshot comes from a dashboard. Before treating it only as missing metrics, ask the customer for a HAR file (browser trace) recorded while the dashboard loads with the empty panels. It shows whether the panel queries are sent and what they return (an empty result, an error or a 4xx or 5xx status), which tells a collection problem apart from a dashboard or data source problem. Also ask for the full query of one empty panel and the time range, and run the same query yourself in the workspace (Azure Monitor workspace > Query Prometheus Endpoint)."))]

    def case_scope_messages(self, case: Case, html: bool = False) -> list[dict]:
        """The case scope in the DAS scoping template, built from what is known so far (as text, or as HTML to paste into rich-text case notes)."""
        self._step(case, "scope")
        title = _("Case scope (DAS scoping template) as HTML, ready to paste") if html else _("Case scope (DAS scoping template)")
        body = "```html\n" + case_scope.build_html(case) + "\n```" if html else "```text\n" + case_scope.build(case) + "\n```"
        return [msg("**" + title + "**\n\n"
                    + _("A draft built from what is known so far. Complete what is marked \"To confirm with the customer\", adjust it to the case and use all the suggestions provided.")
                    + "\n\n" + body, self._options())]

    # ------------------------------------------------------------------ deeper look (public documentation and wiki)
    def _research_inputs(self, case: Case) -> tuple[dict[str, float], str]:
        """The weighted search terms and the case description for the research step; resource IDs are masked."""
        facts = case.facts
        ranking = self._ranking(case)[:3]
        scenario = playbook()["scenarios"][case.scenario]
        labels = [flag_label(flag) for flag in sorted(case.ranking_flags())]
        images = [image["summary"] for image in case.images if image.get("status") == "analyzed"][:3]
        query = lookup.build_query(
            [_mask(case.all_text())[:3000]] + images, facts["metrics"] + facts["jobs"],
            [scenario["label"], scenario["summary"]] + [item.title for item in ranking] + labels)
        lines = [f"What the engineer reported: {_short(_mask(case.issue_text), 1800)}", f"Scenario: {scenario['label']}. {_short(scenario['summary'], 240)}"]
        if facts.get("platform"):
            lines.append("Platform: " + {"aks": "AKS", "arc": "Azure Arc-enabled Kubernetes"}.get(facts["platform"], facts["platform"]))
        if facts["metrics"] or facts["jobs"]:
            lines.append("Missing metrics / jobs named: " + ", ".join(facts["metrics"] + facts["jobs"]))
        if labels:
            lines.append("Signals: " + ", ".join(labels))
        if images:
            lines.append("Customer screenshots show: " + " | ".join(_short(text, 240) for text in images))
        if case.findings:
            lines.append("Diagnostic findings: " + "; ".join(f["title"] for f in case.findings[:5]))
        lines.append("Most likely causes found so far: " + "; ".join(item.title for item in ranking))
        return query, "\n".join(lines)

    def research(self, case: Case) -> list[dict]:
        """The deeper look: public documentation and wiki excerpts matched to this case, as cited suggestions."""
        i18n.set_language(case.language)
        case.research_pending = False
        if not case.scenario:
            return []
        query, summary = self._research_inputs(case)
        scenario = case.scenario
        result = lookup.run(query, summary, case.language, self.brain.complete if self.brain else None)
        if case.scenario != scenario:  # the engineer switched scenario meanwhile; the new plan starts its own research
            return []
        out: list[dict] = []
        if result:
            case.research = result
            reply = msg(self.research_text(result))
            reply["ai"] = True  # shown at once, without the typing pause
            out.append(reply)
        return self._record(case, out + self.requests_messages(case))  # the draft message for the customer comes after the deeper look

    @staticmethod
    def research_text(result: dict) -> str:
        def bullet(item: dict) -> str:
            return f"- {item['point']} ([{item['title']}]({item['url']}))" if "point" in item else f"- [{item['title']}]({item['url']})"

        parts: list[str] = []
        if result["ai"]:
            parts.append("**" + _("A deeper look at this case") + "**" + (("\n\n" + result["summary"]) if result["summary"] else ""))
            if result["analysis"]:
                parts.append("**" + _("What the public documentation says") + "**\n" + "\n".join(bullet(i) for i in result["analysis"]))
            if result["scoping"]:
                parts.append("**" + _("Suggestions to scope the case (wiki)") + "**\n" + "\n".join(bullet(i) for i in result["scoping"]))
            if result["links"]:
                parts.append(_("Also worth reading:") + "\n" + "\n".join(bullet(i) for i in result["links"]))
        else:
            parts.append("**" + _("A deeper look at this case") + "**\n" + _("Pages that match what you described:") + "\n" + "\n".join(bullet(i) for i in result["links"]))
        return "\n\n".join(parts)

    @staticmethod
    def network_pages() -> list[str]:
        """The two wiki pages on network causes (firewall rules and AMPLS), suggested in every first analysis."""
        links = [wiki_entry(key) for key in ("tsgFirewall", "tsgAmpls")]
        return [_("Network paths (firewall, proxy, Private Link) are a common cause of missing data. See the wiki:")] + [f"- [{e['title']}]({e['url']})" for e in links]

    def requests_messages(self, case: Case) -> list[dict]:
        """The first message for the customer, ready to copy."""
        self._step(case, "plan")
        text = ("**" + _("Draft message to the customer") + "**\n\n"
                + (_("It quotes the log messages that were found and asks only for what the evidence calls for.") + "\n\n" if case.findings else "")
                + "```text\n" + customer_requests.first_message(case) + "\n```")
        buttons = self._options()
        if case.guessed:
            buttons += [(_("Continue with {scenario}", scenario=self._scenario_label(key)), f"scenario:{key}") for key in playbook()["scenarios"] if key != case.scenario]
        return [msg(text, buttons)]

    def checklist_messages(self, case: Case) -> list[dict]:
        """The complete list of questions and evidence, for the engineer who needs more than the first message."""
        return [msg(customer_requests.checklist(case), self._options())]

    @staticmethod
    def _first_sentence(text: str, limit: int = 220) -> str:
        return customer_requests.first_sentence(text, limit)

    def cause_lines(self, item: Ranked) -> list[str]:
        """One likely cause in a few lines: why, the first check, and the wiki and public documentation links."""
        lines = [self._first_sentence(item.data["why"], 150)]
        steps = item.data.get("confirm") or []
        if steps:
            lines.append(f"- {_('Check:')} {steps[0]}")
        links = []
        if item.data.get("wiki"):
            entry = wiki_entry(item.data["wiki"][0])
            links.append(f"{_('Internal wiki:')} [{entry['title']}]({entry['url']})")
        docs = item.data.get("docs") or []
        learn = next((key for key in docs if not key.startswith("prom")), None)
        prometheus = next((key for key in docs if key.startswith("prom")), None)
        if learn:
            doc = public_doc(learn)
            links.append(f"{_('Public docs:')} [{doc['title']}]({doc['url']})")
        if prometheus:
            doc = public_doc(prometheus)
            links.append(f"{_('Prometheus docs:')} [{doc['title'].removeprefix('Prometheus docs: ')}]({doc['url']})")
        if links:
            lines.append("- " + " · ".join(links))
        issues = [known_issue(issue_id) for issue_id in item.data.get("known_issues", [])[:2]]
        if issues:
            lines.append(f"- {_('Known issues:')} " + " · ".join(f"[{issue['title']}]({issue['url']})" for issue in issues))
        return lines

    def scope_text(self, case: Case, ranking: list[Ranked]) -> str:
        """The scenario with how to start, then the three most likely causes with their first check."""
        key = case.scenario or "all_default"
        scenario = playbook()["scenarios"][key]
        lines = [_("Scenario: **{label}**. {hint}", label=scenario["label"], hint=scenario["decision_hint"])]
        if key == "custom":
            status = case.facts.get("default_status") or "unsure"
            if status in ("ok", "partial", "unsure"):
                lines.append(playbook()["default_metrics_check"][status])
        lines.append("\n**" + _("Most likely causes") + "**")
        for index, item in enumerate(ranking[:3], 1):
            lines.append(f"\n**{index}. {item.title}**")
            lines.extend(self.cause_lines(item))
        return "\n".join(lines)

    # ------------------------------------------------------------------ analysis of what the customer sends back
    def _analysis(self, case: Case, text: str, action: str) -> list[dict]:
        if not text:
            return [msg(_("Paste the technical report or the findings to interpret, or describe what the customer found."))]
        if analyzer.looks_like_report(text) or analyzer.looks_like_troubleshoot_dump(text):
            return self._analyze_report(case, text)
        before = self._ranking(case)[:1]
        added = self._merge(case, text)
        case.issue_texts.append(text)
        after = self._ranking(case)
        out = []
        if before and after and before[0].id != after[0].id:
            out.append(msg(_("The new information changes the order. **{cause}** now comes first. Updated order:", cause=after[0].title) + "\n" + self._ranking_lines(after[:4])))
        elif added:
            out.append(msg(_("Noted: {items}. The top cause is still **{cause}**.", items=", ".join(added), cause=after[0].title)))
        hits = self._search(text)
        if hits:
            out.append(msg(_("Related wiki and documentation:") + "\n" + hits))
        if not out:
            out.append(msg(_("Noted. Attach the files the customer provided to update the scope of the case, or generate the technical report.")))
        out[-1]["quickReplies"] = [{"label": label, "value": value} for label, value in self._options()]
        return out

    def _resolution_reply(self, case: Case) -> list[dict]:
        """The engineer asks for the fix: stay within the purpose of the guide (scope the case, first checks, what to ask the customer)."""
        text = _("This guide scopes the case and prepares the first analysis: it does not troubleshoot or resolve the issue. For this case it gives you the likely causes with their first checks and links, the message to send to the customer, and the technical report. For the fix itself, follow the linked wiki pages and public documentation.")
        return [msg(text, self._options())]

    @staticmethod
    def _options() -> list[tuple[str, str]]:
        """The things the engineer can ask for at any time and in any order; every answer offers them again, until a new case is started."""
        return [(_("Show the case scope"), "scope"), (_("Show the case scope as HTML"), "scope_html"), (_("Show the visual guide"), "guide"), (_("Generate the technical report"), "report"), (_("Show the full evidence checklist"), "checklist")]

    def _ranking_lines(self, ranking: list[Ranked]) -> str:
        return "\n".join(f"{i}. {r.title}" for i, r in enumerate(ranking, 1))

    def _analyze_report(self, case: Case, text: str) -> list[dict]:
        parsed = analyzer.parse_any(text)
        self._merge_resource_ids(case, find_resource_ids(text))
        case.report_status = parsed.status
        case.findings = [f.__dict__ for f in parsed.findings]
        case.evidence = analyzer.evidence_by_hypothesis(parsed)
        counts = {s: sum(1 for f in parsed.findings if f.severity == s) for s in ("CRITICAL", "WARNING", "INFO")}
        if not parsed.findings:
            return [msg(_("No structured findings were found (`[CRITICAL]`, `[WARNING]`, `[INFO]`). Paste `technical-report.txt` from the diagnostic run, or describe what the customer sees."))]
        self._step(case, "files")
        summary = _("{total} findings: **{critical} critical, {warning} warning, {info} informational**", total=len(parsed.findings),
                    critical=counts["CRITICAL"], warning=counts["WARNING"], info=counts["INFO"])
        if parsed.status:
            summary += " " + _("(collection {status}).", status=parsed.status.lower())
        if parsed.status == "Incomplete":
            summary += " " + _("Remember an **Incomplete** collection means some evidence is Unknown, not healthy.")
        out = [msg(summary)]
        important = [f for f in parsed.findings if f.severity in ("CRITICAL", "WARNING")]
        lines = []
        for finding in important[:4]:
            line = f"- **[{finding.severity}] {finding.title}**"
            if finding.meaning:
                line += f": {self._first_sentence(finding.meaning, 160)}"
            lines.append(line)
        if lines:
            out[0]["text"] += "\n" + "\n".join(lines)
        else:
            out[0]["text"] += "\n" + _("No failure was reported. Check the collected logs next (`mdsd.err`, the `prometheus-collector` log) and the scrape configuration.")
        return out + self.scope_messages(case) + self.har_messages(case) + self.requests_messages(case)

    def _search(self, text: str) -> str:
        hits = wiki.search(text, limit=3)
        if hits:
            return "\n".join(f"- [{h.title}]({h.url})" + (f": _{h.excerpt[:200]}_" if h.excerpt else "") for h in hits)
        terms = set(re.findall(r"[a-z]{4,}", text.lower()))
        results = []
        for key, entry in _english_playbook()["wiki"].items():
            blob = (entry["title"] + " " + entry["why"]).lower()
            if len(terms & set(re.findall(r"[a-z]{4,}", blob))) >= 2:
                e = wiki_entry(key)
                results.append(f"- [{e['title']}]({e['url']}): {e['why']}")
        return "\n".join(results[:3])

    def analyze_archive(self, case: Case, name: str, data: bytes) -> list[dict]:
        """Analyzes one attached file (archive, log, text file or screenshot)."""
        i18n.set_language(case.language)
        case.transcript.append({"role": "user", "text": name})
        return self.analyze_files(case, [(name, data)])

    def analyze_files(self, case: Case, files: list[tuple[str, bytes]], text: str = "") -> list[dict]:
        """Analyzes the files the customer provided (zip, tar, gz, logs, text, templates, screenshots) as one body of evidence.

        The answer scopes the case and suggests the first checks and what to ask the customer next; it does not continue the investigation.
        """
        i18n.set_language(case.language)
        try:
            result = evidence.analyze_files(files)
        except evidence.EvidenceError as error:
            return self._record(case, [msg(_("The archive could not be analyzed: {reason}", reason=str(error)))])
        name = result.name
        if text and case.stage == "analysis":
            self._merge(case, text)
        self._step(case, "files")
        self._merge_resource_ids(case, result.resource_ids)
        analyzed = [image for image in result.images if image.status == "analyzed"]
        known = {(image["path"], image["summary"]) for image in case.images}
        case.images += [dict(image.__dict__) for image in result.images if (image.path, image.summary) not in known]
        header = _("**Evidence analyzed: {name}.** {files} files in {folders} folders.", name=name, files=result.files, folders=result.folders)
        if result.resource_ids:
            header += "\n" + _("Resource IDs") + f": {len(result.resource_ids)}."
            platform = {"aks": _("AKS cluster"), "arc": _("Azure Arc-enabled Kubernetes cluster")}.get(case.facts.get("platform"))
            if platform:
                header += " " + _("Platform") + f": **{platform}**."
        if result.unreadable:
            header += " " + _("{count} files could not be read (binary or too large).", count=result.unreadable)
        if result.key_files:
            shown_files = ", ".join(f"`{f}`" for f in result.key_files[:8])
            header += "\n" + _("Key files found: {items}.", items=shown_files + (" " + _("(+{count} more)", count=len(result.key_files) - 8) if len(result.key_files) > 8 else ""))
        header += self._image_notes(result.images)
        if not result.findings and not analyzed:
            header += "\n" + _("No known problem pattern was found in the files. Check the logs manually (`mdsd.err`, the `prometheus-collector` log) and ask the customer for what is missing from the request list.")
        out = [msg(header)]
        plan_follows = bool(analyzed or text) and case.stage != "analysis" and not case.reported
        if result.findings:
            case.findings = [f.__dict__ for f in result.findings]
            case.evidence = analyzer.evidence_by_hypothesis(analyzer.ParsedReport(result.findings, None, None, None, True))
            case.scope = {"components": result.components, "pods": result.pods, "files": result.files}
            if result.files > len(result.images):
                out += self.scope_messages(case, suggestions=not plan_follows)
                if not plan_follows:
                    out += self.har_messages(case) + self.requests_messages(case)
        elif result.resource_ids or analyzed:
            out[-1]["quickReplies"] = [{"label": label, "value": value} for label, value in self._options()]
        if analyzed or plan_follows:
            out += self._after_files(case, analyzed, text)
        return self._record(case, out)

    def _after_files(self, case: Case, analyzed: list, text: str) -> list[dict]:
        """What the engineer wrote and the screenshots show becomes part of the case; when no plan was given yet, it also starts the analysis.

        The engineer's words describe the issue and pick the scenario: a screenshot only shows it. A Grafana panel with no data means that
        the metrics are not being collected, like any other missing-metrics case, so the screenshot never chooses the scenario by itself.
        """
        shots = "\n".join(f"{image.summary}\n{image.text}".strip() for image in analyzed)
        if case.stage == "analysis" or case.reported:
            self._merge(case, shots)
            return []
        prompt = text + ("\n(Screenshot from the customer) " + shots if shots else "") if text else "(Screenshot from the customer) " + shots
        if self.brain:
            follow = self.brain.turn(self, case, prompt)
            i18n.set_language(case.language)
            if follow is not None:
                return follow
        return self._understanding(case, text or shots, "")

    @staticmethod
    def _image_notes(images: list) -> str:
        """What the screenshots show, and why any of them were not analyzed."""
        notes = ""
        analyzed = [image for image in images if image.status == "analyzed"]
        if analyzed:
            notes += "\n\n**" + _("Screenshots reviewed") + "**\n" + "\n".join(f"- `{image.path}`: {image.summary}" for image in analyzed)
        ai_off = [image for image in images if image.status == "skipped" and image.reason == "ai off"]
        other = [image for image in images if image.status != "analyzed" and image.reason != "ai off"]
        if ai_off:
            notes += "\n\n" + _("{count} screenshot(s) were not analyzed because the AI assistant is off. Turn it on (the GitHub Copilot CLI signed in, see the README, section Screenshots) to read screenshots.", count=len(ai_off))
        if other:
            notes += "\n\n" + _("{count} screenshot(s) could not be analyzed: {reason}", count=len(other), reason=other[0].reason)
        return notes

    def _finding_block(self, finding, seen: set[str]) -> str:
        lines = [f"**[{finding.severity}] {finding.title}**"]
        if finding.meaning:
            lines.append(finding.meaning)
        if finding.count:
            lines.append(_("Seen {count} time(s) in {files} file(s).", count=finding.count, files=len(finding.files) or 1)
                         + (" " + _("First seen {first}, last seen {last} (as logged).", first=finding.first_seen, last=finding.last_seen) if finding.first_seen else ""))
        samples = [e for e in finding.evidence if not e.startswith("+")]
        if samples:
            lines.append("```text")
            for number, item in enumerate(samples):
                path, _sep, excerpt = item.partition(": ")
                lines += ([""] if number else []) + [f"# {path}", excerpt or path]
            lines.append("```")
        extra = next((e for e in finding.evidence if e.startswith("+")), None)
        if extra:
            lines.append(_("(+{count} more)", count=extra[1:]))
        if finding.next_steps:
            lines.append(f"- {_('Fix:')} {finding.next_steps[0]}")
        hypothesis = next((h for h in playbook()["hypotheses"] if h["id"] == finding.hypothesis), None)
        if hypothesis and finding.hypothesis not in seen:
            seen.add(finding.hypothesis)
            hint = customer_requests.public_hint(hypothesis)
            if hint:
                lines.append(f"- {hint}")
            if hypothesis.get("wiki"):
                entry = wiki_entry(hypothesis["wiki"][0])
                lines.append(f"- {_('Internal wiki:')} [{entry['title']}]({entry['url']})")
        return "\n".join(lines)

    def evidence_scope(self, case: Case, focus: bool = True) -> str:
        """The troubleshooting scope the evidence supports: what is affected, where along the data path it fails, and what to check first."""
        components = {"token_adapter": _("Token adapter (gets the token that authorizes the data)"), "mdsd": _("mdsd (downloads the configuration and sends the data)"),
                      "metrics_extension": _("Metrics Extension (receives the scraped data and publishes it)"), "collector": _("Collector (scrapes the targets)"),
                      "script": _("Troubleshooting script output")}
        kinds = {"replicaset": _("ama-metrics replicaset pods"), "node": _("ama-metrics-node DaemonSet pods (Linux nodes)"),
                 "windows": _("ama-metrics-win-node DaemonSet pods (Windows nodes)"), "ksm": _("ama-metrics-ksm pods"), "operator": _("ama-metrics-operator-targets pods")}
        problems = [f for f in case.findings if f["severity"] in ("CRITICAL", "WARNING")]
        minor = [f for f in case.findings if f["severity"] == "INFO"]
        scope = case.scope or {}
        lines: list[str] = []
        cluster = case.facts.get("aks_id") or case.facts.get("arc_id")
        if cluster:
            platform = _("AKS cluster") if case.facts.get("aks_id") else _("Azure Arc-enabled Kubernetes cluster")
            lines.append(f"- {platform}: `{cluster}`")
        if scope.get("pods"):
            counts: dict[str, int] = {}
            for kind in scope["pods"].values():
                counts[kind] = counts.get(kind, 0) + 1
            lines.append("- " + _("Collected from: {items}.", items=", ".join(f"{number} {kinds[kind]}" for kind, number in counts.items())))
        first = min((f["first_seen"] for f in problems if f.get("first_seen")), default="")
        last = max((f["last_seen"] for f in problems if f.get("last_seen")), default="")
        if first:
            lines.append("- " + _("Problems logged between {first} and {last} (as logged).", first=first, last=last))
        path_lines = []
        for key, label in components.items():
            seen_pods = scope.get("components", {}).get(key)
            if seen_pods is None:
                continue
            titles = []
            for finding in problems:
                affected = {pod for path in finding.get("files", []) for comp, pod in [evidence.classify(path)] if comp == key}
                if affected or (key == "script" and any(evidence.classify(p)[0] == "script" for p in finding.get("files", []))):
                    share = f" ({_('{count} of {total} pods', count=len(affected), total=len(seen_pods))})" if seen_pods and affected else ""
                    titles.append(f"[{finding['severity']}] {finding['title']}{share}")
            path_lines.append(f"  - **{label}**: " + ("; ".join(titles) if titles else _("no known problem pattern in its logs")))
        if path_lines:
            lines.append("- " + _("What each component's logs show, in start-up order:"))
            lines += path_lines
            missing = [label for key, label in components.items() if key not in scope.get("components", {}) and key != "script"]
            if missing:
                lines.append("- " + _("Not in the evidence yet: {items}.", items="; ".join(missing)))
        if customer_requests.config_unreachable(case) and "dcr" in case.evidence:
            lines.append("- " + _("The collector reports that it has no configuration, but mdsd also cannot download it from Azure Monitor, so check the network path before the DCR itself."))
        if minor:
            lines.append("- " + _("Also seen, probably not the cause: {items}.", items="; ".join(f["title"] for f in minor[:3])))
        if focus:
            ranking = self._ranking(case)[:3]
            lines.append("\n**" + _("Focus the troubleshooting on") + "**")
            for index, item in enumerate(ranking, 1):
                lines.append(f"\n**{index}. {item.title}**")
                support = list(dict.fromkeys(note.split("] ", 1)[-1] for note in item.evidence))
                if support:
                    lines.append("- " + _("Supported by: {items}.", items="; ".join(support[:3])))
                lines.extend(self.cause_lines(item))
        return "\n".join(lines)

    def _suggestions(self, case: Case) -> str:
        """Where to look first for the causes the evidence supports (suggestions only; the guide does not continue the investigation)."""
        ranking = self._ranking(case)
        explained = customer_requests.config_unreachable(case)
        items = [r for r in ranking if r.id in case.evidence and not (explained and r.id == "dcr")][:2] or ranking[:2]
        lines: list[str] = []
        for number, item in enumerate(items, 1):
            lines.append(f"\n**{number}. {item.title}**")
            lines.extend(self.cause_lines(item))
        network = next((h for h in playbook()["hypotheses"] if h["id"] == "network"), None)
        if network and network.get("confirm") and all(item.id != "network" for item in items):
            lines.append("\n**" + _("Where to look first in the cluster logs") + f"**\n- {_('Check:')} {network['confirm'][0]}")
        return "\n".join(lines)

    def scope_messages(self, case: Case, suggestions: bool = True) -> list[dict]:
        if not case.findings:
            return []
        text = "**" + _("Troubleshooting scope (from the evidence)") + "**\n" + self.evidence_scope(case, focus=False)
        if suggestions:
            text += "\n\n**" + _("Suggestions for the first checks") + "**\n" + self._suggestions(case).lstrip("\n")
        return [msg(text)]

    # ------------------------------------------------------------------ report
    def _report(self, case: Case) -> list[dict]:
        if self.report_builder is None:
            return [msg(_("The report builder is not available in this session."))]
        paths = self.report_builder(case)
        case.reported = True
        self._step(case, "report")
        links = " | ".join(f"[{label}](/api/report?case={case.id}&format={fmt})" for label, fmt in ((_("Open technical report (HTML)"), "html"), (_("Download Markdown"), "md")))
        return [msg(_("Your technical report is ready: the case summary, the likely causes with their first checks and links, and the draft message for the customer.") + f"\n\n{links}",
                    self._options() + [(_("Start a new case"), "restart")])]
