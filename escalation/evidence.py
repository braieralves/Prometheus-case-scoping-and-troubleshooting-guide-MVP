"""Reads an uploaded archive (zip, tar, tar.gz or a single .gz) of collected evidence in memory, finds known problems in its
folders and files, and maps them to causes and fixes from the playbook (wiki and public documentation).

Nothing is extracted to disk; only resource IDs and short excerpts of matching lines are retained.
"""
from __future__ import annotations

import gzip
import io
import re
import tarfile
import zipfile
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import PurePosixPath

from . import analyzer, vision
from .analyzer import Finding
from .extract import find_resource_ids
from .knowledge import playbook

MAX_ARCHIVE = 100 * 1024 * 1024
MAX_UNPACKED = 400 * 1024 * 1024
MAX_FILES = 3000
MAX_RAW = 8 * 1024 * 1024
KEEP_TAIL = 2 * 1024 * 1024
MAX_TOTAL_READ = 80 * 1024 * 1024
MAX_SAMPLES = 4
MAX_LINE = 20000

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
SECRET = re.compile(r"(?i)\b(authorization|bearer|password|passwd|pwd|secret|token|sig|accountkey|client_secret|apikey|api-key)\b(\s*[=:]\s*|\s+)\S+")
JWT = re.compile(r"eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}")
TIMESTAMP = re.compile(r"(\d{4})[-/](\d{2})[-/](\d{2})[T ](\d{2}:\d{2}:\d{2})")
POD_NAME = re.compile(r"(ama-metrics[a-z0-9-]*)", re.I)
COMPONENT_FILES = (("token_adapter", re.compile(r"addontokenadapter|addon-token", re.I)), ("mdsd", re.compile(r"mdsd", re.I)),
                   ("metrics_extension", re.compile(r"metricsextension", re.I)), ("collector", re.compile(r"promcollector|prometheus-collector", re.I)),
                   ("script", re.compile(r"troubleshootdump|technical-report", re.I)))
SEVERITY_ORDER = {"CRITICAL": 0, "WARNING": 1, "INFO": 2}
KEY_FILES = re.compile(r"(mdsd[._](err|warn|info|qos)[\w.-]*|metricsextension[\w.-]*\.log|promcollector\.log|addontokenadapter\.log|troubleshootdump\.txt|technical-report\.txt)$", re.I)
TEXT_NAME = re.compile(r"\.(txt|log|md|json|ya?ml|csv|conf|cfg|ini|out|err|warn|info|ps1|sh|xml|toml)$", re.I)
REPORT_HEADER = re.compile(r"TECHNICAL REPORT|Report Summary - Missing Prometheus|EVIDENCE REPORT", re.I)


class EvidenceError(Exception):
    """The archive cannot be analyzed; the message is safe to show to the engineer."""


@dataclass
class Entry:
    path: str
    size: int
    read: object  # callable returning the raw bytes (at most MAX_RAW)


@dataclass
class Result:
    name: str
    files: int = 0
    folders: int = 0
    unreadable: int = 0
    key_files: list[str] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    resource_ids: list[str] = field(default_factory=list)
    images: list[vision.ImageResult] = field(default_factory=list)
    components: dict[str, list[str]] = field(default_factory=dict)
    pods: dict[str, str] = field(default_factory=dict)


def classify(path: str) -> tuple[str | None, str | None]:
    """The agent component a log file belongs to (token_adapter, mdsd, metrics_extension, collector, script) and the ama-metrics pod it came from."""
    name = PurePosixPath(path).name
    component = next((key for key, pattern in COMPONENT_FILES if pattern.search(name)), None)
    pod = POD_NAME.search(name)
    return component, pod.group(1).lower() if pod else None


def pod_kind(pod: str) -> str:
    for marker, kind in (("ama-metrics-win-node", "windows"), ("ama-metrics-node", "node"), ("ama-metrics-ksm", "ksm"), ("ama-metrics-operator-targets", "operator")):
        if pod.startswith(marker):
            return kind
    return "replicaset"


def _clean_path(path: str) -> str:
    return str(PurePosixPath(path.replace("\\", "/").lstrip("./"))) if path.strip("./\\") else ""


def _entries(name: str, data: bytes) -> list[Entry]:
    if len(data) > MAX_ARCHIVE:
        raise EvidenceError("The archive is larger than 100 MB. Send only the logs and configuration files.")
    if vision.image_mime(data):
        return [Entry(_clean_path(name) or "image", len(data), lambda: data)]
    buffer = io.BytesIO(data)
    if zipfile.is_zipfile(buffer):
        archive = zipfile.ZipFile(buffer)
        infos = [i for i in archive.infolist() if not i.is_dir()]
        if len(infos) > MAX_FILES:
            raise EvidenceError(f"The archive has more than {MAX_FILES} files.")
        if sum(i.file_size for i in infos) > MAX_UNPACKED:
            raise EvidenceError("The archive is too large once unpacked.")
        return [Entry(_clean_path(i.filename), i.file_size, (lambda info=i: archive.open(info).read(MAX_RAW))) for i in infos if _clean_path(i.filename)]
    buffer.seek(0)
    try:
        archive = tarfile.open(fileobj=buffer, mode="r:*")
    except tarfile.TarError:
        archive = None
    if archive is not None:
        members = [m for m in archive.getmembers() if m.isfile()]
        if len(members) > MAX_FILES:
            raise EvidenceError(f"The archive has more than {MAX_FILES} files.")
        if sum(m.size for m in members) > MAX_UNPACKED:
            raise EvidenceError("The archive is too large once unpacked.")
        return [Entry(_clean_path(m.name), m.size, (lambda member=m: archive.extractfile(member).read(MAX_RAW))) for m in members if _clean_path(m.name)]
    if data[:2] == b"\x1f\x8b":
        try:
            inner = gzip.GzipFile(fileobj=io.BytesIO(data)).read(MAX_RAW)
        except (OSError, EOFError) as error:
            raise EvidenceError("The .gz file could not be read.") from error
        return [Entry(re.sub(r"\.gz$", "", name, flags=re.I) or "file", len(inner), lambda: inner)]
    raise EvidenceError("This is not a zip, tar or gzip archive.")


def _file_entries(name: str, data: bytes) -> list[Entry]:
    """The entries of one attached file: a plain text file is one entry (its recent end), anything else is read as an image or archive."""
    packed = data[:4] == b"PK\x03\x04" or data[:2] == b"\x1f\x8b"
    if TEXT_NAME.search(name) and not packed and not vision.image_mime(data):
        if len(data) > MAX_ARCHIVE:
            raise EvidenceError("A file is larger than 100 MB. Send only the logs and configuration files.")
        return [Entry(_clean_path(name) or "file", len(data), lambda: data[-MAX_RAW:])]
    return _entries(name, data)


def _decode(raw: bytes) -> str | None:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    if b"\x00" in raw[:4096]:
        return None
    return raw.decode("utf-8-sig", "replace")


def _redact(text: str) -> str:
    return JWT.sub("***", SECRET.sub(lambda m: f"{m.group(1)}=***", text))


def redact(text: str) -> str:
    """Public wrapper: masks secrets (tokens, passwords, keys, JWTs) in text that leaves the application."""
    return _redact(text)


def _excerpt(line: str) -> str:
    line = _redact(ANSI.sub("", line).strip())
    return line if len(line) <= MAX_LINE else line[:MAX_LINE] + f" [... {len(line) - MAX_LINE} more characters]"


def _timestamp(line: str) -> str:
    found = TIMESTAMP.search(line)
    return f"{found.group(1)}-{found.group(2)}-{found.group(3)} {found.group(4)}" if found else ""


@lru_cache(maxsize=None)
def _compile(pattern: str | None):
    return re.compile(pattern, re.I) if pattern else None


def analyze(name: str, data: bytes) -> Result:
    return analyze_files([(name, data)])


def analyze_files(files: list[tuple[str, bytes]]) -> Result:
    """Analyzes everything the engineer attached as one body of evidence (archives, logs, text files, screenshots)."""
    entries: list[Entry] = []
    try:
        for name, data in files:
            entries += _file_entries(name, data)
    except (zipfile.BadZipFile, tarfile.TarError, OSError, EOFError, NotImplementedError, ValueError) as error:
        raise EvidenceError("The archive is damaged or uses an unsupported format.") from error
    if not entries:
        raise EvidenceError("The archive has no files.")
    if len(entries) > MAX_FILES:
        raise EvidenceError(f"The attached files have more than {MAX_FILES} files.")
    result = Result(name=", ".join(name for name, _data in files), files=len(entries), folders=len({str(PurePosixPath(e.path).parent) for e in entries if "/" in e.path}))
    rules = playbook().get("log_rules", [])
    hits: dict[int, dict] = {}
    dump_findings: dict[str, Finding] = {}
    resource_ids: dict[str, str] = {}
    images: list[tuple[str, bytes, str]] = []
    budget = MAX_TOTAL_READ
    for entry in sorted(entries, key=lambda e: (not KEY_FILES.search(e.path), e.path)):
        if budget <= 0:
            result.unreadable += 1
            continue
        try:
            raw = entry.read()
        except Exception:  # noqa: BLE001 - a damaged member must not stop the analysis of the others
            result.unreadable += 1
            continue
        budget -= len(raw)
        mime = vision.image_mime(raw)
        if mime:
            if entry.size > vision.MAX_IMAGE_BYTES:
                result.images.append(vision.ImageResult(entry.path, "skipped", reason="the image is larger than 5 MB"))
            else:
                images.append((entry.path, raw, mime))
            continue
        resource_text = _decode(raw)
        if resource_text is None:
            result.unreadable += 1
            continue
        for resource_id in find_resource_ids(ANSI.sub("", resource_text)):
            resource_ids.setdefault(resource_id.casefold(), resource_id)
        if entry.size > KEEP_TAIL and len(raw) > KEEP_TAIL:
            raw = raw[-KEEP_TAIL:]
            text = _decode(raw)
        else:
            text = resource_text
        if text is None:
            result.unreadable += 1
            continue
        text = ANSI.sub("", text)
        base = PurePosixPath(entry.path).name
        if KEY_FILES.search(entry.path):
            result.key_files.append(base)
        component, pod = classify(entry.path)
        if component:
            pods = result.components.setdefault(component, [])
            if pod and pod not in pods:
                pods.append(pod)
        if pod:
            result.pods.setdefault(pod, pod_kind(pod))
        lowered = entry.path.lower()
        if "troubleshootdump" in lowered or analyzer.looks_like_troubleshoot_dump(text):
            for finding in analyzer.parse_troubleshoot(text).findings:
                finding.evidence = [f"{entry.path}: {finding.evidence[0]}" if finding.evidence else entry.path]
                finding.files, finding.count = [entry.path], 1
                dump_findings.setdefault(finding.title, finding)
        elif "technical-report" in lowered or REPORT_HEADER.search(text[:4000]):
            for finding in analyzer.parse_report(text).findings:
                finding.evidence = [f"{entry.path}: {finding.evidence[0]}" if finding.evidence else entry.path]
                finding.files, finding.count = [entry.path], 1
                dump_findings.setdefault(finding.title, finding)
        _scan_rules(rules, hits, entry.path, text)
    for image in vision.analyze_images(images):
        result.images.append(image)
        if image.status != "analyzed":
            continue
        image.summary, image.text = _redact(image.summary), _redact(image.text)
        for resource_id in find_resource_ids(image.summary + "\n" + image.text):
            resource_ids.setdefault(resource_id.casefold(), resource_id)
        _scan_rules(rules, hits, f"{image.path} (screenshot)", image.text)
    findings = list(dump_findings.values())
    for index, hit in hits.items():
        rule = rules[index]
        extra = hit["count"] - len(hit["samples"])
        evidence = [f"{path}: {_excerpt(line)}" for path, line in hit["samples"]]
        if extra > 0:
            evidence.append(f"+{extra}")
        findings.append(Finding(rule["severity"], rule["title"], evidence, rule["hypothesis"], rule["meaning"], [rule["fix"]],
                                list(rule.get("ask", [])), list(hit["files"]), hit["count"], hit["first"], hit["last"]))
    findings.sort(key=lambda f: (SEVERITY_ORDER.get(f.severity, 3), f.title))
    result.findings = findings
    result.key_files = sorted(set(result.key_files), key=str.lower)
    result.resource_ids = list(resource_ids.values())
    return result


def _scan_rules(rules: list, hits: dict, path: str, text: str) -> None:
    lowered = path.lower()
    for index, rule in enumerate(rules):
        if not re.search(rule.get("file") or ".", lowered):
            continue
        pattern = _compile(rule["match"])
        if rule.get("whole"):
            found = pattern.search(text)
            if found and not (rule.get("unless") and _compile(rule["unless"]).search(text)):
                _record(hits, index, path, text[max(0, found.start() - 20):found.end() + 60].replace("\n", " "))
            continue
        exclude = _compile(rule.get("exclude"))
        for line in text.splitlines():
            if pattern.search(line) and not (exclude and exclude.search(line)):
                _record(hits, index, path, line)


def _record(hits: dict, index: int, path: str, line: str) -> None:
    hit = hits.setdefault(index, {"count": 0, "samples": [], "files": {}, "first": "", "last": ""})
    hit["count"] += 1
    hit["files"][path] = hit["files"].get(path, 0) + 1
    stamp = _timestamp(line)
    if stamp:
        hit["first"] = min(hit["first"] or stamp, stamp)
        hit["last"] = max(hit["last"], stamp)
    if len(hit["samples"]) < MAX_SAMPLES and all(sample[0] != path for sample in hit["samples"]):
        hit["samples"].append((path, line))
