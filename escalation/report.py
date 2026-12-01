"""Builds the technical report for the support engineer (Markdown + HTML) from the case state."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

from . import customer_requests, mdhtml, wiki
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
    ranking = rank(case.scenario or "all_default", case.ranking_flags(), case.evidence)
    engine = Engine()
    starter = book["starter_project"]
    aks = case.facts["aks_id"] or "<AKS_RESOURCE_ID>"
    amw = case.facts["amw_id"] or "<AZURE_MONITOR_WORKSPACE_RESOURCE_ID>"
    lines: list[str] = []
    add = lines.append

    add("# Technical report: missing Prometheus metrics from AKS or Arc-enabled Kubernetes")
    add(f"_Prepared for the support engineer by the Prometheus Case Scoping and Troubleshooting Guide. Case {case.id}, {_now()}._")
    add("")
    add("## 1. Case summary")
    add("| Item | Detail |")
    add("|---|---|")
    add(f"| Scenario | **{scenario['label']}** |")
    platform = {"aks": "AKS", "arc": "Azure Arc-enabled Kubernetes"}.get(case.facts.get("platform") or "", "Not confirmed (AKS or Arc-enabled Kubernetes)")
    add(f"| Platform | {platform} |")
    default_status = {"ok": "Default metrics are being collected", "none": "No metrics are being collected at all (treated as a complete missing-metrics case)",
                      "partial": "Only some metrics are being collected", "unsure": "Not known yet: ask the customer for `sum(up) by (cluster, job)`"}.get(case.facts.get("default_status") or "")
    if default_status:
        add(f"| Default and other metrics | {default_status} |")
    from .extract import AKS_ID, AMW_ID, DCR_ID
    issue = DCR_ID.sub("[DCR ID]", AMW_ID.sub("[workspace ID]", AKS_ID.sub("[AKS ID]", " ".join(case.issue_texts))))
    understood = issue[:900].replace("|", "/").replace("\n", " ") or "Not provided"
    add(f"| Issue as understood | {understood} |")
    add(f"| Cluster resource ID | `{case.facts['aks_id'] or 'to be requested from the customer'}` |")
    add(f"| Azure Monitor workspace | `{case.facts['amw_id'] or 'to be requested from the customer'}` |")
    add(f"| Metrics / jobs named | {', '.join(f'`{m}`' for m in case.facts['metrics'] + case.facts['jobs']) or 'not provided'} |")
    from .reasoning import FLAG_LABELS
    add(f"| Signals mentioned | {', '.join(FLAG_LABELS[f] for f in sorted(case.flags) if f in FLAG_LABELS) or 'none yet'} |")
    add("")
    add(f"> {scenario['summary']} {scenario['decision_hint']}")
    add("")

    add("## 2. Where to start")
    add("1. Ask the customer for the two wiki pre-check results: pod health (`kubectl get pods -n kube-system | grep ama-metrics`) and what the workspace receives (`sum(up) by (cluster, job)`).")
    add("2. Check the known issues list below before opening a TSG.")
    add("3. Send the customer the request list in section 5 (resource IDs, screenshots, configuration) and read what they return in the order given in section 7.")
    add("4. Work the probable causes in order (section 3); fix Critical findings first, then ask the customer to re-check.")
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
        add("No diagnostic evidence has been provided yet. Request the items in section 5 from the customer and paste `technical-report.txt` or the command outputs into the assistant.")
        add("")

    add("## 5. What to request from the customer")
    add("We have no access to the customer's resources, so everything below comes from the customer. Send them this list.")
    add("")
    add(customer_requests.render(case, heading_level=3))
    add("")
    add("### Focus on the top suspects")
    for item in ranking[:4]:
        for step in item.data.get("confirm", []):
            add(f"- {step}")
    add("")
    add("### Optional one-pass collector")
    if case.facts.get("platform") == "arc":
        add(f"The collector in this project (`{starter['folder']}`) supports AKS only. For an Arc-enabled cluster use the commands in the list above.")
    else:
        add(f"For AKS, the customer can run the collector in this project (`{starter['folder']}`), which gathers the same evidence and writes its own technical report. It runs on the customer's side with their access.")
        add("")
        add("Prerequisites")
        for p in starter["prerequisites"]:
            add(f"- {p}")
        add("")
        add("```powershell")
        add("# from the root of this repository, with the IDs the customer gave you")
        metric = f' `\n  -ExpectedMetricName "{case.facts["metrics"][0]}"' if case.facts["metrics"] else ""
        add(f'powershell -ExecutionPolicy Bypass -File .\\{starter["script"]} `\n  -AksResourceId "{aks}" `\n  -MonitorWorkspaceResourceId "{amw}"{metric}')
        add("```")
        add("The script asks to confirm the Azure sign-in and the AKS credentials step, and it overwrites the local kubeconfig entry for that cluster. Run it with the customer on a screen share.")
        add("")
        add("| Output | Content |")
        add("|---|---|")
        for name, what in starter["outputs"]:
            add(f"| `{name}` | {what} |")
    add("")
    add("### Log files inside the prometheus-collector container (`kubectl exec -it <pod> -n kube-system -c prometheus-collector -- /bin/bash`)")
    add("| Symptom | Where to look |")
    add("|---|---|")
    for symptom, where in (("Metrics not reaching the workspace", "`/opt/microsoft/linuxmonagent/mdsd.err`"), ("Scrape or export failures", "`/opt/microsoft/otelcollector/collector-log.txt`"),
                           ("Throttling or send failures", "`/MetricsExtensionConsoleDebugLog.log`"), ("Authentication (MSI)", "`kubectl logs <pod> -c addon-token-adapter`"),
                           ("Custom config parsing", "`kubectl logs <operator-targets pod> -c config-reader`"), ("Target allocation / CRDs", "`kubectl logs <operator-targets pod> -c targetallocator`")):
        add(f"| {symptom} | {where} |")
    add("")

    add("## 6. What to ask the customer")
    for item in book["customer_questions"]:
        qid = item["id"]
        if qid == "which_metrics" and case.facts["metrics"]:
            continue
        if qid == "default_metrics" and case.facts.get("default_status") in ("ok", "none"):
            continue
        if item.get("scope") == "custom" and not customer_requests._wants_custom(case):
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
    keys: list[str] = ["troubleshoot", "overview", "enableArc" if case.facts.get("platform") == "arc" else "enable"]
    if not case.facts.get("platform"):
        keys.append("enableArc")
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
        "Could you confirm the exact metric or job names that are missing, when it started and what changed before it"
        + (", and whether the default metrics (for example `up`, `node_*`, `kube_*`) from this cluster are being collected" if case.scenario == "custom" else "")
        + ", and whether the cluster uses a private network, firewall, proxy or Private Link? "
        "Please also send the cluster and Azure Monitor workspace resource IDs, the DCR and DCE configuration, screenshots of the missing metric and of the workspace utilization metrics, "
        "the ama-metrics pod status and logs, the ama-metrics ConfigMaps"
        + (", and the custom scrape configuration (ConfigMap, PodMonitor or ServiceMonitor) with the target's `/metrics` output" if customer_requests._wants_custom(case) else "")
        + ". Please review the files for sensitive names or credentials before sending them.")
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
    (folder / "technical-report.html").write_text(mdhtml.convert(markdown, "Technical report: missing Prometheus metrics (AKS / Arc-enabled Kubernetes)"), encoding="utf-8")
    return {"md": str(folder / "technical-report.md"), "html": str(folder / "technical-report.html")}
