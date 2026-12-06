"""Local cache of the public documentation used by the research step: Azure Monitor (Microsoft Learn) and the official Prometheus documentation.

Public content, no sign-in needed. The seed pages are the public documentation pages of the playbook; the Microsoft Learn pages they link to
inside the Azure Monitor Prometheus, metrics, data collection and AKS egress areas are cached too (one level deep). The official Prometheus
documentation (https://prometheus.io/docs/) is cached only for the pages the playbook lists, never crawled. The cache is refreshed in the
background when it is missing or older than two weeks (python app.py --sync-docs forces it). It is git-ignored.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urldefrag, urljoin

from .knowledge import _english_playbook

CACHE_DIR = Path(__file__).resolve().parent.parent / "knowledge" / "docs_cache"
INDEX_FILE = CACHE_DIR / "index.json"
MAX_PAGES = 90
MAX_AGE_DAYS = 14
TIMEOUT = 30
MAX_CHARS = 300_000  # the Prometheus configuration reference alone is about 210,000 characters
EXTRA_SEEDS = [f"https://learn.microsoft.com/en-us/azure/azure-monitor/{path}" for path in (
    "containers/prometheus-exporters", "containers/kubernetes-monitoring-firewall", "containers/prometheus-metrics-multiple-workspaces",
    "containers/prometheus-metrics-scrape-scale", "containers/prometheus-remote-write", "metrics/prometheus-api-promql")]
ALLOWED = re.compile(r"^https://learn\.microsoft\.com/en-us/azure/(azure-monitor/(containers/(prometheus|kubernetes-monitoring)|metrics/|essentials/data-collection|service-limits|reference/supported-metrics/microsoft-monitor-accounts)|aks/outbound-rules)", re.I)
PROMETHEUS = re.compile(r"^https://prometheus\.io/docs/", re.I)
PROMETHEUS_FOOTER = re.compile(r"\n+On this page\s*\n.*\Z", re.S)
STOP_IDS = {"ms--feedback", "article-metadata-footer", "ms--additional-resources", "ms--additional-resources-mobile"}
SKIP_TAGS = {"script", "style", "svg", "button", "nav", "aside", "noscript", "form", "select"}


class _Article(HTMLParser):
    """Extracts the article of a Learn page (from its title to the feedback footer) as simple Markdown, and its links."""

    def __init__(self, base: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base, self.active, self.done, self.skip = base, False, False, 0
        self.out: list[str] = []
        self.links: list[str] = []
        self.title = ""
        self._heading: str | None = None
        self._pre = False

    def handle_starttag(self, tag, attrs):
        if self.done:
            return
        values = dict(attrs)
        if self.active and values.get("id") in STOP_IDS:
            self.done = True
            return
        if tag == "h1" and not self.active:
            self.active = True
        if not self.active:
            return
        if tag in SKIP_TAGS:
            self.skip += 1
            return
        if self.skip:
            return
        if tag in ("h1", "h2", "h3", "h4"):
            self.out.append("\n\n" + "#" * int(tag[1]) + " ")
            self._heading = tag
        elif tag in ("p", "div", "tr", "br", "ul", "ol", "table"):
            self.out.append("\n")
        elif tag == "li":
            self.out.append("\n- ")
        elif tag == "pre":
            self.out.append("\n\n```\n")
            self._pre = True
        elif tag == "code" and not self._pre:
            self.out.append("`")
        elif tag == "a" and values.get("href"):
            self.links.append(urldefrag(urljoin(self.base, values["href"]))[0].split("?")[0])

    def handle_endtag(self, tag):
        if self.done or not self.active:
            return
        if tag in SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag in ("h1", "h2", "h3", "h4"):
            self.out.append("\n")
            self._heading = None
        elif tag == "pre":
            self.out.append("\n```\n")
            self._pre = False
        elif tag == "code" and not self._pre:
            self.out.append("`")
        elif tag in ("p", "tr"):
            self.out.append("\n")

    def handle_data(self, data):
        if self.done or not self.active or self.skip:
            return
        if not self._pre:
            data = re.sub(r"\s+", " ", data)
        if self._heading == "h1":
            self.title += data
        self.out.append(data)

    def text(self) -> str:
        text = "".join(self.out)
        text = re.sub(r"[ \t]+\n", "\n", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()


def parse(html: str, url: str) -> tuple[str, str, list[str]]:
    """(title, markdown text, links) of a Learn page."""
    article = _Article(url)
    article.feed(html)
    text = article.text()
    title = article.title.strip()
    if PROMETHEUS.match(url):
        text = PROMETHEUS_FOOTER.sub("", text).strip()[:MAX_CHARS]  # the page footer (licence and trademark notices) is not documentation
        title = f"Prometheus docs: {title}"
    return title, text, article.links


def _get(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 prometheus-case-guide"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310 - fixed https Microsoft Learn URLs
        return response.read().decode("utf-8", "replace")


def sync(log=print) -> dict:
    """Downloads the seed pages and the pages they link to (within the allowed areas) and rebuilds the cache."""
    seeds = [d["url"] for d in _english_playbook()["public_docs"].values() if ALLOWED.match(d["url"]) or PROMETHEUS.match(d["url"])] + EXTRA_SEEDS
    queue = [(urldefrag(url)[0], 0) for url in dict.fromkeys(seeds)]
    seen: set[str] = set()
    titles: set[str] = set()
    pages: list[dict] = []
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    while queue and len(pages) < MAX_PAGES:
        url, depth = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        try:
            title, text, links = parse(_get(url), url)
        except Exception as error:  # noqa: BLE001 - one unreachable page must not stop the sync
            log(f"skipped {url}: {error}")
            continue
        if len(text) < 400 or title in titles:  # an old address that redirects to a page already cached
            continue
        titles.add(title)
        slug = re.sub(r"[^a-z0-9]+", "-", ("prometheus-io-" + url.split("/docs/", 1)[-1] if PROMETHEUS.match(url) else url.split("/azure/", 1)[-1]).lower()).strip("-")[:90]
        (CACHE_DIR / f"{slug}.md").write_text(text, encoding="utf-8")
        pages.append({"title": title or slug, "url": url, "file": f"{slug}.md", "chars": len(text)})
        if depth == 0 and not PROMETHEUS.match(url):
            queue.extend((link, 1) for link in links if ALLOWED.match(link) and "/media/" not in link and link not in seen)
        time.sleep(0.05)
    keep = {page["file"] for page in pages}
    for stale in CACHE_DIR.glob("*.md"):
        if stale.name not in keep:
            stale.unlink()
    INDEX_FILE.write_text(json.dumps({"syncedAt": time.time(), "pages": pages}, indent=2), encoding="utf-8")
    log(f"cached {len(pages)} public documentation pages")
    return {"pages": len(pages)}


def load_index() -> list[dict]:
    if not INDEX_FILE.exists():
        return []
    return json.loads(INDEX_FILE.read_text(encoding="utf-8")).get("pages", [])


def read_page(entry: dict) -> str:
    file = CACHE_DIR / entry["file"]
    return file.read_text(encoding="utf-8") if file.exists() else ""


def status() -> dict:
    return {"pages": len(load_index()), "syncedAt": INDEX_FILE.stat().st_mtime if INDEX_FILE.exists() else None}


def ensure_async() -> None:
    """Refreshes the cache in the background when it is missing or old, so the research step has public documentation to search."""
    if os.environ.get("PROMETHEUS_GUIDE_DOCS_SYNC", "").strip().lower() == "off":
        return
    if INDEX_FILE.exists() and time.time() - INDEX_FILE.stat().st_mtime < MAX_AGE_DAYS * 86400:
        return

    def work() -> None:
        try:
            sync(log=lambda *_: None)
        except Exception:  # noqa: BLE001 - offline or blocked: the research step works with what is cached
            pass

    threading.Thread(target=work, daemon=True, name="docs-sync").start()
