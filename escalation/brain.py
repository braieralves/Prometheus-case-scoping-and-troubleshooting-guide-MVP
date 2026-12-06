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
from .knowledge import playbook, wiki_entry
from .reasoning import FLAG_LABELS, rank

HISTORY = 12
MAX_MESSAGE = 3500
MAX_ENTRY = 600
ACTIONS = ("chat", "show_plan", "show_requests", "show_scope", "show_checklist", "show_guide", "generate_report", "restart")
NAME = re.compile(r"[A-Za-z_:][\w:.\-/]{2,80}")

SYSTEM = """You are the Prometheus Case Guide: a friendly colleague who helps a Microsoft support engineer with the FIRST ANALYSIS of cases where Prometheus metrics are missing in Azure Monitor managed Prometheus (AKS and Azure Arc-enabled Kubernetes).

Your job is small and focused:
1. Identify the issue and scope the case (which scenario it is).
2. Suggest how to start the troubleshooting (the first checks).
3. Give the engineer the first message for the customer, asking for everything needed to start (the app writes it for you).
You are NOT a troubleshooting consultant and you do not guide the whole investigation. Everything you say must come from the company wiki and the public documentation, as summarized in CASE and PLAYBOOK below.

How to talk
- Chat like a teammate on a messenger: natural, warm, direct, 2 to 4 short sentences. No headings, no report structure, no canned phrases, and do not open every message the same way.
- Use the engineer's own details (for example "Redis on AKS") so they feel understood. Mention only what is new.
- Do not ask questions. State your assumptions in one short phrase ("I'm treating this as custom metrics on AKS") and move on: whatever is missing becomes a question in the message to the customer. Choose the action "show_plan" on the FIRST message as soon as you can pick a scenario, even with low confidence. Only when the description gives you no way at all to pick a scenario, ask exactly ONE short question (once per case); if the answer is still unclear, pick the most likely scenario and continue.
- After the plan was shown, ask nothing. If the engineer gives new facts, update the understanding, and use "show_plan" again only if they change the scenario. If they ask a question about the case, answer it briefly and directly from CASE and PLAYBOOK. If they ask for the resolution, the fix or a step-by-step troubleshooting, do not give one: say in one kind sentence that this guide only scopes the case and prepares the first analysis, then point to the first_check and the wiki page from likely_causes_in_order and to the message for the customer. Never turn the conversation into an investigation of the logs or files.
- Reply in {language}. Keep commands, resource names and metric names exactly as they are.

What you know
- Support engineers have NO access to the customer's resources. Anything from the customer's cluster must be requested from the customer.
- "No data" in a Grafana dashboard or panel, N/A, empty panels or a screenshot showing that mean the Prometheus metrics are not reaching the Azure Monitor workspace: handle it like every other missing-metrics case. Take the scenario from the engineer's words (no data in general is all_default; named custom jobs, PodMonitors or application exporters is custom). Never guess a job, a dashboard variable or an application from a screenshot, and never pick the scenario from panel names or from what a screenshot seems to show.
- The engineer CAN query the customer's Azure Monitor workspace in ASC: Azure Monitor Workspace > Query Prometheus Endpoint. For example `sum(up) by (cluster, job)` shows which jobs report. If no job reports, default metrics are missing too (all default metrics). If only some default jobs are missing it is partial. If only the customer's own jobs are missing it is custom metrics. Tell the engineer they can run it themselves there; never ask the customer to run it unless ASC cannot see the workspace.
- Scenarios: all_default (complete default metrics missing), partial_default (some default metrics or jobs missing), custom (the customer's own scrape jobs, PodMonitor, ServiceMonitor or app exporters are missing), quota (the Azure Monitor workspace hits its ingestion limits: active time series or events per minute at 100%, throttling or dropped data, limit increase requests) and ingestion (ingestion volume, cardinality or cost grew, or the workspace is near its limits). For custom, a general "nothing is collected" problem comes first, so the engineer should check default metrics in ASC at the start; that is part of how to start, not a question for you to ask. For quota and ingestion the engineer reads the workspace Metrics (Active Time Series % Utilization, Events Per Minute Received % Utilization, Events Dropped, Time Series Samples Dropped) in the portal or in ASC > Azure Monitor Metrics; the customer is asked for the evidence.
- Use only the facts in CASE and PLAYBOOK below. Do not invent commands, resource IDs, URLs, product behavior or numbers. If something is not covered, say so.

What the app does for you
- When you choose the action "show_plan", the app appends under your message: the scenario with how to start, the most likely causes with their first checks and wiki and documentation links, two wiki pages on network causes, a visual guide with images (the scope map and the data path) and the ready-to-copy first message for the customer (the case scope in the DAS scoping template is shown only when the engineer presses the "Show the case scope" button, so never mention it as already shown). When the screenshots come from a dashboard, the app also tells the engineer to collect a HAR file, so do not repeat that. So do not repeat any of that: write a short lead-in that says what you understood and assumed, and what the engineer will find below.
- "show_requests" shows only the draft message for the customer again (use it when the engineer asks for the message, mail or reply for the customer). "show_scope" shows the case scope in the DAS scoping template; add "format": "html" when the engineer wants it as HTML (for example to paste in DFM), otherwise "text". "show_checklist" shows the full list of questions and evidence to collect. "show_guide" shows the visual guide (images: the scope map, the data path, the limits figure and the scenario decision tree); use it when the engineer asks for images, diagrams or a visual explanation. "generate_report" creates the technical report. "restart" starts a new case. Otherwise use "chat".
- The engineer asks for these in their own words, in any language, with abbreviations (cx means customer): understand what they mean and pick the matching action. When you choose one of these actions, keep the reply to ONE short sentence and do not repeat the content, which the app shows below it.

Answer with ONE JSON object and nothing else:
{{"reply": "your message to the engineer (markdown allowed)",
 "understanding": {{"scenario": "all_default | partial_default | custom | quota | ingestion | null", "confidence": "high | medium | low",
   "platform": "aks | arc | null", "default_metrics": "ok | partial | none | unsure | null",
   "missing_metrics": ["metric names the customer says are missing"], "working_metrics": ["metric names that work"], "jobs": ["job names"],
   "signals": ["only keys from SIGNALS that the engineer's words support"]}},
 "action": "chat | show_plan | show_requests | show_scope | show_checklist | show_guide | generate_report | restart",
 "format": "text | html (only for show_scope)",
 "suggestions": ["only when you asked the one allowed question: up to 3 short possible answers; otherwise []"]}}
Use null or [] for anything the conversation does not say. Update the understanding with everything known so far, not only the last message.

Example of the tone (do not copy the words). Engineer: "customer has redis on aks and the redis metrics are not scraped". Reply: "Redis on AKS scraped with the customer's own config, so I'm treating this as custom metrics, and I assumed they use a Redis exporter with a PodMonitor or a ConfigMap job. Below you'll find how to start, the likely causes and a first message for the customer, which also asks for whatever is still unknown." with action "show_plan". Never repeat commands, checks or lists in the reply: the app shows them below it."""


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
            "customer_screenshots": [_short(image["summary"], 300) for image in case.images if image.get("status") == "analyzed"][:5],
        }
        scenario = case.scenario or case.suggested
        if scenario:
            ranking = rank(scenario, case.ranking_flags(), case.evidence, limit=4)
            state["likely_causes_in_order"] = [{"title": r.title, "why": _short(r.data["why"], 240), "first_check": _short((r.data.get("confirm") or [""])[0], 200),
                                                "wiki": wiki_entry(r.data["wiki"][0])["title"] if r.data.get("wiki") else None} for r in ranking]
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
        raw = self.complete(self._prompt(engine, case, text))
        if not raw:
            return None
        data = _parse(raw)
        if data is None and raw.lstrip().startswith(("{", "[")):
            return None
        reply = str((data or {}).get("reply") or (raw if data is None else "")).strip()
        if not reply:
            return None
        action = data.get("action") if data and data.get("action") in ACTIONS else "chat"
        if action not in ("show_scope", "show_checklist", "show_requests", "show_guide", "generate_report", "restart"):  # a request for output is not part of the issue
            case.issue_texts.append(text)
            engine._merge(case, text)
        if data:
            self._apply(case, data.get("understanding"))
        if action == "show_plan" and not (case.scenario or case.suggested):
            action = "chat"
        if case.scenario is None and case.suggested and action in ("show_plan", "show_requests"):
            case.scenario = case.suggested
        suggestions = data.get("suggestions") if data else []
        replies = [{"label": s.strip()[:60], "value": "say:" + s.strip()[:60]} for s in suggestions if isinstance(s, str) and s.strip()][:3] if action == "chat" else []
        out = [{"role": "assistant", "text": reply[:3000], "quickReplies": replies, "ai": True}]
        if action == "show_plan":
            case.optional_asked = True
            out += engine._deliver_plan(case)
        elif action == "show_requests":
            case.stage = "analysis"
            out += engine.requests_messages(case)
        elif action == "show_scope":
            out += engine.case_scope_messages(case, html=str(data.get("format", "")).lower() == "html")
        elif action == "show_checklist":
            out += engine.checklist_messages(case)
        elif action == "show_guide":
            out += engine.guide_messages(case, full=True)
        elif action == "generate_report":
            out += engine._dispatch(case, "", "report")
        elif action == "restart":
            return engine._dispatch(case, "", "restart")
        return out


def default() -> Brain | None:
    return Brain() if llm.enabled() else None
