"""The case scope in the DAS scoping template: problem statement, support boundaries and success criteria, business impact and troubleshooting data.

It is a draft built from what the engineer and the customer's files have told the guide so far; whatever is unknown is marked
"To confirm with the customer" so the engineer knows what to ask.
"""
from __future__ import annotations

import html
import re
from . import customer_requests
from .extract import AKS_ID, AMW_ID, ARC_ID, DCR_ID
from .i18n import _
from .knowledge import playbook

BEGIN = "#[BEGIN DASScopingTemplate]"
END = "#[END DASScopingTemplate]"
MAX_ISSUE = 400
MAX_FINDINGS = 6


def _issue(case) -> str:
    text = " ".join(case.issue_texts)
    text = DCR_ID.sub("[DCR ID]", AMW_ID.sub("[workspace ID]", ARC_ID.sub("[Arc ID]", AKS_ID.sub("[AKS ID]", text))))
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= MAX_ISSUE else text[:MAX_ISSUE].rsplit(" ", 1)[0] + "..."


def _question(question_id: str) -> str:
    return next((q["q"] for q in playbook()["customer_questions"] if q["id"] == question_id), "")


def _confirm(text: str) -> str:
    return f"{_('To confirm with the customer')}: {text}"


def _h(text: str) -> str:
    return f"**{text}**"


def _problem(case) -> list[str]:
    facts = case.facts
    scenario = playbook()["scenarios"].get(case.scenario or "")
    named = ", ".join(facts["metrics"] + facts["jobs"])
    issue = _issue(case)
    lines = [_h("1. Problem Statement"), _h("What is the issue")]
    lines.append(f"{scenario['label']}. {issue}".strip() if scenario else (issue or _confirm(_question("which_metrics"))))
    if named:
        lines.append(f"{_('Metrics / jobs named')}: {named}")
    lines += ["", _h("Where (resources)")]
    platform = {"aks": _("AKS cluster"), "arc": _("Azure Arc-enabled Kubernetes cluster")}.get(facts.get("platform") or "")
    cluster = facts.get("aks_id") or facts.get("arc_id")
    lines.append(f"{platform or _('Cluster')}: {cluster}" if cluster else f"{platform or _('Cluster')}: {_confirm(_('the cluster resource ID'))}")
    lines.append(f"{_('Azure Monitor workspace')}: {facts['amw_id']}" if facts.get("amw_id") else f"{_('Azure Monitor workspace')}: {_confirm(_('the workspace resource ID'))}")
    if facts.get("dcr_id"):
        lines.append(f"DCR: {facts['dcr_id']}")
    lines += ["", _h("When the issue start")]
    stamps = [f for f in case.findings if f["severity"] in ("CRITICAL", "WARNING")]
    first = min((f["first_seen"] for f in stamps if f.get("first_seen")), default="")
    last = max((f["last_seen"] for f in stamps if f.get("last_seen")), default="")
    lines.append("Start: " + _confirm(_question("onset")))
    if first:
        lines.append(_("Problems logged between {first} and {last} (as logged).", first=first, last=last))
    lines += ["", _h("Who is requesting support"), "Customer"]
    return lines


def _boundaries(case) -> list[str]:
    facts = case.facts
    scenario = case.scenario or "all_default"
    label = playbook()["scenarios"][scenario]["label"]
    platform = {"aks": _("AKS cluster"), "arc": _("Azure Arc-enabled Kubernetes cluster")}.get(facts.get("platform") or "", "AKS / Arc-enabled Kubernetes")
    names = ", ".join(facts["metrics"] + facts["jobs"]) or _("the missing metrics")
    causes = {item.id for item in customer_requests._ranked(case, 3)}
    owned = [_("the customer's application and exporters")] if scenario == "custom" else []
    if scenario == "ingestion":
        owned.append(_("the labels and metrics the customer's applications expose"))
    if causes & {"network", "ampls"}:
        owned.append(_("the firewall, proxy or private link configuration"))
    if customer_requests.dashboard_case(case):
        owned.append(_("the dashboards and the Grafana configuration"))
    criteria = {
        "all_default": _("the default jobs (kubelet, cadvisor, node, kube-state-metrics) report up = 1 and the default metrics are queryable in the Azure Monitor workspace"),
        "partial_default": _("{names} report up = 1 and are queryable in the Azure Monitor workspace", names=names),
        "custom": _("{names} are queryable in the Azure Monitor workspace and the custom job reports up = 1", names=names),
        "quota": _("Active Time Series and Events Per Minute utilization stay below 100% (the recommended alerts fire at 75% and 95%), no events or samples are dropped, and the expected metrics are queryable without gaps"),
        "ingestion": _("the growth in active time series and events per minute is explained by a known change, the biggest contributors (metrics and labels) are identified, and the workspace stays within its limits"),
    }[scenario]
    if customer_requests.dashboard_case(case):
        criteria += "; " + _("the dashboard panels show data for the same time range")
    return [_h("2. Support Boundaries & Success Criteria"),
            _("In scope: first analysis of \"{scenario}\" on {platform} (likely causes and the data to collect) and guidance to the wiki and the public documentation.", scenario=label, platform=platform),
            _("Out of scope: changes to {items}, which the customer owns; we guide them with the documentation.", items=", ".join(owned) or _("the customer's environment")),
            _("Success criteria: {criteria}.", criteria=criteria)]


def _impact(case) -> list[str]:
    lines = [_h("3. Business Impact"),
             _confirm(_("which dashboards, alerts or SLOs depend on these metrics, which environments are affected (production or not), and how urgent it is."))]
    if customer_requests.dashboard_case(case):
        lines.append(_("The problem is seen in a dashboard: confirm which dashboard, who uses it and whether alerts depend on the same metrics."))
    return lines


def _pending(case) -> list[str]:
    """Short lines of what is still needed from the customer, from the request plan of this case (the essentials, then what each likely cause needs)."""
    lines: list[str] = []
    for heading, asks in customer_requests.request_plan(case):
        if heading:
            lines.append(_("Because we are first checking \"{cause}\", please also send:", cause=heading))
        lines += [f"- {_short_request(ask)}" for ask in asks]
    return lines


def _short_request(text: str) -> str:
    """A request as one short line for the scope: the commands, portal paths and details stay in the message and the checklist."""
    text = re.sub(r"\s*\([^)]*\)", "", text.replace("`", "").replace("**", ""))
    cuts = [match.start() for match in re.finditer(r"[:;]\s", text) if match.start() >= 25] + [match.start() for match in re.finditer(r",\s", text) if match.start() >= 45]
    if cuts:
        text = text[:min(cuts)]
    text = customer_requests.first_sentence(text, 140).rstrip(".:,;")
    if len(text) > 50:
        text = re.sub(r"\s+(with|and|plus|using)\b[^,:]*$", "", text)
    return text.rstrip(".:,;")


def _data(case) -> list[str]:
    lines = [_h("4. Troubleshooting Data")]
    scope = case.scope or {}
    if case.findings:
        files = scope.get("files")
        lines.append(_("Received: {items}.", items=(_("{count} file(s) from the customer", count=files) if files else _("the customer's diagnostic report"))))
        lines.append(_("Findings so far:"))
        ordered = sorted(case.findings, key=lambda f: {"CRITICAL": 0, "WARNING": 1}.get(f["severity"], 2))
        lines += [f"- [{f['severity']}] {f['title']}" for f in ordered[:MAX_FINDINGS]]
    else:
        lines.append(_("Nothing received yet."))
    pending = _pending(case)
    if pending:
        lines.append(_("Still needed from the customer:"))
        lines += pending
    return lines


def build(case) -> str:
    blocks = [[BEGIN], _problem(case), _boundaries(case), _impact(case), _data(case), [END]]
    return "\n\n".join("\n".join(block) for block in blocks)


def build_html(case) -> str:
    """The same scope as HTML (headings highlighted in yellow, sub-headings bold and underlined, like the template), to paste into rich-text case notes."""
    style = 'style="margin: 0in;"'
    out: list[str] = []
    for line in build(case).split("\n"):
        heading = re.fullmatch(r"\*\*(.+)\*\*", line)
        if not line.strip():
            out.append(f"<p {style}>&nbsp;</p>")
        elif line in (BEGIN, END):
            out.append(f"<p {style}><i><b>{html.escape(line)}</b></i></p>")
        elif heading and re.match(r"\d\. ", heading.group(1)):
            out.append(f'<p {style}><span style="background-color:yellow;font-weight:bold;">{html.escape(heading.group(1))}</span></p>')
        elif heading:
            out.append(f"<p {style}><b><u>{html.escape(heading.group(1))}</u></b></p>")
        else:
            out.append(f"<p {style}>{html.escape(line)}</p>")
    return '<div style="font-family:Segoe UI;font-size:11pt;">\n' + "\n".join(out) + "\n</div>"
