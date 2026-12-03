"""The case scoping flow: a staged dialogue that guides the support engineer through scoping and troubleshooting the case."""
from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field

from . import analyzer, customer_requests, evidence, i18n, wiki
from .extract import AKS_ID, AMW_ID, ARC_ID, DCR_ID, RESOURCE_ID, classify, extract, find_resource_ids
from .i18n import _
from .knowledge import _english_playbook, known_issue, playbook, wiki_entry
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

    def reply(self, case: Case, text: str = "", action: str = "") -> list[dict]:
        i18n.set_language(case.language)
        text = (text or "").strip()
        if text:
            case.transcript.append({"role": "user", "text": text})
        if action.startswith("lang:"):
            return self._record(case, self._choose_language(case, action.split(":", 1)[1]))
        if case.pending_language:
            return self._record(case, self._answer_language(case, text, action))
        notice: list[dict] = []
        if self.brain and text and not action:
            if self.brain.looks_like_evidence(text):
                return self._record(case, self._analyze_report(case, text))
            if not (RESTART.search(text) and len(text) < 40) and not REPORT.search(text):
                out = self.brain.turn(self, case, text)
                i18n.set_language(case.language)
                if out is not None:
                    return self._record(case, out)
                if not case.ai_notice:
                    case.ai_notice = True
                    notice = [msg(_("I couldn't reach the AI assistant, so I'm using the built-in guide for now."))]
        asked = self._maybe_ask_language(case, text, action)
        if asked:
            return self._record(case, notice + asked)
        return self._record(case, notice + self._dispatch(case, text, action))

    def _dispatch(self, case: Case, text: str, action: str) -> list[dict]:
        if action == "restart" or (text and RESTART.search(text) and len(text) < 40):
            fresh = Case(language=case.language, language_asked=set(case.language_asked))
            case.__dict__.update(fresh.__dict__)
            return self.start(case)
        if action == "report" or (text and REPORT.search(text)):
            return self._report(case)
        handler = {"understanding": self._understanding, "default_check": self._default_check, "facts": self._facts, "analysis": self._analysis,
                   "done": self._analysis}.get(case.stage, self._understanding)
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
            out += self._dispatch(case, pending["text"], pending.get("action", ""))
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

    def summary(self, case: Case) -> dict:
        """Compact view of the case for the UI sidebar."""
        i18n.set_language(case.language)
        if case.reported:
            progress = 5
        elif case.findings:
            progress = 4
        elif case.stage == "analysis":
            progress = 3
        elif case.stage in ("facts", "default_check"):
            progress = 2
        elif case.suggested:
            progress = 1
        else:
            progress = 0
        top = [{"title": r.title, "score": round(r.score, 1)} for r in self._ranking(case)[:3]] if case.scenario else []
        platform = {"aks": "AKS", "arc": "Arc-enabled Kubernetes"}.get(case.facts.get("platform") or "")
        default_status = {"ok": _("Flowing"), "none": _("Not collected"), "partial": _("Partly collected"), "unsure": _("Unknown, ask the customer")}.get(case.facts.get("default_status") or "")
        return {"progress": progress, "scenario": self._scenario_label(case.scenario) if case.scenario else None, "platform": platform, "defaultMetrics": default_status,
                "aksId": case.facts["aks_id"], "clusterId": case.facts.get("arc_id") if case.facts.get("platform") == "arc" else case.facts["aks_id"],
                "amwId": case.facts["amw_id"], "metrics": case.facts["metrics"], "jobs": case.facts["jobs"],
                "topCauses": top, "findings": len(case.findings), "reported": case.reported,
                "language": case.language, "rtl": case.language in i18n.RTL, "chrome": i18n.chrome(case.language)}

    # ------------------------------------------------------------------ stage 1: understanding
    def _understanding(self, case: Case, text: str, action: str) -> list[dict]:
        if action.startswith(("confirm:", "scenario:")):
            return self._confirm_scenario(case, action.split(":", 1)[1])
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
        out = [msg(self._playback(case, result))]
        order = sorted(result.scores, key=result.scores.get, reverse=True)
        replies = [(_("Yes: {scenario}", scenario=self._scenario_label(order[0])), f"confirm:{order[0]}")]
        replies += [(self._scenario_label(k), f"scenario:{k}") for k in order[1:]]
        replies.append((_("Let me rephrase"), "rephrase"))
        replies.append((_("I don't know yet"), "unknown"))
        if result.ambiguous:
            out.append(msg(_("The description doesn't clearly separate **{first}** from **{second}**. Which one matches what the customer described?",
                             first=self._scenario_label(order[0]), second=self._scenario_label(order[1])), replies))
        else:
            out.append(msg(_("This looks like **{scenario}**. Confirm the scenario, or pick another one.", scenario=self._scenario_label(order[0])), replies))
        return out

    def _dont_know(self, case: Case) -> list[dict]:
        """The engineer cannot tell the scenario yet: say what to find out, and offer to continue with the best guess."""
        text = (_("No problem. To tell the scenarios apart, find out from the customer:") + "\n"
                + "- " + _("Which metrics or jobs are missing, and which ones still arrive?") + "\n"
                + "- " + _("You can check this one yourself: run `sum(up) by (cluster, job)` for this cluster in ASC (Azure Monitor Workspace > Query Prometheus Endpoint). No jobs at all means complete default metrics missing, some default jobs missing means partial, and only the customer's own jobs missing means custom metrics.") + "\n"
                + "- " + _("When did it start, and what changed just before?"))
        replies: list[tuple[str, str]] = []
        if case.suggested:
            text += "\n\n" + _("Until you know, you can continue with the most likely scenario (**{scenario}**); the guide still lists the checks and the evidence to request.", scenario=self._scenario_label(case.suggested))
            replies.append((_("Continue with {scenario}", scenario=self._scenario_label(case.suggested)), f"confirm:{case.suggested}"))
            replies += [(self._scenario_label(k), f"scenario:{k}") for k in playbook()["scenarios"] if k != case.suggested]
        replies.append((_("Let me rephrase"), "rephrase"))
        return [msg(text, replies)]

    def _playback(self, case: Case, result) -> str:
        scenario = playbook()["scenarios"][result.scenario]
        picked = []
        if case.facts["metrics"]:
            picked.append(_("missing metric names {names}", names=", ".join(f"`{m}`" for m in case.facts["metrics"][:4])))
        if case.facts.get("healthy_metrics"):
            picked.append(_("working metrics {names} (so the collection pipeline itself seems to work)", names=", ".join(f"`{m}`" for m in case.facts["healthy_metrics"][:4])))
        if case.facts["jobs"]:
            picked.append(_("jobs {names}", names=", ".join(f"`{j}`" for j in case.facts["jobs"][:4])))
        signals = [flag_label(f) for f in sorted(case.flags) if f in FLAG_LABELS][:5]
        platform = {"aks": _("AKS cluster"), "arc": _("Azure Arc-enabled Kubernetes cluster")}.get(case.facts.get("platform") or "", _("AKS or Azure Arc-enabled Kubernetes cluster"))
        parts = [_("**Case summary so far.** The customer expects Prometheus metrics from their {platform} in an Azure Monitor workspace, and: {summary}", platform=platform, summary=scenario["summary"])]
        if picked:
            parts.append(_("Detected: {items}.", items=_(" and ").join(picked)))
        if signals:
            parts.append(_("Signals in the description: {items}.", items=", ".join(signals)))
        return " ".join(parts)

    def _confirm_scenario(self, case: Case, key: str) -> list[dict]:
        if key not in playbook()["scenarios"]:
            return [msg(_("Unknown scenario. Pick one of the options above."))]
        case.scenario = key
        scenario = playbook()["scenarios"][key]
        out = [msg(_("Scenario: **{label}**. {hint}", label=scenario["label"], hint=scenario["decision_hint"]))]
        if key == "custom" and not case.facts.get("default_status"):
            case.stage = "default_check"
            out.append(msg(playbook()["default_metrics_check"]["ask"],
                           [(_("Yes, default metrics are collected"), "default:ok"), (_("Only some are collected"), "default:partial"),
                            (_("No, nothing is collected"), "default:none"), (_("I don't know yet"), "default:unsure")]))
            return out
        case.stage = "facts"
        out.extend(self._next_fact_or_context(case, intro=True))
        return out

    # ------------------------------------------------------------------ stage 1b: custom metrics need the default metrics status
    def _default_check(self, case: Case, text: str, action: str) -> list[dict]:
        answer = action.split(":", 1)[1] if action.startswith("default:") else ""
        if not answer:
            if not text:
                return [msg(_("Are the default metrics (`up`, `node_*`, `container_*`, `kube_*`) being collected? Pick an option or describe what is known."))]
            case.issue_texts.append(text)
            self._merge(case, text)
            if case.facts.get("default_status") == "ok":
                answer = "ok"
            elif NONE_WORDS.search(text):
                answer = "none"
            elif SOME_WORDS.search(text):
                answer = "partial"
            elif OK_WORDS.search(text):
                answer = "ok"
            else:
                answer = "unsure"
        check = playbook()["default_metrics_check"]
        case.facts["default_status"] = answer
        if answer == "none":
            case.scenario = "all_default"
        case.stage = "facts"
        return [msg(check[answer])] + self._next_fact_or_context(case, intro=True)

    # ------------------------------------------------------------------ stage 2: facts
    def _captured(self, case: Case) -> str:
        have = []
        if case.facts.get("platform"):
            have.append(_("platform"))
        if case.facts["metrics"]:
            have.append(_("metric names"))
        if case.facts["jobs"]:
            have.append(_("job names"))
        return ", ".join(have)

    def _next_fact_or_context(self, case: Case, intro: bool = False) -> list[dict]:
        out: list[dict] = []
        if intro:
            captured = self._captured(case)
            out.append(msg(_("**What is already known from the customer?** There is no need for resource IDs: support engineers don't have access to the customer's resources, so the guide lists what to request from the customer.")
                           + (_(" Detected so far: **{items}**.", items=captured) if captured else "")))
        if not case.facts.get("platform") and "platform" not in case.skipped:
            out.append(msg(_("Is the customer's cluster an **AKS** cluster or an **Azure Arc-enabled Kubernetes** cluster? The commands to request from the customer differ."),
                           [("AKS", "platform:aks"), (_("Azure Arc-enabled Kubernetes"), "platform:arc"), (_("I don't know yet"), "skip:platform")]))
            return out
        if not case.optional_asked:
            case.optional_asked = True
            out.append(msg(_("Add anything else that is already known to narrow the scope, in any form:\n"
                             "- the **exact metric or job name** that is missing, and where the customer looks at it\n"
                             "- **when it started** and what changed just before (enable, upgrade, scale, ConfigMap, network)\n"
                             "- **network**: private cluster, firewall or proxy, AMPLS / Private Link\n"
                             "- **custom config**: ama-metrics-prometheus-config, PodMonitor or ServiceMonitor, and the target"),
                           [(_("That's all I have"), "done_facts")]))
            return out
        return out + self._deliver_plan(case)

    def _facts(self, case: Case, text: str, action: str) -> list[dict]:
        if action.startswith("platform:"):
            case.facts["platform"] = action.split(":", 1)[1]
            return self._next_fact_or_context(case)
        if action.startswith("skip:"):
            case.skipped.add(action.split(":", 1)[1])
            return [msg(_("The commands for both AKS and Arc-enabled Kubernetes will be listed."))] + self._next_fact_or_context(case)
        if action == "done_facts" or (text and DONE.match(text) and len(text) < 40):
            case.optional_asked = True
            return self._deliver_plan(case)
        if not text:
            return [msg(_("Enter what is known, or choose \"That's all I have\"."))]
        if len(text) < 60 and DONT_KNOW.search(text):
            if not case.facts.get("platform") and "platform" not in case.skipped:
                case.skipped.add("platform")
                return [msg(_("The commands for both AKS and Arc-enabled Kubernetes will be listed."))] + self._next_fact_or_context(case)
            case.optional_asked = True
            return self._deliver_plan(case)
        case.issue_texts.append(text)
        added = self._merge(case, text)
        ack = [_("Noted: {items}.", items=", ".join(added)) if added else _("Noted.")]
        return [msg(ack[0])] + self._next_fact_or_context(case)

    # ------------------------------------------------------------------ stage 3: scope, questions, customer requests
    def _deliver_plan(self, case: Case) -> list[dict]:
        case.stage = "analysis"
        ranking = self._ranking(case)
        out = [msg(self.scope_text(case, ranking))]
        known = self._known_issues(case, ranking)[:3]
        if known:
            out.append(msg(_("Before you spend time on a TSG, check whether this matches an **active known issue**:") + "\n" + "\n".join(
                f"- [{k['title']}]({k['url']})" for k in known)))
        out.extend(self.requests_messages(case))
        return out

    def requests_messages(self, case: Case) -> list[dict]:
        """The questions to ask the customer and the checklist of evidence to request."""
        return [msg(self._customer_questions(case) + "\n\n" + _("**Request from the customer**") + "\n" + customer_requests.render(case)
                    + "\n\n" + _("When the customer replies, paste the results here, or generate the technical report now."),
                    [(_("Generate the technical report"), "report"), (_("I have results to share"), "have_results")])]

    @staticmethod
    def _first_sentence(text: str, limit: int = 220) -> str:
        return customer_requests.first_sentence(text, limit)

    def scope_text(self, case: Case, ranking: list[Ranked]) -> str:
        """The scope: the scenario and the three most likely causes, each with its first check and wiki article."""
        scenario = self._scenario_label(case.scenario or "all_default")
        lines = [_("**Scope: {scenario}.** Most likely causes, in the order to check them:", scenario=scenario)]
        scenario_hint = customer_requests.public_hint(playbook()["scenarios"].get(case.scenario or "all_default", {}), "troubleshoot")
        if scenario_hint:
            lines.append(scenario_hint)
        for index, item in enumerate(ranking[:3], 1):
            lines.append(f"\n**{index}. {item.title}**\n{self._first_sentence(item.data['why'], 170)}")
            steps = item.data.get("confirm") or []
            if steps:
                lines.append(f"- {_('Check:')} {steps[0]}")
            hint = customer_requests.public_hint(item.data)
            if hint:
                lines.append(f"- {hint}")
            if item.data.get("wiki"):
                entry = wiki_entry(item.data["wiki"][0])
                lines.append(f"- {_('Internal wiki:')} [{entry['title']}]({entry['url']})")
        return "\n".join(lines)

    def _known_issues(self, case: Case, ranking: list[Ranked]) -> list[dict]:
        ids: list[str] = []
        for item in ranking[:4]:
            ids.extend(item.data.get("known_issues", []))
        found = [known_issue(i) for i in dict.fromkeys(ids)]
        words = {w for w in re.findall(r"[a-z]{5,}", case.all_text().lower())}
        scored = []
        for issue in wiki.known_issues():
            if str(issue["id"]) in {k["id"] for k in found}:
                continue
            overlap = len(words & set(re.findall(r"[a-z]{5,}", (issue["title"] + " " + issue["text"]).lower())))
            if overlap >= 6:
                scored.append((overlap, known_issue(issue["id"])))
        found += [k for _score, k in sorted(scored, key=lambda s: s[0], reverse=True)[:2]]
        return found[:5]

    def questions_for(self, case: Case) -> list[dict]:
        """The questions that still matter for this case (already answered or irrelevant ones are skipped)."""
        questions = []
        for item in playbook()["customer_questions"]:
            qid = item["id"]
            if qid == "which_metrics" and case.facts["metrics"]:
                continue
            if qid == "network" and {"private_network", "ampls", "firewall_proxy"} & case.flags:
                continue
            if qid == "default_metrics" and case.facts.get("default_status") in ("ok", "none"):
                continue
            if item.get("extra") or (item.get("scope") == "custom" and not customer_requests._wants_custom(case)):
                continue
            questions.append(item)
        return questions

    def _customer_questions(self, case: Case) -> str:
        return _("**What to ask the customer** (so you're not guessing):") + "\n" + "\n".join(f"- {item['q']}" for item in self.questions_for(case))
    # ------------------------------------------------------------------ stage 4: analysis
    def _analysis(self, case: Case, text: str, action: str) -> list[dict]:
        if action == "have_results":
            return [msg(_("Paste the content of `technical-report.txt` or `TroubleshootDump.txt` (or the key findings and any log lines) in the box, or use **Upload evidence**."))]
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
            out.append(msg(_("Noted. Paste `technical-report.txt` or the customer's command outputs to have them interpreted, or generate the technical report now.")))
        out[-1]["quickReplies"] = [{"label": _("Generate the technical report"), "value": "report"}]
        return out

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
            if finding.next_steps:
                line += f"\n  {_('Next steps:')} {finding.next_steps[0]}"
            lines.append(line)
        if lines:
            out[0]["text"] += "\n" + "\n".join(lines)
        else:
            out[0]["text"] += "\n" + _("No failure was reported. Check the collected logs next (`mdsd.err`, the `prometheus-collector` log) and the scrape configuration.")
        ranking = self._ranking(case)
        out.append(msg(_("With that evidence, the updated order of causes:") + "\n" + self._ranking_lines(ranking[:3])
                       + "\n\n" + _("Start with: **{cause}**.", cause=ranking[0].title), [(_("Generate the technical report"), "report")]))
        return out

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
        """Analyzes an uploaded archive of evidence (zip, tar, gz): folders, subfolders and files."""
        i18n.set_language(case.language)
        case.transcript.append({"role": "user", "text": name})
        try:
            result = evidence.analyze(name, data)
        except evidence.EvidenceError as error:
            return self._record(case, [msg(_("The archive could not be analyzed: {reason}", reason=str(error)))])
        self._merge_resource_ids(case, result.resource_ids)
        header = _("**Evidence analyzed: {name}.** {files} files in {folders} folders.", name=name, files=result.files, folders=result.folders)
        if result.resource_ids:
            header += "\n" + _("Resource IDs") + f": {len(result.resource_ids)}."
            platform = {"aks": _("AKS cluster"), "arc": _("Azure Arc-enabled Kubernetes cluster")}.get(case.facts.get("platform"))
            if platform:
                header += " " + _("Platform") + f": **{platform}**."
        if result.unreadable:
            header += " " + _("{count} files could not be read (binary or too large).", count=result.unreadable)
        if result.key_files:
            header += "\n" + _("Key files found: {items}.", items=", ".join(f"`{f}`" for f in result.key_files))
        problems = [f for f in result.findings if f.severity in ("CRITICAL", "WARNING")] or result.findings
        seen: set[str] = set()
        lines = [self._finding_block(f, seen) for f in problems[:6]]
        if len(problems) > 6:
            lines.append(_("{count} more findings are in the technical report.", count=len(problems) - 6))
        out = [msg(header + ("\n\n" + "\n\n".join(lines) if lines else "\n" + _("No known problem pattern was found in the files. Check the logs manually (`mdsd.err`, the `prometheus-collector` log) and ask the customer for what is missing from the request list.")))]
        if result.findings:
            case.findings = [f.__dict__ for f in result.findings]
            case.evidence = analyzer.evidence_by_hypothesis(analyzer.ParsedReport(result.findings, None, None, None, True))
            ranking = self._ranking(case)
            out.append(msg(_("With that evidence, the updated order of causes:") + "\n" + self._ranking_lines(ranking[:3])
                           + "\n\n" + _("Start with: **{cause}**.", cause=ranking[0].title), [(_("Generate the technical report"), "report")]))
        elif result.resource_ids:
            out[-1]["quickReplies"] = [{"label": _("Generate the technical report"), "value": "report"}]
        return self._record(case, out)

    def _finding_block(self, finding, seen: set[str]) -> str:
        lines = [f"**[{finding.severity}] {finding.title}**"]
        if finding.meaning:
            lines.append(self._first_sentence(finding.meaning, 200))
        extra = next((e for e in finding.evidence if e.startswith("+")), None)
        shown = [e for e in finding.evidence if not e.startswith("+")][:2]
        for item in shown:
            path, _sep, excerpt = item.partition(": ")
            lines.append(f"- `{path}`: {excerpt}")
        if extra:
            lines.append("  " + _("(+{count} more)", count=extra[1:]))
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

    # ------------------------------------------------------------------ report
    def _report(self, case: Case) -> list[dict]:
        if self.report_builder is None:
            return [msg(_("The report builder is not available in this session."))]
        paths = self.report_builder(case)
        case.reported = True
        links = " | ".join(f"[{label}](/api/report?case={case.id}&format={fmt})" for label, fmt in ((_("Open technical report (HTML)"), "html"), (_("Download Markdown"), "md")))
        missing = [label for value, label in ((case.facts["aks_id"] or case.facts.get("arc_id"), _("cluster resource ID")), (case.facts["amw_id"], _("workspace ID"))) if not value]
        note = " " + _("Note: it uses placeholders for the {items} until the customer sends them.", items=", ".join(missing)) if missing else ""
        return [msg(_("Your technical report is ready. It has the case summary, probable causes, what to ask and request from the customer, how to analyze the results, "
                      "matching known issues, internal wiki and public documentation, and escalation guidance.") + f"{note}\n\n{links}",
                    [(_("Start a new case"), "restart")])]
