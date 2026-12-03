"""Read-only access to the internal Azure Monitor support wiki (Azure DevOps).

The wiki is read with the signed-in user's own identity (Azure CLI token for Azure DevOps). Pages are cached
locally under knowledge/wiki_cache (git-ignored, because the content is internal) and searched offline.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ORGANIZATION = "supportability"
PROJECT = "AzureMonitor"
WIKI_ID = "bebfc12e-d2ce-4ed1-8a64-d64c20264fd2"
WIKI_NAME = "AzureMonitor.wiki"
ROOT_PATH = "/Insights, Workbooks and Managed Products/Managed Prometheus"
AZURE_DEVOPS_RESOURCE = "499b84ac-1321-427f-aa17-267ca6975798"
CORP_TENANT = "72f988bf-86f1-41af-91ab-2d7cd011db47"
API = f"https://{ORGANIZATION}.visualstudio.com/{PROJECT}/_apis/wiki/wikis/{WIKI_ID}"

PROJECT_DIR = Path(__file__).resolve().parent.parent
CACHE_DIR = PROJECT_DIR / "knowledge" / "wiki_cache"
INDEX_FILE = CACHE_DIR / "index.json"
KNOWN_ISSUES_FILE = CACHE_DIR / "known_issues.json"


class WikiError(RuntimeError):
    pass


def page_url(path: str, page_id: int | None = None) -> str:
    base = f"https://dev.azure.com/Supportability/{PROJECT}/_wiki/wikis/{WIKI_NAME}"
    if page_id:
        return f"{base}/{page_id}/{urllib.parse.quote(path.rsplit('/', 1)[-1].replace(' ', '-'))}"
    return f"{base}?pagePath={urllib.parse.quote(path, safe='')}"


def _az_token(tenant: str | None) -> str:
    command = ["az", "account", "get-access-token", "--resource", AZURE_DEVOPS_RESOURCE, "--query", "accessToken", "-o", "tsv"]
    if tenant:
        command[3:3] = ["--tenant", tenant]
    result = subprocess.run(command, capture_output=True, text=True, shell=(os.name == "nt"), timeout=120)
    if result.returncode != 0 or not result.stdout.strip():
        raise WikiError(f"Could not get an Azure DevOps token from Azure CLI: {result.stderr.strip()[:300]}")
    return result.stdout.strip()


def _get_json(url: str, token: str) -> dict:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=120) as response:
        if "json" not in response.headers.get("Content-Type", ""):
            raise WikiError("The wiki returned a sign-in page instead of data (identity not accepted).")
        return json.loads(response.read().decode("utf-8"))


def connect() -> str:
    """Return a token the wiki accepts: the default Azure CLI identity first, then the corporate tenant."""
    last_error: Exception | None = None
    for tenant in (None, CORP_TENANT):
        try:
            token = _az_token(tenant)
            _get_json(f"{API.rsplit('/wikis/', 1)[0]}/wikis?api-version=7.1", token)
            return token
        except Exception as error:  # noqa: BLE001 - try the next identity
            last_error = error
    raise WikiError(f"Wiki access failed with the available Azure CLI identities: {last_error}")


def _walk(node: dict, found: list[str]) -> None:
    found.append(node["path"])
    for child in node.get("subPages", []) or []:
        _walk(child, found)


def sync(root_path: str = ROOT_PATH, log=print) -> dict:
    token = connect()
    tree = _get_json(f"{API}/pages?path={urllib.parse.quote(root_path, safe='')}&recursionLevel=full&api-version=7.1", token)
    paths: list[str] = []
    _walk(tree, paths)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    for stale in CACHE_DIR.glob("*.md"):
        stale.unlink()
    pages = []
    for path in paths:
        try:
            page = _get_json(f"{API}/pages?path={urllib.parse.quote(path, safe='')}&includeContent=true&api-version=7.1", token)
        except Exception as error:  # noqa: BLE001
            log(f"skip {path}: {error}")
            continue
        content = page.get("content", "") or ""
        slug = re.sub(r"[^A-Za-z0-9]+", "-", path.replace(root_path, "").strip("/")).strip("-").lower() or "managed-prometheus"
        slug = f"{slug[:60].strip('-')}-{hashlib.sha1(path.encode()).hexdigest()[:6]}"
        (CACHE_DIR / f"{slug}.md").write_text(content, encoding="utf-8")
        pages.append({"title": path.rsplit("/", 1)[-1], "path": path, "id": page.get("id"), "file": f"{slug}.md",
                      "url": page_url(path, page.get("id")), "chars": len(content)})
        log(f"cached {path} ({len(content)} chars)")
    INDEX_FILE.write_text(json.dumps({"root": root_path, "pages": pages}, indent=2), encoding="utf-8")
    known = sync_known_issues(token, log)
    return {"pages": len(pages), "knownIssues": known}


def _strip_html(value: str) -> str:
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h\d>", "\n", value or "")
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\n{3,}", "\n\n", html.unescape(text)).strip()


def sync_known_issues(token: str, log=print) -> int:
    """Cache the Known Issues work items that the wiki page lists through an Azure DevOps query."""
    page = (CACHE_DIR / next((p["file"] for p in load_index() if p["title"] == "Known Issues and Errors"), "")).read_text(encoding="utf-8") \
        if any(p["title"] == "Known Issues and Errors" for p in load_index()) else ""
    match = re.search(r"query-table\s+([0-9a-f-]{36})", page)
    if not match:
        return 0
    base = f"https://{ORGANIZATION}.visualstudio.com/{PROJECT}/_apis/wit"
    query = _get_json(f"{base}/wiql/{match.group(1)}?api-version=7.1", token)
    ids = [str(item["id"]) for item in query.get("workItems", [])]
    issues = []
    fields = "System.Id,System.Title,System.State,System.Description,System.Tags"
    for start in range(0, len(ids), 20):
        batch = _get_json(f"{base}/workitems?ids={','.join(ids[start:start + 20])}&fields={fields}&api-version=7.1", token)
        for item in batch.get("value", []):
            f = item["fields"]
            if f.get("System.State") == "Removed":
                continue
            issues.append({"id": item["id"], "title": f.get("System.Title", ""), "state": f.get("System.State", ""),
                           "tags": f.get("System.Tags", ""), "text": _strip_html(f.get("System.Description", "")),
                           "url": f"https://{ORGANIZATION}.visualstudio.com/{PROJECT}/_workitems/edit/{item['id']}"})
    KNOWN_ISSUES_FILE.write_text(json.dumps(issues, indent=2), encoding="utf-8")
    log(f"cached {len(issues)} known issues")
    return len(issues)


def known_issues() -> list[dict]:
    if not KNOWN_ISSUES_FILE.exists():
        return []
    return json.loads(KNOWN_ISSUES_FILE.read_text(encoding="utf-8"))


def cache_status() -> dict:
    index = load_index()
    return {"pages": len(index), "knownIssues": len(known_issues()),
            "syncedAt": INDEX_FILE.stat().st_mtime if INDEX_FILE.exists() else None}


@dataclass
class WikiHit:
    title: str
    url: str
    path: str
    score: float
    excerpt: str


def load_index() -> list[dict]:
    if not INDEX_FILE.exists():
        return []
    return json.loads(INDEX_FILE.read_text(encoding="utf-8")).get("pages", [])


def read_page(entry: dict) -> str:
    file = CACHE_DIR / entry["file"]
    return file.read_text(encoding="utf-8") if file.exists() else ""


def _tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9_\-\.]{3,}", text.lower())]


def search(query: str, limit: int = 5, pages: list[dict] | None = None) -> list[WikiHit]:
    """Keyword search over the cached wiki: title matches weigh more than body matches."""
    entries = pages if pages is not None else load_index()
    terms = set(_tokens(query))
    hits: list[WikiHit] = []
    for entry in entries:
        body = read_page(entry)
        if not body:
            continue
        lowered = body.lower()
        title_terms = set(_tokens(entry["title"]))
        score = 3.0 * len(terms & title_terms) + sum(min(lowered.count(t), 5) for t in terms) * 0.4
        if score <= 0:
            continue
        excerpt = ""
        for term in terms:
            index = lowered.find(term)
            if index >= 0:
                excerpt = re.sub(r"\s+", " ", body[max(0, index - 80): index + 220]).strip()
                break
        hits.append(WikiHit(entry["title"], entry["url"], entry["path"], score, excerpt))
    return sorted(hits, key=lambda h: h.score, reverse=True)[:limit]


if __name__ == "__main__":
    print(sync())
