"""What the engineer asks the customer to send: identifiers, screenshots, cluster and Azure configuration, custom scrape evidence."""
from __future__ import annotations

import re
from pathlib import PurePosixPath

from . import evidence
from .i18n import N_, _
from .knowledge import playbook, public_doc
from .reasoning import rank

CUSTOM_FLAGS = {"custom_cfg", "podmonitor", "servicemonitor"}
WORKSPACE_SCENARIOS = ("quota", "ingestion")  # answered on the Azure Monitor workspace (limits, series), not on the cluster
WORKSPACE_CAUSES = {"throttling", "limit_request", "cardinality", "volume_growth", "shared_quota"}
DASHBOARD = re.compile(r"grafana|dashboard|workbook|\bpanels?\b", re.I)


def dashboard_case(case) -> bool:
    """True when the screenshots come from a dashboard (read from the screenshots, or from the engineer's words when a screenshot could not be read)."""
    images = case.images
    if any(DASHBOARD.search(f"{image.get('summary', '')} {image.get('text', '')}") for image in images if image.get("status") == "analyzed"):
        return True
    return bool(images) and bool(DASHBOARD.search(case.all_text()))


def har_request() -> str:
    return _("A HAR file recorded in the browser while the dashboard loads with the empty panels (DevTools > Network, reproduce the problem, then Save all as HAR), with the full query of one empty panel and the time range.")
REGION = re.compile(r"locations/([a-z0-9]+)/|https://(?!global\b)([a-z0-9]+)\.handler\.control\.monitor|customRegion=([a-z0-9]+)", re.I)


def _wants_custom(case) -> bool:
    return case.scenario == "custom" or bool(CUSTOM_FLAGS & case.flags)


def public_hint(data: dict, default_doc: str | None = None) -> str:
    """One line with the guidance taken from the public documentation, with a link to the page."""
    text = data.get("public")
    if not text:
        return ""
    docs = data.get("docs") or ([default_doc] if default_doc else [])
    link = f" ([↗]({public_doc(docs[0])['url']}))" if docs else ""
    return f"{_('Public docs:')} {text}{link}"


def first_sentence(text: str, limit: int = 220) -> str:
    """First sentence of the text, cut at a word boundary when longer than the limit."""
    sentence = re.split(r"(?<=[.!?。؟])\s", text.strip().replace("\n", " "), maxsplit=1)[0]
    if len(sentence) <= limit:
        return sentence
    return sentence[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "..."


def _ranked(case, limit: int | None = None):
    return rank(case.scenario or "all_default", case.ranking_flags(), case.evidence, limit=limit)


def _region(case) -> str:
    """The Azure region seen in the evidence (for example in the configuration endpoint URL), or a placeholder."""
    for finding in case.findings:
        for line in finding.get("evidence", []):
            found = REGION.search(line)
            if found:
                return next(group for group in found.groups() if group).lower()
    return "<region>"


def _identifier_lines(case, platform: str | None) -> list[str]:
    """Requests for the resource IDs that the evidence did not already contain."""
    known = case.facts
    lines = []
    for item in next(group for group in playbook()["customer_requests"] if group["id"] == "identifiers")["items"]:
        text = item.get("msg")
        platforms = item.get("platforms")
        if not text or (platforms and platform and platform not in platforms):
            continue
        if platforms and (known.get("aks_id") or known.get("arc_id")):
            continue
        if not platforms and known.get("amw_id"):
            continue
        lines.append(text)
    return lines


def _sample(finding: dict) -> tuple[str, str]:
    """File and complete log message of the first sample kept for a finding."""
    for item in finding.get("evidence", []):
        if not item.startswith("+"):
            path, _sep, line = item.partition(": ")
            return PurePosixPath(path).name, line
    return "", ""


def _finding_paragraph(number: int, finding: dict) -> str:
    lines = [f"{number}. {finding['title']}"]
    if finding.get("meaning"):
        lines.append(_("What it means: {meaning}", meaning=finding["meaning"]))
    if finding.get("count"):
        seen = _("Seen {count} time(s) in {files} file(s).", count=finding["count"], files=len(finding.get("files", [])) or 1)
        if finding.get("first_seen"):
            seen += " " + _("First seen {first}, last seen {last} (as logged).", first=finding["first_seen"], last=finding["last_seen"])
        lines.append(seen)
    name, message = _sample(finding)
    if message:
        lines.append(_("Log message from {file}:", file=name))
        lines.append(message)
    return "\n".join(lines)


def config_unreachable(case) -> bool:
    """True when mdsd itself cannot reach Azure Monitor: the 'no configuration' messages are then a consequence, not a DCR problem."""
    return any(f.get("hypothesis") == "network" and f["severity"] in ("CRITICAL", "WARNING") and any(evidence.classify(path)[0] == "mdsd" for path in f.get("files", []))
               for f in case.findings)


def _evidence_focus(case) -> tuple[list, list[dict]]:
    """The likely causes the evidence supports and the findings that show them."""
    explained = config_unreachable(case)
    focus = [item for item in _ranked(case) if item.id in case.evidence and not (explained and item.id == "dcr")][:3] or _ranked(case, 2)
    problems = [f for f in case.findings if f["severity"] in ("CRITICAL", "WARNING")]
    shown: list[dict] = []
    for item in focus:
        shown += [f for f in problems if f.get("hypothesis") == item.id][:2]
    return focus, shown


def request_plan(case) -> list[tuple[str, list[str]]]:
    """What to ask the customer for this case, as (heading, requests) groups: the essentials first (no heading), then one group per likely cause.

    It follows the scenario, the platform, what the engineer already gave (resource IDs, screenshots, metric names), the evidence and the
    likely causes shown to the engineer, so the message to the customer, the checklist and the case scope are never the same for different cases.
    """
    book = playbook()
    platform = case.facts.get("platform")
    questions = {q["id"]: q["q"] for q in book["customer_questions"]}
    scenario = case.scenario or "all_default"
    if case.findings:
        focus, shown = _evidence_focus(case)
        essentials = [questions["onset"]] + _identifier_lines(case, platform)
        region = _region(case)
    else:
        focus, shown, region = _ranked(case, 3), [], "<region>"
        essentials = []
        if scenario not in WORKSPACE_SCENARIOS and scenario != "all_default" and not (case.facts["metrics"] or case.facts["jobs"] or case.images):
            essentials.append(questions["which_metrics"])
        if scenario in WORKSPACE_SCENARIOS:
            essentials.append(questions["quota_symptom" if scenario == "quota" else "quota_growth"])
        if scenario != "ingestion":  # the growth question already asks when it started and what changed
            essentials.append(questions["onset"])
        if scenario not in ("custom",) + WORKSPACE_SCENARIOS and not ({"private_network", "ampls", "firewall_proxy"} & case.flags):
            essentials.append(questions["network"])
    if dashboard_case(case):
        essentials.append(har_request())
    if not case.findings:
        for group in book["customer_requests"]:
            if group.get("scope") == "custom" and not _wants_custom(case):
                continue
            if group.get("scenarios") and scenario not in group["scenarios"]:
                continue
            if group["id"] in ("script", "cluster_config") and scenario in ("custom",) + WORKSPACE_SCENARIOS:
                continue  # for custom metrics the pipeline is checked by the engineer first (default metrics in ASC); quota cases are read on the workspace
            if group["id"] in ("azure_config", "screenshots") and scenario in WORKSPACE_SCENARIOS:
                continue
            for item in group["items"]:
                text = item.get("msg")
                platforms = item.get("msg_platforms") or item.get("platforms")
                if not text or (item.get("scope") == "custom" and not _wants_custom(case)) or (platforms and platform and platform not in platforms):
                    continue
                if item.get("scenarios") and scenario not in item["scenarios"]:
                    continue
                if not _already_known(group["id"], item, case):
                    essentials.append(text)
    groups = [("", essentials)]
    seen = set(essentials)
    for item in focus:
        if scenario in WORKSPACE_SCENARIOS and not case.findings and item.id in WORKSPACE_CAUSES:
            continue  # the workspace evidence above already asks for what these causes need
        specific = [ask for finding in shown if finding.get("hypothesis") == item.id for ask in finding.get("ask", [])]
        asks = [ask for ask in dict.fromkeys(specific + item.data.get("ask", [])[: 2 if case.findings else 3]) if ask not in seen][:3]
        seen.update(asks)
        if asks:
            groups.append((item.title, [ask.replace("{region}", region) for ask in asks]))
    return groups


def _evidence_message(case, platform: str | None, questions: dict) -> str:
    """The follow-up message once the evidence was analyzed: what the logs show, verbatim, and what to send for each likely cause."""
    explained = config_unreachable(case)
    _focus, shown = _evidence_focus(case)
    parts = [_("Hello, thank you for the logs and files you sent. We reviewed them and found the following:")]
    parts += [_finding_paragraph(number, finding) for number, finding in enumerate(shown[:5], 1)]
    if explained and "dcr" in case.evidence:
        parts.append(_("The messages about a missing configuration are expected while the agent cannot download it, so we are checking the network path first."))
    asks = [ask for _heading, group in request_plan(case) for ask in group]
    numbered = "\n".join(f"{number}. {ask}" for number, ask in enumerate(asks, 1))
    parts += [_("To continue the investigation, could you please answer and send us:") + "\n" + numbered,
              _("Please review the files for sensitive names or credentials before sending them. Thank you!")]
    return "\n\n".join(parts)


INTROS = {
    "all_default": N_("Hello, thank you for the details. To start investigating why no Prometheus metrics arrive in the Azure Monitor workspace, could you please answer and send us:"),
    "partial_default": N_("Hello, thank you for the details. To start investigating why some of the default Prometheus metrics are missing, could you please answer and send us:"),
    "custom": N_("Hello, thank you for the details. To start investigating why the custom Prometheus metrics are missing, could you please answer and send us:"),
    "quota": N_("Hello, thank you for the details. To start investigating the ingestion limits (quota) of the Azure Monitor workspace and why data may be dropped, could you please answer and send us:"),
    "ingestion": N_("Hello, thank you for the details. To start investigating the growth in Prometheus ingestion (time series, events per minute or cost) on the Azure Monitor workspace, could you please answer and send us:"),
}


def _already_known(group_id: str, item: dict, case) -> bool:
    """Requests for what the engineer already gave (a resource ID, a screenshot) are left out of the message."""
    known = case.facts
    if group_id == "identifiers" and "resource ID" in item.get("msg", ""):
        return bool(known.get("aks_id") or known.get("arc_id")) if item.get("platforms") else bool(known.get("amw_id"))
    return bool(item.get("skip_with_screenshot") and case.images)


def first_message(case) -> str:
    """The message for the customer, built from the request plan: with evidence it quotes the log messages, otherwise it opens for the scenario."""
    questions = {q["id"]: q["q"] for q in playbook()["customer_questions"]}
    if case.findings:
        return _evidence_message(case, case.facts.get("platform"), questions)
    groups = request_plan(case)
    parts = [_(INTROS[case.scenario or "all_default"]), "\n".join(f"{number}. {line}" for number, line in enumerate(groups[0][1], 1))]
    for heading, asks in groups[1:]:
        parts.append(_("Because we are first checking \"{cause}\", please also send:", cause=heading) + "\n" + "\n".join(f"- {ask}" for ask in asks))
    parts.append(_("Please review the files for sensitive names or credentials before sending them. Thank you!"))
    return "\n\n".join(parts)


def checklist(case) -> str:
    """The evidence checklist for this case: the essentials, then what each likely cause needs and why (not the generic list of everything)."""
    groups = request_plan(case)
    lines = ["**" + _("Evidence checklist for this case") + "**", "", "**" + _("Essentials") + "**"]
    lines += [f"- [ ] {ask}" for ask in groups[0][1]]
    causes = {item.title: item for item in _ranked(case)}
    for number, (heading, asks) in enumerate(groups[1:], 1):
        lines += ["", f"**{number}. {heading}**"]
        item = causes.get(heading)
        if item:
            lines.append(first_sentence(item.data["why"], 220))
        lines += [f"- [ ] {ask}" for ask in asks]
    lines += ["", _("Ask only what each cause needs: the draft message to the customer uses the same list.")]
    return "\n".join(lines)
