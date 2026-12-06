"""Builds the technical report for the support engineer (Markdown + HTML) from the case state: short and simple on purpose."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from . import customer_requests, diagrams, i18n, mdhtml
from . import scope as case_scope
from .analyzer import Finding
from .conversation import Case, Engine
from .extract import AKS_ID, AMW_ID, ARC_ID, DCR_ID
from .i18n import _
from .knowledge import playbook, public_doc, wiki_entry
from .reasoning import FLAG_LABELS, flag_label, rank

CASES_DIR = Path(__file__).resolve().parent.parent / "cases"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _sources(ranking) -> list[str]:
    """The documentation behind the likely causes, by origin: Microsoft Learn, the official Prometheus documentation (prometheus.io) and the internal wiki."""
    groups: dict[str, dict[str, str]] = {"learn": {}, "prometheus": {}, "wiki": {}}
    for item in ranking:
        for key in item.data.get("docs", []):
            doc = public_doc(key)
            groups["prometheus" if key.startswith("prom") else "learn"][doc["url"]] = doc["title"].removeprefix("Prometheus docs: ")
        for key in item.data.get("wiki", []):
            entry = wiki_entry(key)
            groups["wiki"][entry["url"]] = entry["title"]
    lines: list[str] = []
    for key, heading in (("learn", _("Microsoft Learn (Azure Monitor)")), ("prometheus", _("Official Prometheus documentation (prometheus.io)")), ("wiki", _("Internal wiki"))):
        if groups[key]:
            lines.append(f"**{heading}**")
            lines.extend(f"- [{title}]({url})" for url, title in groups[key].items())
            lines.append("")
    return lines[:-1] if lines else lines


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
    understood = issue[:250].replace("|", "/").replace("\n", " ") or _("Not provided")
    add("| " + _("Issue as understood") + f" | {understood} |")
    named = ", ".join(f"`{m}`" for m in case.facts["metrics"] + case.facts["jobs"])
    if named:
        add("| " + _("Metrics / jobs named") + f" | {named} |")
    signals = ", ".join([flag_label(f) for f in sorted(case.flags) if f in FLAG_LABELS][:6])
    if signals:
        add("| " + _("Signals mentioned") + f" | {signals} |")
    add("")

    add("## " + _("Case scope (DAS scoping template)"))
    add("```text")
    add(case_scope.build(case))
    add("```")
    add("")

    add("## " + _("Visual guide"))
    for name in diagrams.figure_names(case):
        add(f"![{diagrams.alt(name)}](figures/{name}.svg)")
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

    reviewed = [image for image in case.images if image.get("status") == "analyzed"]
    if reviewed:
        add("## " + _("Screenshots reviewed"))
        for image in reviewed[:5]:
            add(f"- **{image['path']}**: {engine._first_sentence(' '.join(image['summary'].split()), 300)}")
        add("")

    if case.findings:
        add("## " + _("Troubleshooting scope (from the evidence)"))
        lines.extend(engine.evidence_scope(case, focus=False).splitlines())
        add("")

    add("## " + _("Most likely causes"))
    if scenario["decision_hint"]:
        add(scenario["decision_hint"])
        add("")
    for index, item in enumerate(top, 1):
        add(f"### {index}. {item.title}")
        for note in list(dict.fromkeys(item.evidence))[:2]:
            add("- **" + _("Evidence from the diagnostic report:") + f"** {note}")
        lines.extend(engine.cause_lines(item))
        add("")

    research = case.research if case.research and case.research.get("ai") else None
    if research:
        add("## " + _("A deeper look at this case"))
        if research["summary"]:
            add(research["summary"])
            add("")
        for item in research["analysis"][:3] + research["scoping"][:2]:
            add(f"- {engine._first_sentence(item['point'], 220)} ([{item['title']}]({item['url']}))")
        add("")

    findings = [f for f in case.findings if f["severity"] in ("CRITICAL", "WARNING")]
    if findings:
        add("## " + _("Evidence reviewed"))
        add(_("Collection status: **{status}**. Unknown is not healthy.", status=case.report_status or _("unknown")))
        add("")
        seen: set[str] = set()
        for f in findings:
            add(engine._finding_block(Finding(**f), seen))
            add("")

    lines.extend(engine.network_pages())
    add("")

    sources = _sources(top)
    if sources:
        add("## " + _("Sources"))
        lines.extend(sources)
        add("")

    add("## " + _("Draft message to the customer"))
    add("```text")
    add(customer_requests.first_message(case))
    add("```")
    return "\n".join(lines)


def build(case: Case) -> dict:
    i18n.set_language(case.language)
    CASES_DIR.mkdir(parents=True, exist_ok=True)
    folder = CASES_DIR / case.id
    folder.mkdir(parents=True, exist_ok=True)
    markdown = build_markdown(case)
    figures = folder / "figures"
    figures.mkdir(exist_ok=True)
    for name in diagrams.figure_names(case):
        (figures / f"{name}.svg").write_text(diagrams.render(name, case), encoding="utf-8")
    (folder / "technical-report.md").write_text(markdown, encoding="utf-8")
    title = _("Technical report: missing Prometheus metrics (AKS / Arc-enabled Kubernetes)")
    (folder / "technical-report.html").write_text(mdhtml.convert(markdown, title, case.language, base=folder), encoding="utf-8")
    return {"md": str(folder / "technical-report.md"), "html": str(folder / "technical-report.html")}
