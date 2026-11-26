"""Builds the technical report for the support engineer (Markdown + HTML) from the case state."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

from . import mdhtml, wiki
from .conversation import Case, Engine
from .knowledge import known_issue, playbook, public_doc, wiki_entry, wiki_outline
from .reasoning import rank

CASES_DIR = Path(__file__).resolve().parent.parent / "cases"

ARCHITECTURE = """AKS cluster (kube-system)
  ama-metrics-*               ReplicaSet  prometheus-collector (cluster-level targets, custom jobs) + addon-token-adapter
  ama-metrics-ksm-*           ReplicaSet  kube-state-metrics
  ama-metrics-node-*          DaemonSet   prometheus-collector (kubelet, cAdvisor, node-exporter) + addon-token-adapter, one per Linux node
  ama-metrics-operator-targets-*          only with custom jobs: targetallocator + config-reader
  ama-metrics-settings-configmap          default targets, keep lists, minimal ingestion, debug mode

Data path:  prometheus-collector -> OTel collector -> Metrics Extension -> DCE -> Azure Monitor workspace
Control:    DCR (MSProm-<region>-<cluster>) + DCR association tell the agent what to collect and where to send it
Auth:       addon-token-adapter -> managed identity -> Azure Monitor workspace"""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def build_markdown(case: Case) -> str:
    book = playbook()
    scenario = book["scenarios"].get(case.scenario or "", {"label": "Not classified yet", "summary": "", "decision_hint": ""})
    ranking = rank(case.scenario or "all_default", case.flags, case.evidence)
    engine = Engine()
    starter = book["starter_project"]
    aks = case.facts["aks_id"] or "<AKS_RESOURCE_ID>"
    amw = case.facts["amw_id"] or "<AZURE_MONITOR_WORKSPACE_RESOURCE_ID>"
    lines: list[str] = []
    add = lines.append

    add("# Technical report: missing Prometheus metrics from AKS")
    add(f"_Prepared for the support engineer by the escalation assistant. Case {case.id}, {_now()}._")
    add("")
    add("## 1. Case summary")
    add("| Item | Detail |")
    add("|---|---|")
    add(f"| Scenario | **{scenario['label']}** |")
    from .extract import AKS_ID, AMW_ID, DCR_ID
    issue = DCR_ID.sub("[DCR ID]", AMW_ID.sub("[workspace ID]", AKS_ID.sub("[AKS ID]", " ".join(case.issue_texts))))
    understood = issue[:900].replace("|", "/").replace("\n", " ") or "Not provided"
    add(f"| Issue as understood | {understood} |")
    add(f"| AKS cluster | `{case.facts['aks_id'] or 'not provided yet'}` |")
    add(f"| Azure Monitor workspace | `{case.facts['amw_id'] or 'not provided yet'}` |")
    add(f"| Metrics / jobs named | {', '.join(f'`{m}`' for m in case.facts['metrics'] + case.facts['jobs']) or 'not provided'} |")
    from .reasoning import FLAG_LABELS
    add(f"| Signals mentioned | {', '.join(FLAG_LABELS[f] for f in sorted(case.flags) if f in FLAG_LABELS) or 'none yet'} |")
    gaps = [label for key, label in (("aks_id", "AKS resource ID"), ("amw_id", "workspace resource ID")) if not case.facts[key]]
    add(f"| Still missing | {', '.join(gaps) or 'nothing critical'} |")
    add("")
    add(f"> {scenario['summary']} {scenario['decision_hint']}")
    add("")

    add("## 2. Where to start")
    add("1. Run the two wiki pre-checks: pod health (`kubectl get pods -n kube-system | findstr ama-metrics`) and what the workspace receives (`sum(up) by (cluster, job)`).")
    add("2. Check the known issues list below before opening a TSG.")
    add("3. Collect evidence with the diagnostic starter project (section 5) and read it in the order given in section 7.")
    add("4. Work the probable causes in order (section 3); fix Critical findings first, then re-run the collection to confirm.")
    add("5. Escalate through the ICM path in section 9 only when the criteria are met.")
    add("")

    add("## 3. Probable causes, in the order to test them")
    add("These are hypotheses based on the scenario and the signals provided; each one says how to confirm it.")
    for index, item in enumerate(ranking[:6], 1):
        data = item.data
        add(f"### {index}. {item.title}")
        add(data["why"])
        if item.signals:
            add(f"- **Why it fits this case:** {', '.join(item.signals)}")
        for note in dict.fromkeys(item.evidence):
            add(f"- **Evidence from the diagnostic report:** {note}")
        add("- **How to confirm:**")
        for step in data.get("confirm", []):
            add(f"  - {step}")
        refs = [wiki_entry(k) for k in data.get("wiki", [])]
        if refs:
            add("- **Internal wiki:** " + "; ".join(f"[{r['title']}]({r['url']})" for r in refs))
        docs = [public_doc(k) for k in data.get("docs", [])]
        if docs:
            add("- **Public docs:** " + "; ".join(f"[{d['title']}]({d['url']})" for d in docs))
        add("")

    if case.findings:
        add("## 4. Analysis of the diagnostic evidence you provided")
        add(f"Collection status: **{case.report_status or 'unknown'}**. Unknown is not healthy.")
        add("| Severity | Finding | Meaning | Next step |")
        add("|---|---|---|---|")
        for f in case.findings:
            meaning = (f.get("meaning") or "Informational").replace("|", "/")
            nxt = (f.get("next_steps") or [""])[0].replace("|", "/")
            add(f"| {f['severity']} | {f['title'].replace('|', '/')} | {meaning} | {nxt} |")
        add("")
        for f in case.findings:
            if f["severity"] in ("CRITICAL", "WARNING") and f.get("evidence"):
                add(f"**{f['title']}**")
                for e in f["evidence"][:4]:
                    add(f"- {e}")
                add("")
    else:
        add("## 4. Analysis of the diagnostic evidence")
        add("No diagnostic evidence has been provided yet. Run the collection (section 5) and paste `technical-report.txt` into the assistant, or use the manual checks in section 5.")
        add("")

    add("## 5. What to collect and how")
    add(f"Use the [Prometheus diagnostic starter project]({starter['repo']}). It gathers in one pass what the wiki checks by hand and writes its own technical report.")
    add("")
    add("**Prerequisites**")
    for p in starter["prerequisites"]:
        add(f"- {p}")
    add("")
    add("**Run**")
    add("```powershell")
    add(starter["clone"])
    add("cd DevAcademy_Project_mvp-prometheus-diagnostic-starter")
    metric = f' `\n  -ExpectedMetricName "{case.facts["metrics"][0]}"' if case.facts["metrics"] else ""
    add(f'powershell -ExecutionPolicy Bypass -File .\\{starter["script"]} `\n  -AksResourceId "{aks}" `\n  -MonitorWorkspaceResourceId "{amw}"{metric}')
    add("```")
    add("The script asks you to confirm the Azure sign-in and the AKS credentials step, and it overwrites the local kubeconfig entry for that cluster. Run it with the customer or on a screen share.")
    add("")
    add("**Outputs**")
    add("| File | Content |")
    add("|---|---|")
    for name, what in starter["outputs"]:
        add(f"| `{name}` | {what} |")
    add("")
    add("**Manual checks if the script cannot be run**")
    for item in ranking[:4]:
        for step in item.data.get("confirm", []):
            add(f"- {step}")
    add("")
    add("**Log files inside the prometheus-collector container** (`kubectl exec -it <pod> -n kube-system -c prometheus-collector -- /bin/bash`)")
    add("| Symptom | Where to look |")
    add("|---|---|")
    for symptom, where in (("Metrics not reaching the workspace", "`/opt/microsoft/linuxmonagent/mdsd.err`"), ("Scrape or export failures", "`/opt/microsoft/otelcollector/collector-log.txt`"),
                           ("Throttling or send failures", "`/MetricsExtensionConsoleDebugLog.log`"), ("Authentication (MSI)", "`kubectl logs <pod> -c addon-token-adapter`"),
                           ("Custom config parsing", "`kubectl logs <operator-targets pod> -c config-reader`"), ("Target allocation / CRDs", "`kubectl logs <operator-targets pod> -c targetallocator`")):
        add(f"| {symptom} | {where} |")
    add("")

    add("## 6. What to ask the customer")
    for index, item in enumerate(book["customer_questions"]):
        if index == 0 and case.facts["metrics"]:
            continue
        add(f"- **{item['q']}**")
        add(f"  - _Why:_ {item['why']}")
    add("")

    add("## 7. How to analyze what you collect")
    add("Read in this order: executive summary and Critical findings, ingestion charts, pods table, scrape failures per job, then in-container search and logs. Treat IMDS, proxy and startup messages as noise unless they sit next to authentication, throttling or network errors.")
    add("| If you see | It means | Next step |")
    add("|---|---|---|")
    for rule in book["analysis_map"]:
        add(f"| {rule['match'].replace('|', ' / ')} | {rule['meaning']} | {rule['next'][0]} |")
    add("")
    add("Useful workspace checks: `sum(up) by (cluster, job)` (which jobs report; node should be 1 or more per node), and the metrics Active Time Series % Utilization and Events Per Minute Ingested % Utilization, which must stay below 100%.")
    add("")

    add("## 8. Known issues to rule out")
    ids: list[str] = []
    for item in ranking[:6]:
        ids.extend(item.data.get("known_issues", []))
    for issue_id in dict.fromkeys(ids):
        issue = known_issue(issue_id)
        add(f"- [{issue['title']}]({issue['url']})")
        if issue["text"]:
            add(f"  - _{Engine._first_sentence(issue['text'], 300)}_")
    if not ids:
        add("- None matched the signals so far; still check the wiki's full list.")
    add("")

    add("## 9. Escalation guidance")
    add("- **Throttling:** if Active Time Series % Utilization or Events Per Minute Ingested % Utilization is above 100%, create an ICM to request a limit increase using the limits TSG template. Request based on the observed value plus headroom, and use separate ICMs for ingestion and query limits.")
    add("- **Ingestion limit guidance (wiki):** requests up to 2M are normally approved; between 2M and 50M, approval is based on roughly 50% utilization of the current usage; above 50M the metrics platform team reviews. Default limits are 1,000,000 active time series and 1,000,000 events per minute.")
    add("- **Support boundaries:** Managed Prometheus configuration and collection belongs to Monitor; control-plane metrics not emitted although Prometheus is correct, node scheduling and taints belong to AKS; Grafana configuration and access belongs to Azure Managed Grafana. If AKS needs Monitor, they send a collab task with the Managed Prometheus support topic; do not transfer ICMs directly to the Monitor product group.")
    add("- **PG escalation:** use the Managed Prometheus ICM templates through ASC (landing page below). Attach cluster and workspace IDs, the UTC time window, the diagnostic evidence and what you already ruled out.")
    add("")

    add("## 10. Internal wiki references")
    add("Pre-checks and TSGs are listed first. Open the page to follow the full steps.")
    seen: set[str] = set()
    ordered = ["index", "htPodStatus", "htQueryAmw", "tsgCollection", "htLogs"]
    for item in ranking[:6]:
        ordered.extend(item.data.get("wiki", []))
    ordered.extend(["tsgLimits", "landing", "refArchitecture", "refKubectl", "refQa", "labGeneral"])
    add("| Article | Type | Why it matters here |")
    add("|---|---|---|")
    for key in ordered:
        if key in seen:
            continue
        seen.add(key)
        entry = wiki_entry(key)
        add(f"| [{entry['title']}]({entry['url']}) | {entry['kind']} | {entry['why']} |")
    add("")
    for key in [k for k in ordered if k in seen and wiki_outline(k)][:6]:
        entry = wiki_entry(key)
        add(f"**{entry['title']}** covers: " + "; ".join(wiki_outline(key, 8)))
    add("")

    add("## 11. Public documentation")
    keys: list[str] = ["troubleshoot", "overview", "enable"]
    for item in ranking[:6]:
        keys.extend(item.data.get("docs", []))
    for key in dict.fromkeys(keys):
        d = public_doc(key)
        add(f"- [{d['title']}]({d['url']})")
    add("")

    add("## 12. Architecture reference")
    add("```")
    add(ARCHITECTURE)
    add("```")
    add("")

    add("## 13. Draft message to the customer")
    add("> Hello, thank you for the details. To find why the Prometheus metrics are missing, we are checking the collection pipeline from the cluster to the Azure Monitor workspace. "
        "Could you confirm the exact metric or job names that are missing, when it started and what changed before it, and whether the cluster uses a private network, firewall, proxy or Private Link? "
        "If possible, please run our diagnostic collection (or share your screen while we run it) and send the generated technical report, after reviewing it for sensitive names.")
    add("")
    add("---")
    add("_This report was generated from the case conversation, the playbook and, when available, the locally cached internal wiki. Treat hypotheses as things to test._")
    return "\n".join(lines)


def build(case: Case) -> dict:
    CASES_DIR.mkdir(parents=True, exist_ok=True)
    folder = CASES_DIR / case.id
    folder.mkdir(parents=True, exist_ok=True)
    markdown = build_markdown(case)
    (folder / "technical-report.md").write_text(markdown, encoding="utf-8")
    (folder / "technical-report.html").write_text(mdhtml.convert(markdown, "Technical report: missing Prometheus metrics from AKS"), encoding="utf-8")
    return {"md": str(folder / "technical-report.md"), "html": str(folder / "technical-report.html")}
