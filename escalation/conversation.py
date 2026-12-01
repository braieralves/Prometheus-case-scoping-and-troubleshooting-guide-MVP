"""The escalation-engineer conversation: a staged dialogue that guides the support engineer through the case."""
from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field

from . import analyzer, customer_requests, wiki
from .extract import classify, extract
from .knowledge import known_issue, playbook, wiki_entry
from .reasoning import FLAG_LABELS, Ranked, rank

YES = re.compile(r"^\s*(yes|yep|yeah|correct|right|exactly|that'?s (it|right|correct)|confirm(ed)?|sounds right|ok(ay)?)\b", re.I)
DONE = re.compile(r"^\s*(that'?s all|that is all|nothing else|no more|done|skip|continue|go ahead|proceed|next)\b", re.I)
REPORT = re.compile(r"\b(generate|create|build|give me|make|write)\b.*\breport\b|^\s*report\s*$", re.I)
RESTART = re.compile(r"\b(new case|start over|restart|reset)\b", re.I)
AKS_WORD = re.compile(r"\baks\b|azure kubernetes", re.I)
NONE_WORDS = re.compile(r"\b(no|none|nothing|not at all|missing too|also missing|all missing|everything is missing)\b", re.I)
OK_WORDS = re.compile(r"\b(yes|yep|fine|working|ok|okay|healthy|flowing|visible|collected|arriv\w+)\b", re.I)
SOME_WORDS = re.compile(r"\b(some|partial|partly|only)\b", re.I)


def msg(text: str, replies: list[tuple[str, str]] | None = None) -> dict:
    return {"role": "assistant", "text": text, "quickReplies": [{"label": l, "value": v} for l, v in (replies or [])]}


@dataclass
class Case:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    created: float = field(default_factory=time.time)
    stage: str = "intro"
    issue_texts: list[str] = field(default_factory=list)
    suggested: str | None = None
    scenario: str | None = None
    facts: dict = field(default_factory=lambda: {"aks_id": None, "amw_id": None, "dcr_id": None, "platform": None, "default_status": None, "metrics": [], "jobs": [], "notes": []})
    flags: set[str] = field(default_factory=set)
    skipped: set[str] = field(default_factory=set)
    optional_asked: bool = False
    evidence: dict[str, list[str]] = field(default_factory=dict)
    findings: list[dict] = field(default_factory=list)
    report_status: str | None = None
    transcript: list[dict] = field(default_factory=list)
    reported: bool = False

    def to_dict(self) -> dict:
        data = dict(self.__dict__)
        data["flags"] = sorted(self.flags)
        data["skipped"] = sorted(self.skipped)
        return data

    @property
    def issue_text(self) -> str:
        return "\n".join(self.issue_texts)

    def all_text(self) -> str:
        return "\n".join(self.issue_texts + self.facts["notes"])

    def ranking_flags(self) -> set[str]:
        """Signals used for ranking; custom-job signals do not count when no metrics at all are collected (the pipeline comes first)."""
        if self.facts.get("default_status") == "none":
            return self.flags - {"custom_cfg", "podmonitor", "servicemonitor", "config_error", "scrape_failed", "basic_auth", "error_404"}
        return self.flags


class Engine:
    """Stateless dialogue logic; all state lives in the Case."""

    def __init__(self, report_builder=None):
        self.report_builder = report_builder

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _scenario_label(key: str) -> str:
        return playbook()["scenarios"][key]["label"]

    def _merge(self, case: Case, text: str) -> list[str]:
        """Merge extracted entities into the case and return short acknowledgements of what was new."""
        found = extract(text)
        notes: list[str] = []
        for key, value, label in (("aks_id", found.aks_id, "AKS resource ID"), ("amw_id", found.amw_id, "Azure Monitor workspace ID"), ("dcr_id", found.dcr_id, "DCR ID")):
            if value and not case.facts[key]:
                case.facts[key] = value
                notes.append(label)
        for key in ("metrics", "jobs", "healthy_metrics"):
            fresh = [v for v in getattr(found, key) if v not in case.facts.setdefault(key, [])]
            if fresh:
                case.facts[key].extend(fresh)
                label = {"metrics": "metric", "jobs": "job", "healthy_metrics": "working metric"}[key]
                notes.append(f"{label} name(s) {', '.join(f'`{v}`' for v in fresh)}")
        new_flags = found.flags - case.flags
        case.flags |= found.flags
        if not case.facts.get("platform"):
            if "arc" in found.flags:
                case.facts["platform"] = "arc"
                notes.append("platform (Arc-enabled Kubernetes)")
            elif AKS_WORD.search(text):
                case.facts["platform"] = "aks"
                notes.append("platform (AKS)")
        if "default_ok" in found.flags and not case.facts.get("default_status"):
            case.facts["default_status"] = "ok"
        if new_flags:
            case.facts["notes"].append(text.strip())
        return notes

    def _ranking(self, case: Case) -> list[Ranked]:
        return rank(case.scenario or "all_default", case.ranking_flags(), case.evidence)

    # ------------------------------------------------------------------ entry points
    def start(self, case: Case) -> list[dict]:
        out = [
            msg("Hi, I'm your escalation engineer for **Managed Prometheus on AKS and Azure Arc-enabled Kubernetes** cases. Think of me as the colleague you pull into a call: "
                "we'll work out what the customer is really asking, decide what to ask them and what to request from them, and I'll write it all up as a technical report for you at the end. "
                "We don't have access to the customer's resources, so I'll tell you what to ask the customer for instead of asking you for IDs."),
            msg("Let's start with the case. **What did the customer report?** Tell me in your own words what you understood: what is missing, where they see it, "
                "and anything they've already tried. A few sentences is plenty."),
        ]
        case.stage = "understanding"
        return self._record(case, out)

    def reply(self, case: Case, text: str = "", action: str = "") -> list[dict]:
        text = (text or "").strip()
        if text:
            case.transcript.append({"role": "user", "text": text})
        if action == "restart" or (text and RESTART.search(text) and len(text) < 40):
            fresh = Case()
            case.__dict__.update(fresh.__dict__)
            return self.start(case)
        if action == "report" or (text and REPORT.search(text)):
            return self._record(case, self._report(case))
        handler = {"understanding": self._understanding, "default_check": self._default_check, "facts": self._facts, "analysis": self._analysis,
                   "done": self._analysis}.get(case.stage, self._understanding)
        return self._record(case, handler(case, text, action))

    @staticmethod
    def _record(case: Case, messages: list[dict]) -> list[dict]:
        case.transcript.extend({"role": "assistant", "text": m["text"]} for m in messages)
        return messages

    def summary(self, case: Case) -> dict:
        """Compact view of the case for the UI sidebar."""
        if case.reported:
            progress = 5
        elif case.findings:
            progress = 4
        elif case.stage == "analysis":
            progress = 3
        elif case.stage in ("facts", "default_check"):
            progress = 2
        elif case.suggested:
            progress = 1
        else:
            progress = 0
        top = [{"title": r.title, "score": round(r.score, 1)} for r in self._ranking(case)[:3]] if case.scenario else []
        platform = {"aks": "AKS", "arc": "Arc-enabled Kubernetes"}.get(case.facts.get("platform") or "")
        default_status = {"ok": "Flowing", "none": "Not collected", "partial": "Partly collected", "unsure": "Unknown, ask the customer"}.get(case.facts.get("default_status") or "")
        return {"progress": progress, "scenario": self._scenario_label(case.scenario) if case.scenario else None, "platform": platform, "defaultMetrics": default_status,
                "aksId": case.facts["aks_id"], "amwId": case.facts["amw_id"], "metrics": case.facts["metrics"], "jobs": case.facts["jobs"],
                "topCauses": top, "findings": len(case.findings), "reported": case.reported}

    # ------------------------------------------------------------------ stage 1: understanding
    def _understanding(self, case: Case, text: str, action: str) -> list[dict]:
        if action.startswith(("confirm:", "scenario:")):
            return self._confirm_scenario(case, action.split(":", 1)[1])
        if action == "rephrase":
            return [msg("Sure, go ahead and tell me again, or add what I missed. I'll re-read everything together.")]
        if case.suggested and YES.match(text):
            return self._confirm_scenario(case, case.suggested)
        if not text:
            return [msg("I didn't catch anything there. What did the customer report?")]
        case.issue_texts.append(text)
        self._merge(case, text)
        result = classify(case.issue_text)
        case.suggested = result.scenario
        out = [msg(self._playback(case, result))]
        order = sorted(result.scores, key=result.scores.get, reverse=True)
        replies = [(f"Yes: {self._scenario_label(order[0])}", f"confirm:{order[0]}")]
        replies += [(self._scenario_label(k), f"scenario:{k}") for k in order[1:]]
        replies.append(("Let me rephrase", "rephrase"))
        if result.ambiguous:
            out.append(msg(f"Honestly, I can't tell for sure whether this is **{self._scenario_label(order[0])}** or **{self._scenario_label(order[1])}** from that alone. "
                           "Which one matches what the customer described?", replies))
        else:
            out.append(msg(f"That reads to me as **{self._scenario_label(order[0])}**. Is that how you see it?", replies))
        return out

    def _playback(self, case: Case, result) -> str:
        scenario = playbook()["scenarios"][result.scenario]
        picked = []
        if case.facts["metrics"]:
            picked.append("missing metric names " + ", ".join(f"`{m}`" for m in case.facts["metrics"][:4]))
        if case.facts.get("healthy_metrics"):
            picked.append("working metrics " + ", ".join(f"`{m}`" for m in case.facts["healthy_metrics"][:4]) + " (so the collection pipeline itself seems to work)")
        if case.facts["jobs"]:
            picked.append("jobs " + ", ".join(f"`{j}`" for j in case.facts["jobs"][:4]))
        signals = [FLAG_LABELS[f] for f in sorted(case.flags) if f in FLAG_LABELS][:5]
        platform = {"aks": "AKS cluster", "arc": "Azure Arc-enabled Kubernetes cluster"}.get(case.facts.get("platform") or "", "AKS or Azure Arc-enabled Kubernetes cluster")
        parts = [f"Let me play that back so we're aligned. As I understand it, the customer expects Prometheus metrics from their {platform} in an Azure Monitor workspace, and: {scenario['summary']}"]
        if picked:
            parts.append("I noticed " + " and ".join(picked) + ".")
        if signals:
            parts.append("Things you mentioned that matter to me: " + ", ".join(signals) + ".")
        return " ".join(parts)

    def _confirm_scenario(self, case: Case, key: str) -> list[dict]:
        if key not in playbook()["scenarios"]:
            return [msg("I don't know that scenario. Pick one of the options above.")]
        case.scenario = key
        scenario = playbook()["scenarios"][key]
        out = [msg(f"Good, so this one is a **{scenario['label']}** case. {scenario['decision_hint']}")]
        if key == "custom" and not case.facts.get("default_status"):
            case.stage = "default_check"
            out.append(msg(playbook()["default_metrics_check"]["ask"],
                           [("Yes, default metrics are collected", "default:ok"), ("Only some are collected", "default:partial"),
                            ("No, nothing is collected", "default:none"), ("I don't know yet", "default:unsure")]))
            return out
        case.stage = "facts"
        out.extend(self._next_fact_or_context(case, intro=True))
        return out

    # ------------------------------------------------------------------ stage 1b: custom metrics need the default metrics status
    def _default_check(self, case: Case, text: str, action: str) -> list[dict]:
        answer = action.split(":", 1)[1] if action.startswith("default:") else ""
        if not answer:
            if not text:
                return [msg("Are the default metrics (`up`, `node_*`, `container_*`, `kube_*`) being collected? Pick an option or tell me what you know.")]
            case.issue_texts.append(text)
            self._merge(case, text)
            if case.facts.get("default_status") == "ok":
                answer = "ok"
            elif NONE_WORDS.search(text):
                answer = "none"
            elif SOME_WORDS.search(text):
                answer = "partial"
            elif OK_WORDS.search(text):
                answer = "ok"
            else:
                answer = "unsure"
        check = playbook()["default_metrics_check"]
        case.facts["default_status"] = answer
        if answer == "none":
            case.scenario = "all_default"
        case.stage = "facts"
        return [msg(check[answer])] + self._next_fact_or_context(case, intro=True)

    # ------------------------------------------------------------------ stage 2: facts
    def _captured(self, case: Case) -> str:
        have = []
        if case.facts.get("platform"):
            have.append("platform")
        if case.facts["metrics"]:
            have.append("metric names")
        if case.facts["jobs"]:
            have.append("job names")
        return ", ".join(have)

    def _next_fact_or_context(self, case: Case, intro: bool = False) -> list[dict]:
        out: list[dict] = []
        if intro:
            captured = self._captured(case)
            out.append(msg("Now, what do you already know from the customer? Don't worry about resource IDs: we don't have access to their resources, so I'll give you the list to request from them."
                           + (f" From what you've told me so far I already have: **{captured}**." if captured else "")))
        if not case.facts.get("platform") and "platform" not in case.skipped:
            out.append(msg("Is the customer's cluster an **AKS** cluster or an **Azure Arc-enabled Kubernetes** cluster? It changes the commands I'll give you for the customer.",
                           [("AKS", "platform:aks"), ("Azure Arc-enabled Kubernetes", "platform:arc"), ("I don't know yet", "skip:platform")]))
            return out
        if not case.optional_asked:
            case.optional_asked = True
            out.append(msg("Anything else you already know helps me narrow it down. Answer whatever you can, in any form:\n"
                           "- the **exact metric or job name** that is missing, and where the customer looks at it\n"
                           "- **when it started** and what changed just before (enable, upgrade, scale, ConfigMap, network)\n"
                           "- **network**: private cluster, firewall or proxy, AMPLS / Private Link\n"
                           "- **custom config**: ama-metrics-prometheus-config, PodMonitor or ServiceMonitor, and the target",
                           [("That's all I have", "done_facts")]))
            return out
        return out + self._deliver_plan(case)

    def _facts(self, case: Case, text: str, action: str) -> list[dict]:
        if action.startswith("platform:"):
            case.facts["platform"] = action.split(":", 1)[1]
            return self._next_fact_or_context(case)
        if action.startswith("skip:"):
            case.skipped.add(action.split(":", 1)[1])
            return [msg("No problem. I'll show the commands for both AKS and Arc-enabled Kubernetes.")] + self._next_fact_or_context(case)
        if action == "done_facts" or (text and DONE.match(text) and len(text) < 40):
            case.optional_asked = True
            return self._deliver_plan(case)
        if not text:
            return [msg("Tell me what you know, or say that's all you have.")]
        case.issue_texts.append(text)
        added = self._merge(case, text)
        ack = [f"Got it, I picked up: {', '.join(added)}." if added else "Thanks, noted."]
        return [msg(ack[0])] + self._next_fact_or_context(case)

    # ------------------------------------------------------------------ stage 3: context, questions, collection
    def _deliver_plan(self, case: Case) -> list[dict]:
        case.stage = "analysis"
        ranking = self._ranking(case)
        out = [msg(self._context_message(case, ranking))]
        known = self._known_issues(case, ranking)
        if known:
            out.append(msg("Before you spend time on a TSG, check whether this matches an **active known issue**:\n" + "\n".join(
                f"- [{k['title']}]({k['url']})" + (f"\n  _{self._first_sentence(k['text'])}_" if k["text"] else "") for k in known)))
        out.append(msg(self._customer_questions(case)))
        out.append(msg("**What to request from the customer.** Send them this list: resource IDs, screenshots, and the configuration of the cluster and the Azure resources. "
                       "Each item says how they can get it, and the references point to the public docs and the wiki.\n\n" + customer_requests.render(case)))
        out.append(msg(self._collection_plan(case)))
        out.append(msg(self._how_to_analyze(case),
                       [("Generate the technical report", "report"), ("I have results to share", "have_results")]))
        return out

    @staticmethod
    def _first_sentence(text: str, limit: int = 220) -> str:
        sentence = re.split(r"(?<=[.!?])\s", text.strip().replace("\n", " "), maxsplit=1)[0]
        return sentence[:limit] + ("..." if len(sentence) > limit else "")

    def _context_message(self, case: Case, ranking: list[Ranked]) -> str:
        scenario = self._scenario_label(case.scenario or "all_default")
        lines = [f"Okay, here's my read of the **{scenario}** case. These are hypotheses to test, in the order I'd test them, not conclusions yet:"]
        for index, item in enumerate(ranking[:4], 1):
            why = self._first_sentence(item.data["why"], 300)
            signal = f" You pointed at {', '.join(item.signals[:3])}, which fits." if item.signals else " It is a common cause for this kind of case."
            wiki_links = ", ".join(f"[{wiki_entry(k)['title']}]({wiki_entry(k)['url']})" for k in item.data.get("wiki", [])[:2])
            lines.append(f"\n**{index}. {item.title}**\n{why}{signal}" + (f"\n   Internal wiki: {wiki_links}" if wiki_links else ""))
        lines.append("\nThe wiki's own rule applies here: get the results of the two pre-checks from the customer first (pod health, then what the workspace actually receives) because everything else depends on them.")
        return "\n".join(lines)

    def _known_issues(self, case: Case, ranking: list[Ranked]) -> list[dict]:
        ids: list[str] = []
        for item in ranking[:4]:
            ids.extend(item.data.get("known_issues", []))
        found = [known_issue(i) for i in dict.fromkeys(ids)]
        words = {w for w in re.findall(r"[a-z]{5,}", case.all_text().lower())}
        scored = []
        for issue in wiki.known_issues():
            if str(issue["id"]) in {k["id"] for k in found}:
                continue
            overlap = len(words & set(re.findall(r"[a-z]{5,}", (issue["title"] + " " + issue["text"]).lower())))
            if overlap >= 6:
                scored.append((overlap, known_issue(issue["id"])))
        found += [k for _, k in sorted(scored, key=lambda s: s[0], reverse=True)[:2]]
        return found[:5]

    def _customer_questions(self, case: Case) -> str:
        questions = []
        for item in playbook()["customer_questions"]:
            qid = item["id"]
            if qid == "which_metrics" and case.facts["metrics"]:
                continue
            if qid == "network" and {"private_network", "ampls", "firewall_proxy"} & case.flags:
                continue
            if qid == "default_metrics" and case.facts.get("default_status") in ("ok", "none"):
                continue
            if item.get("scope") == "custom" and not customer_requests._wants_custom(case):
                continue
            questions.append(f"- **{item['q']}**\n  _Why: {item['why']}_")
        return "**What to ask the customer** (so you're not guessing):\n" + "\n".join(questions)

    def _collection_plan(self, case: Case) -> str:
        starter = playbook()["starter_project"]
        aks = case.facts["aks_id"] or "<AKS_RESOURCE_ID>"
        amw = case.facts["amw_id"] or "<AZURE_MONITOR_WORKSPACE_RESOURCE_ID>"
        metric = f' `\n  -ExpectedMetricName "{case.facts["metrics"][0]}"' if case.facts["metrics"] else ""
        command = (f'# from the root of this repository, with the IDs the customer gave you\n'
                   f'powershell -ExecutionPolicy Bypass -File .\\{starter["script"]} `\n  -AksResourceId "{aks}" `\n  -MonitorWorkspaceResourceId "{amw}"' + (f'{metric}' if metric else ""))
        manual = []
        for item in self._ranking(case)[:3]:
            for step in item.data.get("confirm", [])[:2]:
                manual.append(f"- {step}  _(for: {item.title.split('(')[0].strip()})_")
        text = ("**Focus the customer's checks on my top suspects:**\n" + ("\n".join(manual) or "- Follow the wiki pre-checks.") + "\n\n")
        if case.facts.get("platform") == "arc":
            text += ("**One-pass collector:** the diagnostic collector in this project (`" + starter["folder"] + "`) supports **AKS only**. For an Arc-enabled cluster use the commands in the list above.\n\n")
        else:
            text += (f"**Optional one-pass collector (AKS).** If the customer prefers a single script, the collector in this project (`{starter['folder']}`) gathers the same evidence "
                     "(DCR/DCE/AMPLS, pod status, logs, ConfigMaps, monitors, ingestion limits) and writes a technical report. It must run **on the customer's side** with their access. "
                     f"Prerequisites:\n{chr(10).join('- ' + p for p in starter['prerequisites'])}\n\n```powershell\n{command}\n```\n"
                     "It asks for confirmation of the Azure sign-in and the AKS credentials step and **overwrites the local kubeconfig entry** for that cluster, so run it with the customer on a screen share. "
                     f"A local web UI is also available (`python {starter['ui']}`).\n\n")
        return text + ("**Then share it with me.** The customer should review and redact sensitive names first (ConfigMaps and logs can contain credentials). "
                       "Paste or upload what they send (for example `technical-report.txt`) here and I'll interpret it.")

    def _how_to_analyze(self, case: Case) -> str:
        return (
            "**How I'd read the results once you have them**\n"
            "1. Start with the executive summary and the **Critical** findings; fix those before anything else.\n"
            "2. Look at the **ingestion charts**: utilization at or above 100% means the workspace drops data (that is an ICM for a limit increase per the limits TSG).\n"
            "3. Check the **pods table**: 2/2 containers Ready and restarts that match the number of ConfigMap changes; OOMKilled means volume is too high.\n"
            "4. Read **scrape failures** per job: connection refused means nothing listens, 404 means wrong path, 400 on node usually means TLS.\n"
            "5. Treat IMDS, proxy and startup lines as noise unless they appear next to authentication, throttling or network errors.\n\n"
            "When you have the report, paste it here and I'll go through it with you. Or I can generate your **technical report** now with everything so far."
        )

    # ------------------------------------------------------------------ stage 4: analysis
    def _analysis(self, case: Case, text: str, action: str) -> list[dict]:
        if action == "have_results":
            return [msg("Great. Paste the content of `technical-report.txt` (or the key findings and any log lines) in the box, or use **Upload evidence**. I'll read it with you.")]
        if not text:
            return [msg("Paste the technical report or the findings you want me to look at, or tell me what you found.")]
        if analyzer.looks_like_report(text):
            return self._analyze_report(case, text)
        before = self._ranking(case)[:1]
        added = self._merge(case, text)
        case.issue_texts.append(text)
        after = self._ranking(case)
        out = []
        if before and after and before[0].id != after[0].id:
            out.append(msg(f"That changes my thinking. **{after[0].title}** now comes first, because of what you just told me. Here's my updated order:\n" + self._ranking_lines(after[:4])))
        elif added:
            out.append(msg(f"Thanks, I added that. I picked up: {', '.join(added)}. My top suspect is still **{after[0].title}**."))
        hits = self._search(text)
        if hits:
            out.append(msg("Here's what the wiki and docs say about that:\n" + hits))
        if not out:
            out.append(msg("Understood. If you have the diagnostic output, paste `technical-report.txt` and I'll interpret it, or I can generate the technical report now."))
        out[-1]["quickReplies"] = [{"label": "Generate the technical report", "value": "report"}]
        return out

    def _ranking_lines(self, ranking: list[Ranked]) -> str:
        return "\n".join(f"{i}. {r.title}" for i, r in enumerate(ranking, 1))

    def _analyze_report(self, case: Case, text: str) -> list[dict]:
        parsed = analyzer.parse_report(text)
        if parsed.aks_id and not case.facts["aks_id"]:
            case.facts["aks_id"] = parsed.aks_id
        if parsed.amw_id and not case.facts["amw_id"]:
            case.facts["amw_id"] = parsed.amw_id
        case.report_status = parsed.status
        case.findings = [f.__dict__ for f in parsed.findings]
        case.evidence = analyzer.evidence_by_hypothesis(parsed)
        counts = {s: sum(1 for f in parsed.findings if f.severity == s) for s in ("CRITICAL", "WARNING", "INFO")}
        if not parsed.findings:
            return [msg("I can read that, but I didn't find structured findings (`[CRITICAL]`, `[WARNING]`, `[INFO]`). "
                        "Paste `technical-report.txt` from the diagnostic run, or tell me what you see and I'll reason from it.")]
        out = [msg(f"Thanks, I went through it. {len(parsed.findings)} findings: **{counts['CRITICAL']} critical, {counts['WARNING']} warning, {counts['INFO']} informational**"
                   + (f" (collection {parsed.status.lower()})." if parsed.status else ".")
                   + (" Remember an **Incomplete** collection means some evidence is Unknown, not healthy." if parsed.status == "Incomplete" else ""))]
        important = [f for f in parsed.findings if f.severity in ("CRITICAL", "WARNING")]
        for finding in important[:5]:
            evidence = "\n".join(f"   - {e}" for e in finding.evidence[:3])
            steps = "\n".join(f"   {i}. {s}" for i, s in enumerate(finding.next_steps, 1))
            link = ""
            if finding.hypothesis:
                hyp = next((h for h in playbook()["hypotheses"] if h["id"] == finding.hypothesis), None)
                if hyp and hyp.get("wiki"):
                    entry = wiki_entry(hyp["wiki"][0])
                    link = f"\n   Wiki: [{entry['title']}]({entry['url']})"
            out.append(msg(f"**[{finding.severity}] {finding.title}**\n"
                           + (f"What the evidence says:\n{evidence}\n" if evidence else "")
                           + (f"What it means: {finding.meaning}\n" if finding.meaning else "")
                           + (f"What I'd do next:\n{steps}" if steps else "") + link))
        infos = [f for f in parsed.findings if f.severity == "INFO" and f.hypothesis]
        if infos:
            out.append(msg("Informational context worth keeping in mind: " + "; ".join(f.title for f in infos[:4]) + "."))
        ranking = self._ranking(case)
        out.append(msg("With that evidence, my updated order of causes:\n" + self._ranking_lines(ranking[:4])
                       + f"\n\nIf I had to pick where to push first: **{ranking[0].title}**.", [("Generate the technical report", "report")]))
        return out

    def _search(self, text: str) -> str:
        hits = wiki.search(text, limit=3)
        if hits:
            return "\n".join(f"- [{h.title}]({h.url})" + (f": _{h.excerpt[:200]}_" if h.excerpt else "") for h in hits)
        terms = set(re.findall(r"[a-z]{4,}", text.lower()))
        results = []
        for key, entry in playbook()["wiki"].items():
            blob = (entry["title"] + " " + entry["why"]).lower()
            if len(terms & set(re.findall(r"[a-z]{4,}", blob))) >= 2:
                e = wiki_entry(key)
                results.append(f"- [{e['title']}]({e['url']}): {e['why']}")
        return "\n".join(results[:3])

    # ------------------------------------------------------------------ report
    def _report(self, case: Case) -> list[dict]:
        if self.report_builder is None:
            return [msg("The report builder is not available in this session.")]
        paths = self.report_builder(case)
        case.reported = True
        links = " | ".join(f"[{label}](/api/report?case={case.id}&format={fmt})" for label, fmt in (("Open technical report (HTML)", "html"), ("Download Markdown", "md")))
        missing = [label for key, label in (("aks_id", "cluster resource ID"), ("amw_id", "workspace ID")) if not case.facts[key]]
        note = f" Note: it uses placeholders for the {', '.join(missing)} until the customer sends them." if missing else ""
        return [msg("Your technical report is ready. It has the case summary, probable causes, what to ask and request from the customer, how to analyze the results, "
                    f"matching known issues, internal wiki and public documentation, and escalation guidance.{note}\n\n{links}",
                    [("Start a new case", "restart")])]
