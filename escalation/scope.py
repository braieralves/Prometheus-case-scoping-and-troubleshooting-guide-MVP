"""The case scope in the DAS scoping template: problem statement, support boundaries and success criteria, business impact and troubleshooting data.

It is a draft built from what the engineer and the customer's files have told the guide so far; whatever is unknown is marked
"To confirm with the customer" so the engineer knows what to ask.
"""
from __future__ import annotations

import re

from . import customer_requests
from .extract import AKS_ID, AMW_ID, ARC_ID, DCR_ID
from .i18n import _
from .knowledge import playbook

BEGIN = "#[BEGIN DASScopingTemplate]"
END = "#[END DASScopingTemplate]"
MAX_ISSUE = 400
MAX_REQUESTS = 8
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
    names = ", ".join(case.facts["metrics"] + case.facts["jobs"]) or _("the missing metrics")
    return [_h("2. Support Boundaries & Success Criteria"),
            _("In scope: first analysis of the missing Prometheus metrics (scenario, likely causes and the data to collect) and guidance to the wiki and the public documentation."),
            _("Out of scope: changes to the customer's application, exporters, firewall or proxy, which the customer owns; we guide them with the documentation."),
            _("Success criteria: {names} are queryable in the Azure Monitor workspace (for example, sum(up) by (cluster, job) returns the jobs with up = 1).", names=names)]


def _impact() -> list[str]:
    return [_h("3. Business Impact"),
            _confirm(_("which dashboards, alerts or SLOs depend on these metrics, which environments are affected (production or not), and how urgent it is."))]


def _pending(case) -> list[str]:
    known = case.facts
    items = []
    if customer_requests.dashboard_case(case):
        items.append(_("A HAR file recorded while the dashboard loads"))
    for group in customer_requests.groups_for(case):
        for item in group["items"]:
            label = item["what"]
            if "resource ID" in label and (known.get("aks_id") or known.get("arc_id") or known.get("amw_id")):
                continue
            if "sum(up)" in label:  # the engineer runs this one in ASC
                continue
            items.append(label.replace("**", "").replace("`", ""))
    return items[:MAX_REQUESTS]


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
        lines += [f"- {item}" for item in pending]
    return lines


def build(case) -> str:
    blocks = [[BEGIN], _problem(case), _boundaries(case), _impact(), _data(case), [END]]
    return "\n\n".join("\n".join(block) for block in blocks)
