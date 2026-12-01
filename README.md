# Prometheus Case Scoping and Troubleshooting Guide (MVP)

> **Status: MVP.** This repository is the single MVP for accelerating troubleshooting of missing Prometheus metrics in Azure Monitor. It combines the guide and the optional evidence collector in one project.
>
> **MVP scope:** AKS and Azure Arc-enabled Kubernetes clusters with Azure Managed Prometheus where metrics are missing (complete default, partial default, or custom metrics). It is an internal tool for Microsoft support escalation engineers, who have no access to the customer's resources, so it tells the engineer what to ask the customer for. It is deterministic and rule based, and the output is a technical report with ranked hypotheses to test.

The tool helps the engineer **scope the case** and lists **everything to collect and every step to follow** for troubleshooting a **missing Prometheus metrics (AKS or Arc-enabled Kubernetes)** case. It is a guide, not a replacement for the engineer: it asks a few questions about the case, then lists what to ask the customer and what to request from them (resource IDs, screenshots, ConfigMaps, PodMonitor/ServiceMonitor, DCR/DCE and other configuration), the probable causes to test in order, and the troubleshooting steps, using the internal Azure Monitor wiki (TSGs, how-tos, labs, known issues) and the public documentation. It writes a **technical report** for the case.

It includes its own diagnostic collector in [`tools/diagnostic-starter`](tools/diagnostic-starter) (AKS only), an optional one-pass script the customer can run; the guide can read the technical report it produces and interpret it.

## Quick start

Requirements: Python 3.10+ (standard library only, nothing to install). For the internal wiki, Azure CLI signed in with your own account.

```powershell
python app.py                # opens http://127.0.0.1:8765/
python app.py --sync-wiki    # refresh the local wiki cache first (needs az login)
```

You can also press **Sync wiki** in the UI. Without a wiki cache the guide still works from its playbook and links; the cache adds wiki outlines and the known-issue text.

## How it works

The guide asks the engineer for the case description and a few facts, one step at a time; the sidebar shows the case at a glance.

| Step | What happens |
|---|---|
| 1. Issue | Asks what the customer reported and plays back its understanding (what is missing, signals it noticed, metrics that are missing versus metrics that work). |
| 2. Scenario | Proposes one of three scenarios and asks the engineer to confirm: **complete default metrics missing**, **partial default metrics missing**, **custom metrics missing**. For **custom metrics** it also asks whether the default metrics and other metrics are being collected, because the problem can be a general "no metrics collected". If nothing is collected, the case is handled as complete default metrics missing and the pipeline is checked first. |
| 3. Information | Confirms the platform (AKS or Arc-enabled Kubernetes), then asks what the engineer already knows: metric/job names, onset and changes, network posture and custom config. It does **not** ask for resource IDs, because the engineer has no access to the customer's resources. |
| 4. Causes | Gives a short, ranked context of probable causes with the reasons they fit this case, the wiki article for each, and matching **known issues**. |
| 5. Customer | Lists the **questions to ask the customer** and the **evidence to request**, grouped as resource identifiers (cluster, workspace, DCR, DCE, Grafana), screenshots, cluster configuration (pod status, logs, ConfigMaps) and Azure configuration (DCR, DCE, associations, extension or Azure Monitor profile, network). For custom metrics it adds the custom scrape ConfigMaps, PodMonitor/ServiceMonitor, target workload, `/metrics` evidence and Prometheus UI targets. Each item has the command or portal path, with public documentation and wiki references. |
| 6. Analyze | The engineer pastes or uploads what the customer sends (for example the collector's `technical-report.txt`); the guide explains each Critical/Warning finding, links the wiki article, and re-ranks the causes. New information typed in also re-ranks them. |
| 7. Report | Generates the **technical report** (HTML and Markdown) at any time. |

The technical report covers: case summary, where to start, probable causes in test order with how to confirm each, analysis of the evidence (when provided), what to request from the customer (and the optional collector), what to ask the customer, how to analyze the results, known issues to rule out, escalation guidance (throttling and ICM, support boundaries, PG escalation), internal wiki references, public Microsoft documentation, an architecture reference, and a draft message to the customer.

## How it reasons

The guide is deterministic and rule based (no LLM, no external calls during the conversation), so the same input gives the same answer and it can be unit tested.

- `escalation/extract.py` reads the engineer's text: resource IDs, metric and job names, signals (private cluster, AMPLS, 403, OOMKilled, PodMonitor, and so on), with negation handling ("no AMPLS") and "working vs missing" metrics.
- `knowledge/playbook.json` holds the scenarios, the hypotheses with scoring signals, the questions for the customer, the wiki and public documentation references, and the mapping from diagnostic findings to causes.
- `escalation/reasoning.py` ranks the hypotheses from scenario weights, signals and evidence. If default metrics are flowing, pipeline causes (DCR, network, AMPLS, auth) are demoted for custom-metric cases.
- `escalation/analyzer.py` parses the diagnostic starter's `technical-report.txt` (findings, severities, evidence, resource IDs).

Treat the output as hypotheses to test, not conclusions.

## Languages

The guide recognizes the language the engineer writes in. When the text is in another supported language than the one in use, it asks (in that language) whether to continue in it: **Portuguese, Spanish, French, German, Italian and Arabic** (Arabic is shown right-to-left, including the HTML report), plus English. The question is asked once per language per case, and the choice is kept when starting a new case.

Language is detected with stop-word scoring (standard library only), ignoring code, resource IDs and metric names, so short or purely technical messages never trigger it. Everything the guide says is translated: its messages and buttons, the probable causes, the questions and evidence requests for the customer, the troubleshooting steps and the technical report. Commands, resource names, wiki and documentation titles, and the text of known issues stay as in the source.

The translations were written without review by native speakers, so treat the wording as a first version and report errors. How it works:

- Source text is English. `escalation/i18n.py` wraps texts in `_()` and looks them up in `knowledge/i18n/<code>.json`, falling back to English; the playbook is overlaid the same way.
- Each language file has `ui` (messages), `chrome` (page labels), `playbook` (causes, questions, requests, steps) and `patterns` (regexes that let the extractor and scenario classifier understand text typed in that language).
- `python -m escalation.i18n --template` writes `knowledge/i18n/_template.json` from the current English source. After changing English texts or the playbook, update the language files and run `python -m escalation.i18n --check <code>`, which verifies keys, placeholders, commands and flags, list lengths and regexes. The tests run the same check.

## Internal wiki

The wiki is the Azure Monitor support wiki on Azure DevOps (Insights, Workbooks and Managed Products > Managed Prometheus, including the Known Issues query). It is read **read-only with your own identity**: `escalation/wiki.py` gets an Azure DevOps token from your Azure CLI session (default identity first, then the Microsoft corporate tenant) and calls the wiki and work item REST APIs. Anonymous access is redirected to sign-in, so `az login` with an account that can open the wiki is required.

The pages are cached under `knowledge/wiki_cache/`, which is **git-ignored** because the content is internal. The committed playbook contains only article titles and links plus short paraphrased guidance. Generated cases (`cases/`) are git-ignored too.

## Optional one-pass collector (AKS only)

The engineer has no access to the customer's resources, so the collector runs **on the customer's side** (ideally with the engineer on a screen share). It is an optional shortcut to the evidence list the guide gives the engineer; for Arc-enabled Kubernetes use the commands in that list. The collector lives in [`tools/diagnostic-starter`](tools/diagnostic-starter) (full documentation in its [README](tools/diagnostic-starter/README.md)). It is read-only: it gathers DCR/DCE/AMPLS associations, ama-metrics pod health and logs, scrape ConfigMaps and monitors, and the workspace ingestion limits, then writes a technical report.

Prerequisites: PowerShell 5.1+ or 7+, Azure CLI (`az`), `kubectl` (and `kubelogin` for Entra-enabled clusters), and read access to the AKS cluster, the Azure Monitor workspace and the linked DCR/DCE resources.

Run from the repository root, using the IDs the customer gave you (the guide prints this command with placeholders until you have them):

```powershell
powershell -ExecutionPolicy Bypass -File .\tools\diagnostic-starter\03-prometheus-evidence-collection.ps1 `
  -AksResourceId "/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.ContainerService/managedClusters/<aks>" `
  -MonitorWorkspaceResourceId "/subscriptions/<sub>/resourceGroups/<rg>/providers/Microsoft.Monitor/accounts/<workspace>" `
  -ExpectedMetricName "<optional-metric-name>"
```

It asks you to confirm the Azure sign-in and the AKS credentials step (it overwrites the local kubeconfig entry for the cluster). Results go to `output\prom-missing-metrics-<timestamp>\` (git-ignored). Upload or paste `technical-report.txt` from that folder into the guide (step 6). A form-based alternative is `python tools/diagnostic-starter/mvp_UI/v2_runbook_web_gui.py` (opens on `http://127.0.0.1:8750`; run it from `tools/diagnostic-starter`).

## Project layout

```
app.py                        entry point (python app.py)
escalation/
  conversation.py             staged flow (scope, customer requests, troubleshooting steps)
  extract.py, reasoning.py    understanding the engineer's text; ranking causes
  customer_requests.py        what to request from the customer (IDs, screenshots, configuration)
  i18n.py                     language detection, translations lookup, translation checks
  analyzer.py                 reads the diagnostic starter's technical report
  report.py, mdhtml.py        technical report (Markdown and HTML)
  wiki.py, knowledge.py       wiki sync/search and playbook access
  server.py                   local HTTP server and JSON API
knowledge/playbook.json       scenarios, hypotheses, references (committed)
knowledge/i18n/               translations (pt, es, fr, de, it, ar) and the English UI labels
tools/diagnostic-starter/     evidence collector (PowerShell), web GUIs, prompt, checklist, its own tests
web/                          chat UI
tests/                        unit tests and a sample diagnostic report
```

## Tests

```powershell
python -m unittest discover -s tests -v
```

The tests cover the playbook references, extraction and negation, scenario classification, ranking, the analyzer, the full conversation flows (partial, custom, missing IDs, restart), report generation and the HTTP API. They do not need the wiki cache or network access.

## Notes

- The server binds to `127.0.0.1` only.
- Review and redact customer evidence before pasting it: ConfigMaps and logs can contain credentials.
- The diagnostic script overwrites the local kubeconfig entry for the cluster it connects to; run it with the customer or on a screen share.
