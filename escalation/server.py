"""Local web server: serves the chat UI and the JSON API used by it."""
from __future__ import annotations

import json
import mimetypes
import os
import re
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import brain, diagrams, i18n, llm, report, wiki
from .conversation import Case, Engine

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
CASE_ID = re.compile(r"^[a-f0-9]{10}$")
MAX_BODY = 2_000_000
MAX_UPLOAD = 100 * 1024 * 1024
MAX_ATTACHED = 200 * 1024 * 1024


class AppState:
    def __init__(self) -> None:
        self.engine = Engine(report_builder=report.build, brain=brain.default())
        self.cases: dict[str, Case] = {}
        self.attached: dict[str, list[tuple[str, bytes]]] = {}  # customer files waiting for the engineer's next message; kept in memory only
        self.lock = threading.Lock()

    def get(self, case_id: str | None) -> tuple[Case, bool]:
        with self.lock:
            if case_id and case_id in self.cases:
                return self.cases[case_id], False
            case = Case()
            self.cases[case.id] = case
            return case, True

    @staticmethod
    def save(case: Case) -> None:
        folder = report.CASES_DIR / case.id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "case.json").write_text(json.dumps(case.to_dict(), indent=2), encoding="utf-8")


def make_handler(state: AppState):
    class Handler(BaseHTTPRequestHandler):
        server_version = "PrometheusCaseGuide/1.0"

        def _json(self, status: int, payload: dict) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _file(self, path: Path, download_name: str | None = None) -> None:
            data = path.read_bytes()
            mime = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", f"{mime}; charset=utf-8" if mime.startswith("text/") or mime.endswith("javascript") else mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")  # the page and its script are revalidated, so an update is never mixed with an old copy
            if download_name:
                self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            if parsed.path in ("/", "/index.html"):
                return self._file(WEB_DIR / "index.html")
            if parsed.path.startswith("/static/"):
                target = (WEB_DIR / parsed.path[len("/static/"):]).resolve()
                if WEB_DIR.resolve() in target.parents and target.is_file():
                    return self._file(target)
                return self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})
            if parsed.path == "/api/diagram":
                case = state.cases.get((query.get("case") or [""])[0])
                if case is None:
                    return self._json(HTTPStatus.NOT_FOUND, {"error": "Unknown case."})
                i18n.set_language(case.language)
                svg = diagrams.render((query.get("name") or [""])[0], case)
                if svg is None:
                    return self._json(HTTPStatus.NOT_FOUND, {"error": "Unknown figure."})
                body = svg.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")  # the figure follows the case, which changes as the engineer adds details
                self.end_headers()
                self.wfile.write(body)
                return
            if parsed.path == "/api/wiki/status":
                return self._json(HTTPStatus.OK, wiki.cache_status())
            if parsed.path == "/api/ai/status":
                return self._json(HTTPStatus.OK, {**llm.status(), "enabled": state.engine.brain is not None})
            if parsed.path == "/api/report":
                case_id = (query.get("case") or [""])[0]
                fmt = (query.get("format") or ["html"])[0]
                if not CASE_ID.match(case_id) or fmt not in ("html", "md"):
                    return self._json(HTTPStatus.BAD_REQUEST, {"error": "Invalid report request."})
                file = report.CASES_DIR / case_id / f"technical-report.{fmt}"
                if not file.exists():
                    return self._json(HTTPStatus.NOT_FOUND, {"error": "Generate the report first."})
                return self._file(file, f"technical-report-{case_id}.md" if fmt == "md" else None)
            if parsed.path == "/api/case":
                case_id = (query.get("case") or [""])[0]
                case = state.cases.get(case_id)
                if case is None:
                    return self._json(HTTPStatus.NOT_FOUND, {"error": "Unknown case."})
                with state.lock:
                    state.attached.pop(case_id, None)  # the page was reloaded: files attached earlier are no longer shown, so they are not analyzed
                return self._json(HTTPStatus.OK, {"caseId": case.id, "stage": case.stage, "transcript": case.transcript, "summary": state.engine.summary(case)})
            return self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})

        def _read_json(self) -> dict | None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length > MAX_BODY:
                    return None
                return json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            except (ValueError, json.JSONDecodeError):
                return None

        def _read_body(self, limit: int) -> bytes | None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return None
            if length <= 0 or length > limit:
                return None
            return self.rfile.read(length)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/api/upload":
                query = parse_qs(parsed.query)
                case_id = (query.get("case") or [""])[0]
                name = re.sub(r"[^\w.\- ]", "_", Path((query.get("name") or ["evidence"])[0]).name)[:120] or "evidence"
                if not CASE_ID.match(case_id) or case_id not in state.cases:
                    return self._json(HTTPStatus.BAD_REQUEST, {"error": "Invalid or unknown case."})
                data = self._read_body(MAX_UPLOAD)
                if data is None:
                    return self._json(HTTPStatus.BAD_REQUEST, {"error": "The upload is empty or larger than 100 MB."})
                with state.lock:
                    waiting = state.attached.setdefault(case_id, [])
                    if sum(len(item) for _name, item in waiting) + len(data) > MAX_ATTACHED:
                        return self._json(HTTPStatus.BAD_REQUEST, {"error": "The attached files are larger than 200 MB together."})
                    waiting[:] = [item for item in waiting if item[0] != name] + [(name, data)]
                    names = [item[0] for item in waiting]
                # The file is only attached: it is analyzed with the engineer's next message.
                return self._json(HTTPStatus.OK, {"caseId": case_id, "attached": names})
            if parsed.path == "/api/upload/remove":
                query = parse_qs(parsed.query)
                case_id = (query.get("case") or [""])[0]
                name = re.sub(r"[^\w.\- ]", "_", Path((query.get("name") or [""])[0]).name)[:120]
                if not CASE_ID.match(case_id):
                    return self._json(HTTPStatus.BAD_REQUEST, {"error": "Invalid case id."})
                with state.lock:
                    waiting = [item for item in state.attached.get(case_id, []) if item[0] != name]
                    state.attached[case_id] = waiting
                return self._json(HTTPStatus.OK, {"caseId": case_id, "attached": [item[0] for item in waiting]})
            payload = self._read_json()
            if payload is None:
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "Invalid or too large JSON body."})
            if parsed.path == "/api/research":
                case_id = str(payload.get("caseId", ""))
                if not CASE_ID.match(case_id) or case_id not in state.cases:
                    return self._json(HTTPStatus.BAD_REQUEST, {"error": "Invalid or unknown case."})
                case = state.cases[case_id]
                if not case.research_pending:
                    return self._json(HTTPStatus.OK, {"caseId": case.id, "messages": []})
                case.research_pending = False  # the model call can take a while; it must not hold the lock
                messages = state.engine.research(case)
                with state.lock:
                    state.save(case)
                return self._json(HTTPStatus.OK, {"caseId": case.id, "messages": messages, "summary": state.engine.summary(case)})
            if parsed.path == "/api/chat":
                case_id = payload.get("caseId")
                if case_id is not None and not CASE_ID.match(str(case_id)):
                    return self._json(HTTPStatus.BAD_REQUEST, {"error": "Invalid case id."})
                case, created = state.get(case_id)
                with state.lock:
                    files = state.attached.pop(case.id, []) if not payload.get("action") else []
                    if files and not created:
                        messages = state.engine.reply(case, str(payload.get("message", "")), str(payload.get("action", "")), files)
                    elif created or (not case.transcript and not payload.get("message") and not payload.get("action")):
                        messages = state.engine.start(case)
                    else:
                        messages = state.engine.reply(case, str(payload.get("message", "")), str(payload.get("action", "")))
                    state.save(case)
                return self._json(HTTPStatus.OK, {"caseId": case.id, "stage": case.stage, "messages": messages, "summary": state.engine.summary(case), "research": case.research_pending})
            if parsed.path == "/api/ai/model":
                if not llm.available() or not llm.select(str(payload.get("model", ""))):
                    return self._json(HTTPStatus.BAD_REQUEST, {"error": "That model is not available."})
                with state.lock:
                    state.engine.brain = brain.default()
                return self._json(HTTPStatus.OK, {**llm.status(), "enabled": state.engine.brain is not None})
            if parsed.path == "/api/wiki/sync":
                try:
                    return self._json(HTTPStatus.OK, wiki.sync(log=lambda *_: None))
                except Exception as error:  # noqa: BLE001 - report the reason to the UI
                    return self._json(HTTPStatus.BAD_GATEWAY, {"error": f"Wiki sync failed: {error}"})
            return self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})

        def log_message(self, format: str, *args) -> None:  # noqa: A003
            return

    return Handler


class _Server(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second copy bind the same port while the first one is still running, and the old copy
    # (with old code) keeps answering. Without it a second start fails with a clear error instead.
    allow_reuse_address = os.name != "nt"


def serve(host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    server = _Server((host, port), make_handler(AppState()))
    return server
