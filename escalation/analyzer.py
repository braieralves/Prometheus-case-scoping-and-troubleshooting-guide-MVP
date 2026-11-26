"""Reads the technical report produced by the diagnostic starter project and maps its findings to causes and next steps."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .extract import AKS_ID, AMW_ID
from .knowledge import playbook

SEVERITY_WEIGHT = {"CRITICAL": 3, "WARNING": 2, "INFO": 0.5}
FINDING = re.compile(r"^\s*\[(CRITICAL|WARNING|INFO)\]\s+(.+?)\s*$", re.I)


@dataclass
class Finding:
    severity: str
    title: str
    evidence: list[str] = field(default_factory=list)
    hypothesis: str = ""
    meaning: str = ""
    next_steps: list[str] = field(default_factory=list)


@dataclass
class ParsedReport:
    findings: list[Finding]
    aks_id: str | None
    amw_id: str | None
    status: str | None
    looks_like_report: bool


def looks_like_report(text: str) -> bool:
    return bool(re.search(r"TECHNICAL REPORT|Report Summary - Missing Prometheus|EVIDENCE REPORT", text, re.I)) or len(FINDING.findall(text)) > 0 or \
        any(FINDING.match(line) for line in text.splitlines()[:400])


def parse_report(text: str) -> ParsedReport:
    findings: list[Finding] = []
    by_key: dict[tuple[str, str], Finding] = {}
    current: Finding | None = None
    section = ""
    for line in text.splitlines():
        match = FINDING.match(line)
        if match:
            key = (match.group(1).upper(), match.group(2))
            if key not in by_key:
                by_key[key] = Finding(*key)
                findings.append(by_key[key])
            current = by_key[key]
            section = ""
            continue
        if current is None:
            continue
        stripped = line.strip()
        if stripped.startswith("Evidence:"):
            section = "evidence"
        elif stripped.startswith(("Suggested troubleshooting", "Why it matters", "Reference:")):
            section = ""
        elif section == "evidence" and stripped.startswith("*"):
            current.evidence.append(stripped.lstrip("* ").strip())
    status_match = re.search(r"Collection status[:\s]+(Complete|Incomplete)", text, re.I)
    aks = AKS_ID.search(text)
    amw = AMW_ID.search(text)
    for finding in findings:
        for rule in playbook()["analysis_map"]:
            if re.search(rule["match"], finding.title, re.I):
                finding.hypothesis = rule["hypothesis"]
                finding.meaning = rule["meaning"]
                finding.next_steps = list(rule["next"])
                break
    return ParsedReport(findings, aks.group(0) if aks else None, amw.group(0) if amw else None,
                        status_match.group(1).title() if status_match else None, looks_like_report(text))


def evidence_by_hypothesis(report: ParsedReport) -> dict[str, list[str]]:
    """Evidence notes per hypothesis id, weighted by finding severity (repeated per weight step)."""
    notes: dict[str, list[str]] = {}
    for finding in report.findings:
        if not finding.hypothesis:
            continue
        weight = SEVERITY_WEIGHT.get(finding.severity, 0.5)
        repeats = 2 if weight >= 3 else 1 if weight >= 2 else 0
        if repeats:
            notes.setdefault(finding.hypothesis, []).extend([f"[{finding.severity}] {finding.title}"] * repeats)
        else:
            notes.setdefault(finding.hypothesis, [])
    return {key: value for key, value in notes.items() if value}
