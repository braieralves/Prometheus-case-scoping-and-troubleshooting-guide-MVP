"""Loads the committed playbook and resolves wiki / public documentation references."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from . import i18n, wiki

PLAYBOOK_FILE = Path(__file__).resolve().parent.parent / "knowledge" / "playbook.json"
WIKI_BASE = "https://dev.azure.com/supportability/AzureMonitor/_wiki/wikis/AzureMonitor.wiki"


@lru_cache(maxsize=1)
def _english_playbook() -> dict:
    return json.loads(PLAYBOOK_FILE.read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def _localized(code: str) -> dict:
    return i18n.localize_playbook(_english_playbook(), code)


def playbook() -> dict:
    """The playbook in the current language; untranslated fields fall back to English."""
    return _localized(i18n.get_language())


def _normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def wiki_entry(key: str) -> dict:
    """Return {title, url, kind, why} for a playbook wiki key, preferring the exact URL from the local cache."""
    entry = dict(playbook()["wiki"][key])
    url = entry.get("url")
    if url:
        pass  # an explicit URL in the playbook wins
    elif entry.get("id"):
        url = f"{WIKI_BASE}/{entry['id']}"
    else:
        needle = _normalize(entry.get("match", entry["title"]))
        for page in wiki.load_index():
            if needle and needle in _normalize(page["title"]):
                url = page["url"]
                break
    entry["url"] = url or f"{WIKI_BASE}/1648222"
    entry["key"] = key
    return entry


def public_doc(key: str) -> dict:
    return dict(playbook()["public_docs"][key], key=key)


AVA_FILE = Path(__file__).resolve().parent.parent / "knowledge" / "ava_history.json"


@lru_cache(maxsize=1)
def _ava_history() -> dict:
    return json.loads(AVA_FILE.read_text(encoding="utf-8"))


def ava_source() -> str:
    return _ava_history()["source"]


def ava_matches(text: str, limit: int = 3) -> list[dict]:
    """The issues seen before in AVA posts that match the text, in the order of the file (the most general first)."""
    return [entry for entry in _ava_history()["entries"] if re.search(entry["match"], text, re.I)][:limit]


def known_issue(issue_id: str) -> dict:
    """Known issue with its cached symptom text when the wiki cache is available."""
    cached = next((k for k in wiki.known_issues() if str(k["id"]) == str(issue_id)), None)
    title = cached["title"] if cached else playbook()["known_issues"].get(str(issue_id), f"Known issue {issue_id}")
    return {
        "id": str(issue_id),
        "title": title,
        "url": f"https://supportability.visualstudio.com/AzureMonitor/_workitems/edit/{issue_id}",
        "text": (cached or {}).get("text", ""),
    }


def wiki_outline(key: str, limit: int = 10) -> list[str]:
    """Section headings of a cached wiki page, so the engineer sees what the article covers."""
    entry = playbook()["wiki"][key]
    needle = _normalize(entry.get("match", entry["title"]))
    for page in wiki.load_index():
        if needle and needle in _normalize(page["title"]):
            body = wiki.read_page(page)
            headings = []
            for line in body.splitlines():
                match = re.match(r"^\s{0,3}#{1,4}\s+(.+?)\s*$", line)
                if match and not match.group(1).startswith(("Article Metadata", "📋")) and "TOC" not in match.group(1):
                    headings.append(match.group(1).strip("# *"))
            return headings[:limit]
    return []
