"""Deeper look at the case: searches the public documentation and the wiki for what the engineer described and writes cited suggestions.

The public documentation drives the technical analysis (what could explain this case, what to look at). The wiki drives the scoping
suggestions (what to scope and ask, and which TSG to start from). Every suggestion cites an excerpt that was retrieved; the model
writes nothing that is not backed by one.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

from . import brain, docs, i18n, llm, wiki

CHUNK = 1300
DOCS_TOP, WIKI_TOP, PER_PAGE = 6, 4, 2
STOP = set("the and for are was were with that this from have has had not but you your our can could would should about into when what which where there their them they then than also just only some any all more most very been being does did how why who its it's use used using need needs customer customers cluster clusters metrics metric prometheus azure monitor see get set will may might like".split())
_CACHE: dict = {}


@dataclass
class Chunk:
    source: str  # "docs" or "wiki"
    title: str
    url: str
    heading: str
    text: str
    terms: dict


def _stem(word: str) -> str:
    if word.endswith("ies") and len(word) > 5:
        word = word[:-3] + "y"
    elif word.endswith("s") and not word.endswith(("ss", "is", "us")) and len(word) > 3:
        word = word[:-1]
    if word.endswith("ing") and len(word) > 6:
        word = word[:-3]
    elif word.endswith("ed") and len(word) > 5:
        word = word[:-2]
    return word[:-1] if word.endswith("e") and len(word) > 4 else word


def _terms(text: str) -> list[str]:
    words = re.findall(r"[a-z][a-z0-9]+|\d+", text.lower())
    return [_stem(w) for w in words if w not in STOP and len(w) > 2]


def _split(body: str) -> list[tuple[str, str]]:
    """(heading, text) pieces of a page, each at most about CHUNK characters."""
    pieces: list[tuple[str, str]] = []
    heading, buffer = "", []
    sections: list[tuple[str, str]] = []
    for line in body.splitlines():
        if re.match(r"#{1,4}\s", line):
            sections.append((heading, "\n".join(buffer).strip()))
            heading, buffer = line.lstrip("# ").strip(), []
        else:
            buffer.append(line)
    sections.append((heading, "\n".join(buffer).strip()))
    for heading, text in sections:
        if len(text) < 80:
            continue
        for start in range(0, len(text), CHUNK):
            pieces.append((heading, text[start:start + CHUNK]))
    return pieces


def corpus() -> list[Chunk]:
    key = (docs.INDEX_FILE.stat().st_mtime if docs.INDEX_FILE.exists() else 0, wiki.INDEX_FILE.stat().st_mtime if wiki.INDEX_FILE.exists() else 0)
    if _CACHE.get("key") == key:
        return _CACHE["chunks"]
    chunks: list[Chunk] = []
    for source, index, read in (("docs", docs.load_index(), docs.read_page), ("wiki", wiki.load_index(), wiki.read_page)):
        for entry in index:
            for heading, text in _split(read(entry)):
                counts: dict[str, float] = {}
                for term in _terms(text):
                    counts[term] = counts.get(term, 0) + 1
                for term in _terms(entry["title"] + " " + heading):
                    counts[term] = counts.get(term, 0) + 3  # words in titles and headings say what the section is about
                chunks.append(Chunk(source, entry["title"], entry["url"], heading, text, counts))
    _CACHE.update(key=key, chunks=chunks)
    return chunks


def available() -> bool:
    """True when there is cached public documentation or wiki content to search."""
    return bool(docs.load_index() or wiki.load_index())


def retrieve(query: dict[str, float], source: str, limit: int, chunks: list[Chunk] | None = None) -> list[Chunk]:
    """The best chunks of one source for a weighted query, at most PER_PAGE per page."""
    pool = [c for c in (chunks if chunks is not None else corpus()) if c.source == source]
    if not pool:
        return []
    frequency: dict[str, int] = {}
    for chunk in pool:
        for term in chunk.terms:
            frequency[term] = frequency.get(term, 0) + 1
    scored = []
    for chunk in pool:
        score = sum(weight * math.log(1 + len(pool) / frequency[term]) * (1 + math.log(chunk.terms[term]))
                    for term, weight in query.items() if term in chunk.terms and term in frequency)
        if score > 0:
            scored.append((score, chunk))
    picked: list[Chunk] = []
    per_page: dict[str, int] = {}
    for _score, chunk in sorted(scored, key=lambda item: item[0], reverse=True):
        if per_page.get(chunk.url, 0) >= PER_PAGE:
            continue
        per_page[chunk.url] = per_page.get(chunk.url, 0) + 1
        picked.append(chunk)
        if len(picked) == limit:
            break
    return picked


def build_query(texts: list[str], specific: list[str], context: list[str]) -> dict[str, float]:
    """Weighted search terms: the engineer's words, then metric and job names (most specific), then the scenario and likely causes."""
    query: dict[str, float] = {}
    for weight, values in ((1.0, texts), (2.5, specific), (0.6, context)):
        for term in _terms(" ".join(values)):
            query[term] = max(query.get(term, 0), weight)
    return query


SYSTEM = """You are the Prometheus Case Guide. A Microsoft support engineer (no access to the customer's resources) described a case where Prometheus metrics are missing in Azure Monitor managed Prometheus (AKS or Azure Arc-enabled Kubernetes).
Do a deeper look at the case using ONLY the numbered excerpts below. D# excerpts are public documentation (Microsoft Learn for Azure Monitor, and the official Prometheus documentation at prometheus.io, whose titles start with "Prometheus docs"); W# excerpts are the internal wiki.

Write:
- "analysis": up to 4 points from D# excerpts. Each is a specific, technical observation for THIS case: what in the documentation explains or could explain what the customer sees, what is known to be supported, limited or required for what they described (for example how to scrape their workload, a limit, a required setting). Be concrete and use the customer's own terms (workload, metric and job names) where it helps.
- "scoping": up to 3 points from W# excerpts. Each is a suggestion about what to scope or ask the customer, or which wiki guide to start from, because of this case.
- "summary": one sentence with the most useful insight for the first analysis.

Rules:
- Every point has a "source": the id of the excerpt it comes from (for example "D2" or "W1"). Do not state anything an excerpt does not say. If the excerpts do not help, return fewer points, or empty lists.
- Do not invent commands, settings, limits or links. Quote a command or value only if it is in an excerpt.
- Do not walk through troubleshooting. This is the first analysis, the point is to scope the case and know what to ask and check first.
- Each point is one or two short sentences, in plain text with no Markdown links. Write in {language}; keep product names, settings, metric names and code as they are.
- Answer with one JSON object only: {{"summary": "...", "analysis": [{{"point": "...", "source": "D1"}}], "scoping": [{{"point": "...", "source": "W1"}}]}}"""


def _excerpt(label: str, chunk: Chunk) -> str:
    heading = f" > {chunk.heading}" if chunk.heading else ""
    return f"[{label}] {chunk.title}{heading}\n{chunk.text}"


def validate(data, found: dict[str, Chunk]) -> dict | None:
    """Keeps only the points that cite a retrieved excerpt of the right kind."""
    if not isinstance(data, dict):
        return None

    def points(name: str, prefix: str, limit: int) -> list[dict]:
        out = []
        for item in data.get(name) or []:
            if not isinstance(item, dict) or not isinstance(item.get("point"), str):
                continue
            source = str(item.get("source", "")).strip().upper()
            if not source.startswith(prefix) or source not in found:
                continue
            out.append({"point": " ".join(item["point"].split())[:420], "source": source, "title": found[source].title, "url": found[source].url})
        return out[:limit]

    result = {"summary": " ".join(str(data.get("summary") or "").split())[:300], "analysis": points("analysis", "D", 4), "scoping": points("scoping", "W", 3)}
    return result if result["analysis"] or result["scoping"] else None


def related(found: dict[str, Chunk]) -> list[dict]:
    """The retrieved pages as plain links, for when the model cannot write the suggestions."""
    seen, out = set(), []
    for key, chunk in found.items():
        if chunk.url not in seen:
            seen.add(chunk.url)
            out.append({"title": chunk.title, "url": chunk.url, "source": chunk.source})
    return out


def run(query: dict[str, float], summary: str, language: str, complete=llm.complete) -> dict | None:
    """Search the public documentation and the wiki for the query and have the model write cited suggestions.

    Returns {"ai": bool, "summary", "analysis", "scoping", "links"}; None when there is nothing in the caches to search.
    """
    chunks = corpus()
    found: dict[str, Chunk] = {}
    for prefix, source, limit in (("D", "docs", DOCS_TOP), ("W", "wiki", WIKI_TOP)):
        for number, chunk in enumerate(retrieve(query, source, limit, chunks), 1):
            found[f"{prefix}{number}"] = chunk
    if not found:
        return None
    result: dict | None = None
    if complete:
        prompt = "\n\n".join([SYSTEM.format(language=i18n.LANGUAGES.get(language, "English")), "CASE\n" + summary,
                              "EXCERPTS\n" + "\n\n".join(_excerpt(key, chunk) for key, chunk in found.items())])
        raw = complete(prompt)
        data = brain._parse(raw) if raw else None
        result = validate(data, found)
    if result:
        used = {p["url"] for p in result["analysis"] + result["scoping"]}
        return {"ai": True, **result, "links": [link for link in related(found) if link["url"] not in used]}
    return {"ai": False, "summary": "", "analysis": [], "scoping": [], "links": related(found)}
