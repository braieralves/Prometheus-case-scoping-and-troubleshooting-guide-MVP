"""Builds the technical report for the support engineer (Markdown + HTML) from the case state: short and simple on purpose."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from . import customer_requests, i18n, mdhtml
from .conversation import Case, Engine
from .extract import AKS_ID, AMW_ID, ARC_ID, DCR_ID
from .i18n import _
from .knowledge import known_issue, playbook, public_doc, wiki_entry
from .reasoning import FLAG_LABELS, flag_label, rank

CASES_DIR = Path(__file__).resolve().parent.parent / "cases"
PRE_CHECK_WIKI = ("htPodStatus", "htQueryAmw")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def build_markdown(case: Case) -> str:
    i18n.set_language(case.language)
    book = playbook()
    engine = Engine()
    scenario = book["scenarios"].get(case.scenario or "", {"label": _("Not classified yet"), "summary": "", "decision_hint": ""})
    ranking = rank(case.scenario or "all_default", case.ranking_flags(), case.evidence)
    top = ranking[:3]
    lines: list[str] = []
    add = lines.append

    add("# " + _("Technical report: missing Prometheus metrics from AKS or Arc-enabled Kubernetes"))
    add("_" + _("Prepared for the support engineer by the Prometheus Case Scoping and Troubleshooting Guide. Case {case}, {time}.", case=case.id, time=_now()) + "_")
    add("")

    add("## " + _("Case summary"))
    add("| " + _("Item") + " | " + _("Detail") + " |")
    add("|---|---|")
    add("| " + _("Scenario") + f" | **{scenario['label']}** |")
    platform = {"aks": "AKS", "arc": "Azure Arc-enabled Kubernetes"}.get(case.facts.get("platform") or "", _("Not confirmed (AKS or Arc-enabled Kubernetes)"))
    add("| " + _("Platform") + f" | {platform} |")
    default_status = {"ok": _("Default metrics are being collected"), "none": _("No metrics are being collected at all (treated as a complete missing-metrics case)"),
                      "partial": _("Only some metrics are being collected"), "unsure": _("Not known yet: run `sum(up) by (cluster, job)` in ASC (Azure Monitor Workspace > Query Prometheus Endpoint)")}.get(case.facts.get("default_status") or "")
    if default_status:
        add("| " + _("Default and other metrics") + f" | {default_status} |")
    issue = DCR_ID.sub("[DCR ID]", AMW_ID.sub("[workspace ID]", ARC_ID.sub("[Arc ID]", AKS_ID.sub("[AKS ID]", " ".join(case.issue_texts)))))
    understood = issue[:400].replace("|", "/").replace("\n", " ") or _("Not provided")
    add("| " + _("Issue as understood") + f" | {understood} |")
    named = ", ".join(f"`{m}`" for m in case.facts["metrics"] + case.facts["jobs"])
    if named:
        add("| " + _("Metrics / jobs named") + f" | {named} |")
    signals = ", ".join([flag_label(f) for f in sorted(case.flags) if f in FLAG_LABELS][:6])
    if signals:
        add("| " + _("Signals mentioned") + f" | {signals} |")
    add("")

    resource_ids = dict.fromkeys(case.facts.get("resource_ids", []) + [
        case.facts[key] for key in ("aks_id", "arc_id", "amw_id", "dcr_id") if case.facts.get(key)
    ])
    if resource_ids:
        add("## " + _("Resource IDs"))
        for resource_id in resource_ids:
            label = "AKS" if AKS_ID.match(resource_id) else "Azure Arc-enabled Kubernetes" if ARC_ID.match(resource_id) else ""
            add(f"- **{label}**: `{resource_id}`" if label else f"- `{resource_id}`")
        add("")

    add("## " + _("Scope"))
    add(f"{scenario['summary']} {scenario['decision_hint']}")
    scenario_hint = customer_requests.public_hint(scenario, "troubleshoot")
    if scenario_hint:
        add("")
        add(scenario_hint)
    add("")

    add("## " + _("Most likely causes"))
    for index, item in enumerate(top, 1):
        add(f"### {index}. {item.title}")
        add(engine._first_sentence(item.data["why"], 220))
        for note in dict.fromkeys(item.evidence):
            add("- **" + _("Evidence from the diagnostic report:") + f"** {note}")
        for step in item.data.get("confirm", [])[:1]:
            add("- " + _("Check:") + f" {step}")
        hint = customer_requests.public_hint(item.data)
        if hint:
            add(f"- {hint}")
        if item.data.get("wiki"):
            entry = wiki_entry(item.data["wiki"][0])
            add("- " + _("Internal wiki:") + f" [{entry['title']}]({entry['url']})")
        add("")
    add("> " + _("Escalate with an ICM only when the wiki criteria are met, for example utilization above 100% (limits TSG) or a confirmed platform issue."))
    add("")

    findings = [f for f in case.findings if f["severity"] in ("CRITICAL", "WARNING")]
    if findings:
        add("## " + _("Evidence reviewed"))
        add(_("Collection status: **{status}**. Unknown is not healthy.", status=case.report_status or _("unknown")))
        for f in findings[:6]:
            line = f"- **[{f['severity']}] {f['title']}**"
            if f.get("next_steps"):
                line += f": {f['next_steps'][0]}"
            add(line)
        add("")

    add("## " + _("Ask the customer"))
    for item in engine.questions_for(case):
        add(f"- {item['q']}")
    add("")
    add(customer_requests.render(case))
    add("")

    ids: list[str] = []
    for item in ranking[:4]:
        ids.extend(item.data.get("known_issues", []))
    if ids:
        add("## " + _("Known issues to rule out"))
        for issue_id in list(dict.fromkeys(ids))[:3]:
            known = known_issue(issue_id)
            add(f"- [{known['title']}]({known['url']})")
        add("")

    add("## " + _("References"))
    wiki_keys: list[str] = list(PRE_CHECK_WIKI)
    doc_keys: list[str] = ["troubleshoot", "enableArc" if case.facts.get("platform") == "arc" else "enable"]
    if case.facts.get("platform") != "arc":
        doc_keys.insert(1, "troubleshootScript")
    for item in top:
        wiki_keys.extend(item.data.get("wiki", [])[:1])
        doc_keys.extend(item.data.get("docs", [])[:1])
    add("**" + _("Internal wiki:") + "** " + "; ".join(f"[{wiki_entry(k)['title']}]({wiki_entry(k)['url']})" for k in list(dict.fromkeys(wiki_keys))[:4]))
    add("")
    add("**" + _("Public docs:") + "** " + "; ".join(f"[{public_doc(k)['title']}]({public_doc(k)['url']})" for k in list(dict.fromkeys(doc_keys))[:4]))
    add("")

    add("## " + _("Draft message to the customer"))
    message = _("Hello, thank you for the details. To find why the Prometheus metrics are missing, we are checking the collection pipeline from the cluster to the Azure Monitor workspace. "
                "Could you confirm the exact metric or job names that are missing, when it started and what changed before it")
    if case.scenario == "custom":
        message += _(", and whether the default metrics (for example `up`, `node_*`, `kube_*`) from this cluster are being collected")
    message += _(", and whether the cluster uses a private network, firewall, proxy or Private Link? "
                 "Please also send the cluster and Azure Monitor workspace resource IDs, the DCR and DCE configuration, screenshots of the missing metric and of the workspace utilization metrics, "
                 "the ama-metrics pod status and logs, the ama-metrics ConfigMaps")
    if customer_requests._wants_custom(case):
        message += _(", and the custom scrape configuration (ConfigMap, PodMonitor or ServiceMonitor) with the target's `/metrics` output")
    if case.facts.get("platform") != "arc":
        message += _(". If possible, please run the public troubleshooting script and send `TroubleshootDump.txt` and `debugLogs.zip`")
    message += _(". Please review the files for sensitive names or credentials before sending them.")
    add("> " + message)
    return "\n".join(lines)


def build(case: Case) -> dict:
    i18n.set_language(case.language)
    CASES_DIR.mkdir(parents=True, exist_ok=True)
    folder = CASES_DIR / case.id
    folder.mkdir(parents=True, exist_ok=True)
    markdown = build_markdown(case)
    (folder / "technical-report.md").write_text(markdown, encoding="utf-8")
    title = _("Technical report: missing Prometheus metrics (AKS / Arc-enabled Kubernetes)")
    (folder / "technical-report.html").write_text(mdhtml.convert(markdown, title, case.language), encoding="utf-8")
    return {"md": str(folder / "technical-report.md"), "html": str(folder / "technical-report.html")}
