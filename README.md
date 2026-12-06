# Prometheus Case Scoping and Troubleshooting Guide (MVP)

> **Status: MVP.** This repository is the single MVP for accelerating troubleshooting of missing Prometheus metrics in Azure Monitor.
>
> **MVP scope:** AKS and Azure Arc-enabled Kubernetes clusters with Azure Managed Prometheus where metrics are missing (complete default, partial default, or custom metrics) or where the workspace hits its **quota and ingestion limits** (throttling, dropped data, high cardinality, growth in volume or cost). It is an internal tool for Microsoft support escalation engineers, who have no access to the customer's resources, so it tells the engineer what to ask the customer for. The conversation is written by Claude Sonnet 5.5 (through the GitHub Copilot CLI) when available, while the causes, checks, commands and links come from a deterministic, rule-based playbook; the output is a technical report with ranked hypotheses to test.

The tool does the **first analysis** of a **missing Prometheus metrics or ingestion quota (AKS or Arc-enabled Kubernetes)** case, and nothing more: it identifies the issue, **scopes the case** (with pictures that show what is needed to build the scope), suggests **how to start the troubleshooting**, and writes **the first message for the customer** with everything needed to start (resource IDs, the troubleshooting script output, screenshots, ConfigMaps, PodMonitor/ServiceMonitor, the workspace utilization graphs and so on). It is not a troubleshooting consultant and does not guide the investigation: for that it links the internal Azure Monitor wiki (TSGs, how-tos, labs, known issues) and the public documentation that everything it says is based on: **Microsoft Learn (Azure Monitor) and the official Prometheus documentation at [prometheus.io](https://prometheus.io/docs/)**. It writes a short **technical report** for the case.

## Quick start

Requirements: Python 3.10+ (standard library only, nothing to install). For the internal wiki, Azure CLI signed in with your own account. For the AI conversation, the GitHub Copilot CLI (`copilot`) signed in with an account that can use Claude Sonnet 5.5.

```powershell
python app.py                # opens http://127.0.0.1:8765/
python app.py --sync-wiki    # refresh the local wiki cache first
python app.py --sync-docs    # refresh the local cache of the public documentation first
python app.py --no-ai        # use only the built-in rule-based conversation
```

You can also press **Sync wiki** in the UI. An indeterminate progress bar stays visible while synchronization runs (the API does not report a percentage); the result or any error appears in the conversation. Without a wiki cache the guide still works from its playbook and links; the cache adds wiki outlines, the known-issue text and the wiki excerpts of the deeper look (see below). The public documentation cache is downloaded in the background on the first run and refreshed when it is older than two weeks (no sign-in needed).

## Conversation (AI)

The engineer describes the case in their own words, in any detail, and gets the plan right away: the guide asks **no questions** by default (at most one when the description does not allow picking any scenario). Claude Sonnet 5.5 understands the message (scenario, platform, whether default metrics work, metric and job names, signals), states its assumptions in a short, natural reply (in the engineer's language), and hands over the plan. If the engineer asks something afterwards it answers briefly and points to the wiki or documentation instead of guiding the investigation. The guide appends the plan from the playbook, so commands and links never come from the model. The sidebar and the report use what the model understood, validated against the playbook's scenarios and signals.

- **How it runs:** the guide starts the GitHub Copilot CLI per message with `--model <the selected model>` (default `claude-sonnet-5.5`), with no tools, no custom instructions, no MCP servers or plugins, an empty working folder and its own configuration folder (`%TEMP%\prometheus-guide-copilot`), so nothing from your Copilot setup is loaded or changed. It uses your Copilot sign-in (no keys). A reply takes about 5 to 15 seconds; a typing indicator is shown meanwhile. **The header menu "AI: claude-sonnet-5.5" lets you choose the model** (`claude-sonnet-5.5` by default, `claude-sonnet-5`, `claude-haiku-5.5`, `gpt-5.6-sol`, `gpt-5.6-luna`, `gpt-6-sol`, `gpt-6.1-sol`, `gemini-4-neon`) or switch the AI off; the choice applies to the next message and the browser remembers it. Which models work depends on your Copilot account; if one fails, the menu shows the reason and you can pick another.
- **What is sent:** the engineer's chat messages, the last few turns and a summary of the case state. Resource IDs are replaced by placeholders (for example `<AKS cluster resource ID>`) and secrets (tokens, passwords, keys, JWTs) are masked before sending. Uploaded files and archives are never sent; only the findings the guide derives from them are summarized. Use only for cases where sending the engineer's description to Copilot is allowed.
- **Fallback:** if the Copilot CLI is missing, not signed in or does not answer, the guide says so once and continues with the built-in rule-based conversation, which also goes straight to the plan (with the best-guess scenario and buttons to switch it). `--no-ai` or `PROMETHEUS_GUIDE_AI=off` turns it off; `PROMETHEUS_GUIDE_MODEL` (the starting model), `PROMETHEUS_GUIDE_MODELS` (comma-separated ids that replace the menu) and `PROMETHEUS_GUIDE_EFFORT` (default `low`) override the model, the menu and the reasoning effort.
- **ASC:** wherever the guide suggests `sum(up) by (cluster, job)`, you can run it yourself in ASC: Azure Monitor Workspace > Query Prometheus Endpoint.

## How it works

The sidebar shows the case at a glance. The flow is short on purpose:

| Step | What happens |
|---|---|
| 1. Describe | The engineer says what the customer reported. The guide extracts the scenario (**complete default metrics missing**, **partial default metrics missing**, **custom metrics missing**, **quota or throttling** or **ingestion volume or cardinality growth**), the platform (AKS or Arc-enabled Kubernetes, also detected from resource IDs), metric and job names and signals. It never asks for resource IDs, because the engineer has no access to the customer's resources. |
| 2. Plan | One message with the **scenario and how to start** (for example, run `sum(up) by (cluster, job)` in ASC, or read the workspace utilization for quota cases), the **three most likely causes** each with its first check and its internal wiki, Microsoft Learn and Prometheus documentation links, plus the two wiki pages on network causes (firewall rules and AMPLS), which are suggested in every case. For custom metrics, checking that default metrics flow is part of the start. A **visual guide** with images follows (see below). |
| 3. Scope and customer | The **case scope** in the **DAS scoping template** (`#[BEGIN DASScopingTemplate]` ... `#[END DASScopingTemplate]`: 1. Problem Statement with what, where, when and who, 2. Support Boundaries & Success Criteria, 3. Business Impact, 4. Troubleshooting Data), ready to copy into the case notes. It is a draft built from what is known: whatever is missing is marked **To confirm with the customer**, and it fills in as the engineer adds details and attaches the customer's files. It is **not shown automatically**: the engineer presses the **Show the case scope** button to get the current version. Then a **draft first message for the customer**, ready to copy: the essential questions (what is missing and where, since when and what changed, network posture when relevant) and the evidence to send (cluster and workspace resource IDs, the **public troubleshooting script** output for AKS or the equivalent `kubectl` outputs for Arc, a screenshot, and for custom metrics the scrape configuration and `/metrics` output). The button **Show the full evidence checklist** lists every question and command from the playbook for the engineer who needs more. |
| 4. Deeper look | Right after the plan, a second message adds **a deeper look at this case** (see below): analysis from the public documentation and suggestions to scope the case from the wiki, tailored to what the engineer described. The plan and its buttons are usable while it is being written. |
| 5. Results | When the customer replies, the engineer **attaches the files the customer provided** (logs, text files such as `TroubleshootDump.txt`, templates in JSON or YAML, screenshots, zip / tar.gz archives such as `debugLogs.zip`) and sends the next message. The guide answers with the **scope** of the case, a few **suggestions for the first checks** and a **draft reply to the customer** that quotes the log messages found and asks for what is still needed. It does not continue the investigation. |
| 6. Report | Generates the **technical report** (HTML and Markdown) at any time. |

The technical report is about one page of text plus the figures: the **case summary**, the **case scope** (DAS scoping template), the **visual guide**, the **most likely causes** (with how to start, the first check and the wiki and public documentation links), the deeper look (when available), the two network wiki pages, the **sources** (Microsoft Learn, the official Prometheus documentation and the internal wiki, listed by origin), the evidence reviewed (when results were provided), and the **draft message to the customer**. Less important items in the playbook are marked `"extra": true` and left out of the lists. The HTML report embeds the figures, so the file stays complete when it is copied or sent; the Markdown report refers to the SVG files saved next to it in `figures/`.

## Quota and ingestion scenarios

Two scenarios cover the cases where the data is **not missing because of a broken pipeline**, but because of the limits of the Azure Monitor workspace or the volume that reaches it. They are read **on the workspace** (portal Metrics or ASC > Azure Monitor Metrics), so the draft message asks the customer for workspace evidence and does not ask for the cluster script, `kubectl` outputs or the Azure resource configuration.

| Scenario | When | Likely causes (playbook `hypotheses`) |
|---|---|---|
| **Quota or throttling: ingestion limits reached** | Active Time Series or Events Per Minute at 100%, dropped events or samples, gaps or missing series, a limit alert, 429 errors, a request to raise the limits | Ingestion throttling or quota exceeded; limits too low for the legitimate volume (request an increase or turn on Auto-scale); high cardinality; several clusters sharing the same limits; ingestion volume growth |
| **Ingestion volume or cardinality growth** | A jump in series, events per minute or cost, a metric with millions of series, a wish to reduce what is ingested, a workspace near its limits | High-cardinality metric or label; volume growth (node scale-out, new workloads or jobs, shorter scrape interval, minimal ingestion profile off); limits too low; several clusters sharing the limits |

What the playbook knows, taken from Microsoft Learn and the official Prometheus documentation: the default limits (1 million active time series and 1 million events per minute per workspace), the recommended alerts at 75% and 95%, the workspace metrics `Active Time Series % Utilization`, `Events Per Minute Received % Utilization`, `Events Dropped` and `Time Series Samples Dropped` (split by Reason), Auto-scale of the ingestion limits (preview), how support-ticket increases are approved (up to 2 million automatically, above that the usage must reach 50% of the desired limit), the limits of the data collection rule that cannot be increased, Metrics usage insights to find the metrics and labels that create the series, the minimal ingestion profile and scrape interval settings, and from prometheus.io that every unique combination of label values is a new series, that labels must not hold unbounded values and that a scrape that exceeds `sample_limit` or `label_limit` fails as a whole (a collector log line with `sample limit exceeded` points to the scrape job, not to throttling).

## Visual guide (images)

The guide draws figures (SVG, generated by `escalation/diagrams.py` from the state of the case, so they show **what is already known and what is still to confirm**) to explain what the engineer needs to create a scope. They appear in the chat after the plan, can be opened full size with a click, and are asked for again with the **Show the visual guide** button (or "show me a diagram"). They are saved with the technical report.

| Figure | What it shows |
|---|---|
| **Scope map** | The four sections of the DAS scoping template, with a check for what the guide already has (what, where, when, who) and a question mark, with where to get it, for what is still to confirm with the customer (business impact, evidence to request). |
| **Data path** | The six stages from the customer's targets to the dashboard (targets, ama-metrics pods, authentication and network, DCR and DCE, the workspace, query), what to check and what to ask for at each stage, and the stages where the likely causes of this case live marked as suspects. |
| **Limits** (quota and ingestion cases) | How to read the two utilization metrics (normal, approaching, high risk, throttled; with example values, not customer data), where to read them, how the limits go up, and the six pieces of evidence to collect. |
| **Decision tree** (on request) | Which scenario it is, from the two checks the engineer can run in ASC without the customer. |

![Scope map](docs/images/scope-map.svg)

![Data path](docs/images/data-path.svg)

![Limits](docs/images/quota-gauge.svg)

![Decision tree](docs/images/scenario-tree.svg)

(The images above were generated for a sample quota case.)

## Known issues and dashboard screenshots

Each likely cause lists up to two **known issues** from the playbook (title and link to the work item) next to its wiki and documentation links, and they also appear in the technical report; they are suggestions to check, not a diagnosis.

When the screenshots come from a dashboard (Grafana, a workbook, panels with "No data" or N/A), the guide adds **Dashboard screenshot: collect a HAR file**: before treating the case only as missing metrics, ask the customer for a HAR file (browser trace) recorded while the dashboard loads with the empty panels. It shows whether the panel queries are sent and what they return (an empty result, an error or a 4xx or 5xx status), which separates a collection problem from a dashboard or data source problem. The request (with the full query of one empty panel and the time range) is also added to the draft message for the customer and to the case scope. When a screenshot cannot be read (AI off), the engineer's words ("dashboard", "Grafana") decide.

## Deeper look (public documentation and wiki)

The analysis is not limited to the wiki. `escalation/research.py` searches **both** sources for what the engineer described (the words of the description, metric and job names, the scenario, the likely causes and the screenshot descriptions) and Claude writes the findings from the retrieved excerpts only:

- **What the public documentation says**: up to 4 points specific to the case (what is supported, required or limited for the workload the customer described, with its own names).
- **Suggestions to scope the case (wiki)**: up to 3 points about what to ask the customer or which wiki guide to start from.
- Every point cites the excerpt it comes from and links the page; points without a valid citation are dropped, and the model is told not to invent commands, settings or links. This is still the first analysis: it scopes the case, it does not walk through troubleshooting.
- Without the AI (or if it does not answer) the step lists the pages that match the case as plain links.

The public documentation comes from `escalation/docs.py`: the Microsoft Learn pages of the playbook plus a few more and the pages they link to inside the Azure Monitor Prometheus, metrics, data collection and AKS egress areas, and the **official Prometheus documentation (prometheus.io/docs)**: the pages that the playbook lists (overview, data model, jobs and instances, metric types, naming, instrumentation, configuration, exposition formats, querying, HTTP API, storage, rules and remote write tuning), cached as they are and never crawled. About 60 pages in total, cached under `knowledge/docs_cache/` (git-ignored); the Prometheus pages are titled "Prometheus docs: ..." so the source of every citation is clear. The causes of the playbook link their Prometheus page next to their Microsoft Learn page ("Prometheus docs:" line). The excerpts sent to the model are public documentation and internal wiki text; the case description is masked as for the conversation. `PROMETHEUS_GUIDE_DOCS_SYNC=off` disables the background download.

## How it reasons

The guide's facts are deterministic and rule based (the optional AI only writes the conversation, see above), so the same case state gives the same causes, checks and commands, and the playbook logic can be unit tested without the model.

- `escalation/extract.py` reads the engineer's text: resource IDs, metric and job names, signals (private cluster, AMPLS, 403, OOMKilled, PodMonitor, and so on), with negation handling ("no AMPLS") and "working vs missing" metrics.
- `knowledge/playbook.json` holds the scenarios, the hypotheses with scoring signals, the questions for the customer, the wiki and public documentation references, and the mapping from diagnostic findings to causes. One **request plan** (`customer_requests.request_plan`) is built for each case from the scenario, the platform, what the engineer already gave (resource IDs, screenshots, metric names), the evidence and the three likely causes shown to the engineer: the essentials first (the questions that matter for the scenario, the identifiers still missing, the script or kubectl outputs for the platform, a HAR file for dashboard screenshots), then what each cause needs (its `ask` items). The **message for the customer**, the **evidence checklist** and the **Troubleshooting Data** of the case scope all come from that plan, and the scope's boundaries, success criteria and business impact also follow the scenario, so different cases never get the same default text. The draft message is shown after "A deeper look at this case" (right away when there is no deeper look).
- The engineer can ask for the scope (also as HTML to paste in DFM), the technical report, the message for the customer or the evidence checklist in their own words: short requests are recognized without the AI in every language of the guide, and with the AI on, the model picks the matching action (`show_scope` with `format` `html`, `show_checklist`, `show_requests`, `generate_report`) for any other wording. "cx" is read as "customer".
- `escalation/reasoning.py` ranks the hypotheses from scenario weights, signals and evidence. If default metrics are flowing, pipeline causes (DCR, network, AMPLS, auth) are demoted for custom-metric cases.
- `escalation/analyzer.py` reads the output of the public [troubleshooting script](https://github.com/Azure/prometheus-collector/tree/main/internal/scripts/troubleshoot) (`TroubleshootDump.txt`), mapped with the `script_rules` of the playbook, and any pasted report that lists `[CRITICAL]`, `[WARNING]` and `[INFO]` findings.
- Guidance from the **public documentation** is part of the playbook (`public` fields, shown as "Public docs:" lines with a link) next to the internal wiki references, so the scope and the report use both.

Treat the output as hypotheses to test, not conclusions.

## Architecture

```mermaid
flowchart LR
  E[Support engineer] -->|case description, screenshots, logs| UI[Local web UI, 127.0.0.1]
  UI --> ENG[Engine: extract signals, rank causes]
  ENG --> PB[(Playbook: wiki + public docs)]
  ENG -->|masked text| LLM[Claude Sonnet 5.5 via Copilot CLI]
  ENG --> RS[Deeper look: search wiki and docs caches]
  WIKI[(Internal wiki cache, git-ignored)] --> RS
  DOCS[(Public docs cache)] --> RS
  RS -->|cited excerpts only| LLM
  ENG --> OUT[Plan, first customer message, technical report]
  OUT --> E
```

Where the AI sits and where the human stays in control:

- The model writes the conversation and the deeper look; the playbook supplies every command, check and link.
- Every point of the deeper look must cite a retrieved excerpt, or it is dropped.
- Resource IDs and secrets are masked before anything goes to the model; uploaded files are never sent.
- The engineer reads, edits and sends the customer message; nothing is sent to the customer by the tool.

## AI evaluation (method)

The automated tests use a fake model, so they prove the logic around the model (validation, citations, masking, fallback) but not how good the real model's output is. That quality is measured with a small evaluation set of real, anonymized cases:

1. Collect a set of past missing-Prometheus-metrics cases with a known root cause (set size chosen by the owner).
2. Run each case description through the tool and record the output.
3. An engineer who knows the cases rates each output on four yes/no criteria: the scenario is right; the real root cause is among the top three causes; the first customer message contains every item needed to start; no statement is wrong or unsupported.
4. Report the share of cases that pass each criterion, and compare the time to the first complete customer message with the same cases done without the tool (same stopwatch, same engineer where possible).

Already checked automatically, without a rater: commands and links come only from the playbook, and every point of the deeper look cites a retrieved excerpt. Results belong in the pitch only as measured; no figures are stated in this repository.

## Languages

The guide recognizes the language the engineer writes in. When the text is in another supported language than the one in use, it asks (in that language) whether to continue in it: **Portuguese, Spanish, French, German, Italian and Arabic** (Arabic is shown right-to-left, including the HTML report), plus English. The question is asked once per language per case, and the choice is kept when starting a new case.

Language is detected with stop-word scoring (standard library only), ignoring code, resource IDs and metric names, so short or purely technical messages never trigger it. Everything the guide says is translated: its messages and buttons, the probable causes, the questions and evidence requests for the customer, the troubleshooting steps and the technical report. Commands, resource names, wiki and documentation titles, and the text of known issues stay as in the source.

The translations were written without review by native speakers, so treat the wording as a first version and report errors. How it works:

- Source text is English. `escalation/i18n.py` wraps texts in `_()` and looks them up in `knowledge/i18n/<code>.json`, falling back to English; the playbook is translated string by string with the same mechanism (`playbook` maps an English text to its translation, so adding or rewording a playbook entry only needs the new text translated).
- Each language file has `ui` (messages), `chrome` (page labels), `playbook` (causes, questions, requests, steps) and `patterns` (regexes that let the extractor and scenario classifier understand text typed in that language).
- After changing English texts or the playbook, run `python -m escalation.i18n --todo <code>` to list the texts that still need a translation (`knowledge/i18n/_work/todo_<code>.json`), fill the values into `_work/done_<code>.json`, then `--apply <code>` to merge them (stale texts are dropped) and `--check <code>`, which verifies that every text is translated and that placeholders, commands, flags and regexes are intact. `--template` writes the full skeleton. The tests run the same check.

## Internal wiki

The wiki is the Azure Monitor support wiki on Azure DevOps (Insights, Workbooks and Managed Products > Managed Prometheus, including the Known Issues query). It is read **read-only with your own identity**: `escalation/wiki.py` gets an Azure DevOps token from your Azure CLI session (default identity first, then the Microsoft corporate tenant) and calls the wiki and work item REST APIs. Anonymous access is redirected to sign-in, so `az login` with an account that can open the wiki is required.

The pages are cached under `knowledge/wiki_cache/`, which is **git-ignored** because the content is internal. The committed playbook contains only article titles and links plus short paraphrased guidance. Generated cases (`cases/`) are git-ignored too.

## Attaching the customer's files (zip and folders)

**Attach customer files** takes the files the customer provided with the support request: logs, text files, templates (JSON, YAML), screenshots (see below) and archives (`.zip`, `.tar`, `.tar.gz`/`.tgz`, `.gz`, up to 100 MB each). Like in a chat, attaching **only attaches**: the files appear as chips above the message box (each can be removed) and nothing is analyzed until the engineer sends the next message, which can say what to do with them. The files attached together are analyzed as one body of evidence. They are read **in memory** (nothing is extracted to disk): every folder, subfolder and file is scanned for known problem patterns, binary files are skipped, big logs are read from their end (the recent part), and limits protect against huge or malicious archives. Secrets in the matching lines (tokens, passwords, keys, JWTs) are redacted in the excerpts.

The guide stays within its purpose, which is to **scope the case**; it is not an investigation tool. The answer lists what it received (files, folders, key files such as `mdsd.err`, `MetricsExtensionConsoleDebugLog.log`, the collector and `addon-token-adapter` logs, `TroubleshootDump.txt`, pod/describe output, ConfigMaps, DCR and AKS JSON), the **scope** (which components' logs show problems and when, what is not in the evidence yet), a few **suggestions for the first checks** (the most likely causes with their first check, the internal wiki article and the public documentation, including where to look in the `mdsd.err`, `mdsd.info` and `mdsd.warn` files and the `prometheus-collector` container logs) and the **draft message to the customer**, which quotes each log message found and asks for what that evidence calls for. When the engineer asks for the fix, the guide says that it only scopes the case and points to the first checks and the wiki and documentation pages. The findings re-rank the probable causes and go into the technical report. The patterns are the `log_rules` of `knowledge/playbook.json` (403 InvalidAccess, no configuration present, connection errors, certificate errors, failing scrape targets, authentication errors, throttling, OOMKilled, CrashLoopBackOff, scheduling and image pull errors, pods not Ready or restarting, custom config errors, label limits, default targets turned off, minimal ingestion, Managed Prometheus disabled, DCR without the Prometheus stream); add or adjust rules there.

Resource IDs are also collected from every readable file, within the existing archive/read limits, before logs are trimmed for finding analysis. A cluster ID containing `/providers/Microsoft.ContainerService/managedClusters/` identifies **AKS**; `/providers/Microsoft.Kubernetes/connectedClusters/` identifies **Arc-enabled Kubernetes** (case-insensitive). The detected platform and cluster ID appear in the sidebar. If both types are present, the existing platform is kept rather than guessing. All discovered resource IDs, including workspace, DCR, DCE and other Azure resources, are deduplicated across uploads and included in a **Resource IDs** section in both the Markdown and HTML technical reports, even when no problem patterns are found. Text uploads and pasted diagnostic reports use the same resource-ID detection.

## Screenshots

Customers often explain the problem with screenshots (a Grafana panel with no data, an error in the portal, a terminal). **Attach customer files** accepts images (`.png`, `.jpg`, `.jpeg`, `.gif`, `.bmp`, `.webp`), you can **paste an image** from the clipboard into the message box, and images inside a `.zip` / `.tar.gz` are picked up too (up to 5 images of 5 MB per upload).

Claude Sonnet 5.5 reads each screenshot through the same GitHub Copilot CLI route as the conversation (the image is attached to one call, then deleted): it describes what the customer is trying to show and transcribes the visible text (errors, queries, metric names, resource IDs). The description appears in the conversation and in a **Screenshots reviewed** section of the technical report. The transcribed text goes through the same checks as the log files (known problem patterns, resource IDs, AKS/Arc detection) and the signals it contains re-rank the causes. When no description of the case was given yet, **the screenshot starts the analysis**: you get the plan and the customer message from the screenshot alone. The descriptions are AI generated: confirm them against the original image.

Screenshots need the AI to be on (the Copilot CLI signed in, see Conversation (AI)); otherwise they are listed as "not analyzed" and everything else works. Unlike chat messages, **images cannot be masked** before they are sent, so check them for customer data first, and use this only for cases where sending the customer's screenshot to Copilot is allowed. The transcription is redacted for secrets (tokens, passwords, keys, JWTs) and saved with the case in `cases/` (git-ignored).

## Collecting the evidence

The engineer has no access to the customer's resources, so everything is collected **on the customer's side** (ideally with the engineer on a screen share).

**Preferred (AKS): the public troubleshooting script.** The guide asks the customer to run [`TroubleshootError.ps1`](https://github.com/Azure/prometheus-collector/tree/main/internal/scripts/troubleshoot) in Azure Cloud Shell (`./TroubleshootError.ps1 -ClusterResourceId <cluster resource ID>`) and send `TroubleshootDump.txt` and `debugLogs.zip`. The script checks the cluster's Managed Prometheus profile, the DCR association and the ama-metrics pods and collects their logs. It supports AKS only.

**If the customer cannot run the script** (and for Arc-enabled Kubernetes), the guide lists the commands that collect the most important information: `az aks show` / `az k8s-extension show`, the DCR associations and the DCR, `kubectl get` of the ama-metrics deployment, HPA and DaemonSets, `kubectl describe`, the container logs, `kubectl cp` of `mdsd.err` and the other collector logs, and the ConfigMaps.

## Project layout

```
app.py                        entry point (python app.py)
escalation/
  conversation.py             staged flow (scope, customer requests, troubleshooting steps)
  scope.py                    builds the case scope in the DAS scoping template
  brain.py, llm.py            AI conversation: prompt, validation of what the model understood; Copilot CLI runner (Claude Sonnet 5.5)
  vision.py                   reads screenshots with the same model (image attached to a Copilot CLI call)
  extract.py, reasoning.py    understanding the engineer's text; ranking causes
  customer_requests.py        what to request from the customer (IDs, screenshots, configuration)
  i18n.py                     language detection, translations lookup, translation checks
  analyzer.py                 reads the public script's output and pasted findings
  evidence.py                 reads uploaded archives (zip/tar/gz) in memory and finds problems in their files
  report.py, mdhtml.py        technical report (Markdown and HTML)
  wiki.py, knowledge.py       wiki sync/search and playbook access
  docs.py, research.py        cache of the public documentation (Microsoft Learn and prometheus.io); the deeper look (search of docs and wiki, cited suggestions)
  diagrams.py                 the figures (SVG) that show what is needed to scope the case
  server.py                   local HTTP server and JSON API (including /api/diagram)
knowledge/playbook.json       scenarios, hypotheses, references (committed)
knowledge/i18n/               translations (pt, es, fr, de, it, ar) and the English UI labels
docs/images/                  sample figures used in this README
web/                          chat UI
tests/                        unit tests and a sample diagnostic report
```

## Tests

```powershell
python -m unittest discover -s tests -v
```

The tests cover the playbook references, extraction and negation, scenario classification (including the quota and ingestion scenarios), ranking, the analyzer, the full conversation flows (partial, custom, quota, missing IDs, restart), the figures (valid SVG, what is marked known or to confirm, the suspect stage, the `/api/diagram` endpoint, the figures embedded in the report), the Prometheus documentation source, the AI conversation layer (with a fake model: understanding, validation, plan hand-off, fallback, privacy, how the Copilot CLI is called), the deeper look (page parsing, retrieval, citation checks, flow, report and API), report generation and the HTTP API. They do not need the wiki cache, network access or the Copilot CLI, and they never call the real model.

With Node.js installed, run `node --test tests/test_web.js` for the UI's wiki-sync progress, typing indicator, suggestion buttons, AI badge and error-handling tests (no packages to install).

## Notes

- The server binds to `127.0.0.1` only.
- Review and redact customer evidence before pasting it: ConfigMaps and logs can contain credentials.
- The diagnostic script overwrites the local kubeconfig entry for the cluster it connects to; run it with the customer or on a screen share.
