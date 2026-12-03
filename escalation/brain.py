"""The conversational layer: Claude Sonnet 5.5 understands what the engineer writes and answers like a colleague.

The model only produces the conversation (the reply and what it understood). The facts stay deterministic: the playbook, the
ranking of causes, the customer questions and the evidence checklist are appended by the engine when the model asks for them,
so commands and links never come from the model. When the model is unavailable the engine falls back to the built-in flow.
"""
from __future__ import annotations

import json
import re

from . import analyzer, i18n, llm
from .evidence import redact
from .extract import AKS_ID, AMW_ID, ARC_ID, DCR_ID, FLAGS, RESOURCE_ID
from .knowledge import playbook
from .reasoning import FLAG_LABELS, rank

HISTORY = 12
MAX_MESSAGE = 3500
MAX_ENTRY = 600
ACTIONS = ("chat", "show_plan", "show_requests", "generate_report", "restart")
NAME = re.compile(r"[A-Za-z_:][\w:.\-/]{2,80}")

SYSTEM = """You are the Prometheus Case Guide: a friendly, experienced colleague who helps a Microsoft support engineer scope and troubleshoot cases where Prometheus metrics are missing in Azure Monitor managed Prometheus (AKS and Azure Arc-enabled Kubernetes).

How to talk
- Chat like a senior teammate on a messenger: natural, warm, direct, short paragraphs. No headings, no report-style structure, no canned phrases, and do not open every message the same way.
- Use the engineer's own details (for example "Redis on AKS") so they feel understood. Mention only what is new; never restate the whole case or what they just told you.
- If they ask a question, answer it first, directly. If they are unsure or say they don't know, reassure them and keep moving instead of repeating the question.
- Ask at most one or two focused questions, only the ones that change the diagnosis. Never interrogate: when you already know the scenario, move on to the plan even if some details are missing, and say which extra detail would sharpen it.
- Keep replies short, normally under 120 words, unless the engineer asks for detail or an explanation.
- Reply in {language}. Keep commands, resource names and metric names exactly as they are.

What you know
- Support engineers have NO access to the customer's resources. Anything from the customer's cluster must be requested from the customer.
- The engineer CAN query the customer's Azure Monitor workspace in ASC: Azure Monitor Workspace > Query Prometheus Endpoint. For example `sum(up) by (cluster, job)` shows which jobs report. If no job reports, default metrics are missing too (all default metrics). If only some default jobs are missing it is partial. If only the customer's own jobs are missing it is custom metrics. Tell the engineer they can run it themselves there; never ask the customer to run it unless ASC cannot see the workspace.
- Scenarios: all_default (complete default metrics missing), partial_default (some default metrics or jobs missing), custom (the customer's own scrape jobs, PodMonitor, ServiceMonitor or app exporters are missing). For custom, it matters whether default metrics are collected, because a general "nothing is collected" problem comes first.
- Use only the facts in CASE and PLAYBOOK below. Do not invent commands, resource IDs, URLs, product behavior or numbers. If something is not covered, say what is uncertain and what to check or ask the customer.

What the app does for you
- When you choose the action "show_plan", the app appends, under your message, the ranked likely causes with their first checks, known issues, the questions to ask the customer and the checklist of evidence to request. So do not repeat those lists: write a short, natural lead-in instead. Choose "show_plan" once you know the scenario well enough (the platform and the default-metrics status can still be unknown) and the plan has not been shown yet. If it was already shown, use "chat" and discuss, unless the engineer asks for it again.
- "show_requests" shows only the customer questions and the evidence checklist again. "generate_report" creates the technical report when the engineer asks for it. "restart" starts a new case when they ask for one. Otherwise use "chat".

Answer with ONE JSON object and nothing else:
{{"reply": "your message to the engineer (markdown allowed)",
 "understanding": {{"scenario": "all_default | partial_default | custom | null", "confidence": "high | medium | low",
   "platform": "aks | arc | null", "default_metrics": "ok | partial | none | unsure | null",
   "missing_metrics": ["metric names the customer says are missing"], "working_metrics": ["metric names that work"], "jobs": ["job names"],
   "signals": ["only keys from SIGNALS that the engineer's words support"]}},
 "action": "chat | show_plan | show_requests | generate_report | restart",
 "suggestions": ["up to 3 short things the engineer might answer, only when your question has obvious answers; otherwise []"]}}
Use null or [] for anything the conversation does not say. Update the understanding with everything known so far, not only the last message.

Example of the tone (do not copy the words). Engineer: "customer has redis on aks and the redis metrics are not scraped". Reply: "Redis on AKS, so we are in custom-metrics territory. Before I lay out the plan: do the default metrics (kubelet, node, kube-state) still arrive? You can check in ASC under Azure Monitor Workspace > Query Prometheus Endpoint with `sum(up) by (cluster, job)`. If you don't know yet, tell me and I'll give you the plan anyway." with suggestions ["Default metrics are fine", "Nothing arrives at all", "I don't know yet"]."""


def _short(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "..."


def _mask(text: str) -> str:
    """Resource IDs identify the customer's resources: the model only needs to know their kind."""
    for pattern, label in ((AKS_ID, "<AKS cluster resource ID>"), (ARC_ID, "<Arc cluster resource ID>"), (AMW_ID, "<workspace resource ID>"), (DCR_ID, "<DCR resource ID>")):
        text = pattern.sub(label, text)
    return redact(RESOURCE_ID.sub("<Azure resource ID>", text.replace("\\/", "/")))


def _parse(raw: str) -> dict | None:
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(raw[start:end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


class Brain:
    def __init__(self, complete=llm.complete) -> None:
        self.complete = complete

    @staticmethod
    def looks_like_evidence(text: str) -> bool:
        """Pasted diagnostic output goes to the analyzer, not to the conversation."""
        return analyzer.looks_like_report(text) or analyzer.looks_like_troubleshoot_dump(text)

    # ------------------------------------------------------------------ prompt
    def _state(self, engine, case) -> dict:
        facts = case.facts
        state = {
            "plan_already_shown": case.stage == "analysis", "report_generated": case.reported,
            "scenario": case.scenario, "scenario_guess": case.suggested,
            "platform": facts.get("platform"), "default_metrics": facts.get("default_status"),
            "missing_metrics": facts["metrics"], "working_metrics": facts.get("healthy_metrics", []), "jobs": facts["jobs"],
            "signals": sorted(case.flags), "cluster_id_known": bool(facts.get("aks_id") or facts.get("arc_id")),
            "workspace_id_known": bool(facts.get("amw_id")), "evidence_findings": [f["title"] for f in case.findings[:8]],
        }
        scenario = case.scenario or case.suggested
        if scenario:
            ranking = rank(scenario, case.ranking_flags(), case.evidence, limit=4)
            state["likely_causes_in_order"] = [{"title": r.title, "why": _short(r.data["why"], 240), "first_check": _short((r.data.get("confirm") or [""])[0], 200)} for r in ranking]
        return state

    def _prompt(self, engine, case, text: str) -> str:
        scenarios = {key: {"meaning": _short(value["summary"], 220)} for key, value in playbook()["scenarios"].items()}
        signals = {key: FLAG_LABELS.get(key, key) for key in FLAGS}
        history = [f"{'ENGINEER' if m['role'] == 'user' else 'GUIDE'}: {_short(_mask(m['text']), MAX_ENTRY)}" for m in case.transcript[:-1][-HISTORY:]]
        return "\n\n".join([
            SYSTEM.format(language=i18n.LANGUAGES.get(case.language, "English")),
            "PLAYBOOK\nscenarios: " + json.dumps(scenarios, ensure_ascii=False) + "\nSIGNALS: " + json.dumps(signals, ensure_ascii=False),
            "CASE\n" + json.dumps(self._state(engine, case), ensure_ascii=False),
            "CONVERSATION SO FAR\n" + ("\n".join(history) or "(this is the first message)"),
            "NEW MESSAGE FROM THE ENGINEER\n" + _mask(text)[:MAX_MESSAGE],
        ])

    # ------------------------------------------------------------------ understanding
    @staticmethod
    def _names(values) -> list[str]:
        return [v for v in values if isinstance(v, str) and NAME.fullmatch(v)][:8] if isinstance(values, list) else []

    def _apply(self, case, understanding) -> None:
        facts = case.facts
        u = understanding if isinstance(understanding, dict) else {}
        scenario = u.get("scenario")
        if scenario in playbook()["scenarios"]:
            case.suggested = scenario
            if str(u.get("confidence", "")).lower() in ("high", "medium"):
                case.scenario = scenario
        if u.get("platform") in ("aks", "arc"):
            facts["platform"] = u["platform"]
        status = u.get("default_metrics")
        if status in ("ok", "partial", "none", "unsure"):
            facts["default_status"] = status
            if status == "ok":
                case.flags.add("default_ok")
            elif status == "none":
                case.scenario = "all_default"  # nothing collected at all: the pipeline comes first
        for key, field in (("metrics", "missing_metrics"), ("healthy_metrics", "working_metrics"), ("jobs", "jobs")):
            known = facts.setdefault(key, [])
            known.extend(name for name in self._names(u.get(field)) if name not in known)
            del known[8:]
        case.flags |= {flag for flag in (u.get("signals") or []) if isinstance(flag, str) and flag in FLAGS}

    # ------------------------------------------------------------------ one turn
    def turn(self, engine, case, text: str) -> list[dict] | None:
        """The messages for this turn, or None when the model cannot answer (the engine then uses the built-in flow)."""
        code = i18n.detect(text) if len(text) <= 800 else None
        if code and code != case.language and code in i18n.available():
            case.language = code
            i18n.set_language(code)
        raw = self.complete(self._prompt(engine, case, text))
        if not raw:
            return None
        data = _parse(raw)
        if data is None and raw.lstrip().startswith(("{", "[")):
            return None
        reply = str((data or {}).get("reply") or (raw if data is None else "")).strip()
        if not reply:
            return None
        case.issue_texts.append(text)
        engine._merge(case, text)
        if data:
            self._apply(case, data.get("understanding"))
        action = data.get("action") if data and data.get("action") in ACTIONS else "chat"
        if action == "show_plan" and not (case.scenario or case.suggested):
            action = "chat"
        if case.scenario is None and case.suggested and action in ("show_plan", "show_requests"):
            case.scenario = case.suggested
        if case.scenario and case.stage in ("intro", "understanding", "default_check"):
            case.stage = "facts"
        suggestions = data.get("suggestions") if data else []
        replies = [{"label": s.strip()[:60], "value": "say:" + s.strip()[:60]} for s in suggestions if isinstance(s, str) and s.strip()][:3] if action == "chat" else []
        out = [{"role": "assistant", "text": reply[:3000], "quickReplies": replies, "ai": True}]
        if action == "show_plan":
            case.optional_asked = True
            out += engine._deliver_plan(case)
        elif action == "show_requests":
            case.stage = "analysis"
            out += engine.requests_messages(case)
        elif action == "generate_report":
            out += engine._dispatch(case, "", "report")
        elif action == "restart":
            return engine._dispatch(case, "", "restart")
        return out


def default() -> Brain | None:
    return Brain() if llm.enabled() else None
