"""Reads a support case (title, description, notes and emails) from the SupportIQ MCP server, given the case number.

The server is configured in ``config/supportiq.json`` (git-ignored; see ``config/supportiq.example.json``): a local process
(stdio) or an HTTP endpoint (streamable HTTP or the older SSE transport). The server handles its own authentication.
Only the case title, description and notes are read; nothing else from the case is kept.
"""
from __future__ import annotations

import html
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_FILE = Path(__file__).resolve().parent.parent / "config" / "supportiq.json"
CASE_NUMBER = re.compile(r"(?<!\d)(\d{15,16})(?!\d)")
TIMEOUT = 40
PROTOCOL = "2025-06-18"
MAX_TEXT = 6000

TITLE_KEYS = ("title", "subject", "casetitle", "name")
DESCRIPTION_KEYS = ("description", "problemdescription", "issuedescription", "problem", "details", "summary")
NOTE_KEYS = ("notes", "casenotes", "communications", "emails", "timeline", "activities", "history", "interactions")
NOTE_TEXT_KEYS = ("body", "text", "content", "message", "note", "description", "summary", "subject")


class SupportIQError(Exception):
    """The case could not be read; the message is safe to show to the engineer."""


@dataclass
class CaseInfo:
    number: str
    title: str = ""
    description: str = ""
    notes: list[str] = field(default_factory=list)

    def text(self) -> str:
        parts = [p for p in (self.title, self.description, *self.notes) if p]
        return "\n".join(parts)[:MAX_TEXT]


def find_case_number(text: str) -> str | None:
    """A 15 or 16 digit support case number in a short message (not in a long pasted report or log)."""
    if len(text) > 300:
        return None
    match = CASE_NUMBER.search(text)
    return match.group(1) if match else None


def is_configured() -> bool:
    try:
        return load_config() is not None
    except SupportIQError:
        return False


def load_config() -> dict | None:
    path = Path(os.environ.get("SUPPORTIQ_CONFIG") or CONFIG_FILE)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SupportIQError(f"The SupportIQ configuration could not be read: {error}") from error


def _expand(value):
    """Replaces ${NAME} with environment variables so tokens never have to be written in the file."""
    if isinstance(value, str):
        return re.sub(r"\$\{(\w+)\}", lambda m: os.environ.get(m.group(1), ""), value)
    if isinstance(value, list):
        return [_expand(v) for v in value]
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    return value


# ---------------------------------------------------------------------------------------------- transports
class _Stdio:
    def __init__(self, config: dict) -> None:
        command = shutil.which(config["command"]) or config["command"]
        env = {**os.environ, **_expand(config.get("env", {}))}
        try:
            self.process = subprocess.Popen([command, *_expand(config.get("args", []))], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL, env=env, text=True, encoding="utf-8", bufsize=1)
        except OSError as error:
            raise SupportIQError(f"The SupportIQ server could not be started ({error}).") from error
        self.lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def send(self, message: dict) -> None:
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def receive(self, request_id: int) -> dict:
        while True:
            try:
                line = self.lines.get(timeout=TIMEOUT)
            except queue.Empty:
                raise SupportIQError("The SupportIQ server did not answer in time.") from None
            if line is None:
                raise SupportIQError("The SupportIQ server stopped unexpectedly.")
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if message.get("id") == request_id:
                return message

    def close(self) -> None:
        try:
            self.process.stdin.close()
            self.process.terminate()
            self.process.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass
        finally:
            self.process.stdout.close()


class _Http:
    """Streamable HTTP transport: JSON-RPC over POST; the answer is JSON or a short event stream."""

    def __init__(self, config: dict) -> None:
        self.url = _expand(config["url"])
        self.headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **_expand(config.get("headers", {}))}
        self.session = ""

    def _post(self, message: dict):
        headers = dict(self.headers)
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        request = urllib.request.Request(self.url, data=json.dumps(message).encode("utf-8"), headers=headers, method="POST")
        try:
            return urllib.request.urlopen(request, timeout=TIMEOUT)
        except OSError as error:
            raise SupportIQError(f"The SupportIQ server could not be reached ({error}).") from error

    def send(self, message: dict) -> None:
        with self._post(message) as response:
            self.session = response.headers.get("Mcp-Session-Id") or self.session
            response.read()

    def request(self, message: dict) -> dict:
        with self._post(message) as response:
            self.session = response.headers.get("Mcp-Session-Id") or self.session
            body = response.read().decode("utf-8", "replace")
            if "text/event-stream" in (response.headers.get("Content-Type") or ""):
                for line in body.splitlines():
                    if line.startswith("data:"):
                        try:
                            data = json.loads(line[5:].strip())
                        except ValueError:
                            continue
                        if data.get("id") == message["id"]:
                            return data
                raise SupportIQError("The SupportIQ server sent no answer.")
            return json.loads(body)

    def close(self) -> None:
        pass


class _Sse:
    """Older SSE transport: answers arrive on a long-lived event stream, requests are POSTed to the announced endpoint."""

    def __init__(self, config: dict) -> None:
        self.base = _expand(config["url"])
        self.headers = {"Accept": "text/event-stream", **_expand(config.get("headers", {}))}
        self.messages: queue.Queue = queue.Queue()
        self.endpoint: queue.Queue = queue.Queue()
        threading.Thread(target=self._stream, daemon=True).start()
        try:
            self.post_url = urllib.parse.urljoin(self.base, self.endpoint.get(timeout=TIMEOUT))
        except queue.Empty:
            raise SupportIQError("The SupportIQ server did not announce its endpoint.") from None

    def _stream(self) -> None:
        try:
            response = urllib.request.urlopen(urllib.request.Request(self.base, headers=self.headers), timeout=TIMEOUT * 10)
            event = ""
            for raw in response:
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data = line[5:].strip()
                    if event == "endpoint":
                        self.endpoint.put(data)
                    else:
                        try:
                            self.messages.put(json.loads(data))
                        except ValueError:
                            pass
        except OSError:
            self.messages.put(None)

    def send(self, message: dict) -> None:
        request = urllib.request.Request(self.post_url, data=json.dumps(message).encode("utf-8"), headers={"Content-Type": "application/json", **self.headers}, method="POST")
        try:
            urllib.request.urlopen(request, timeout=TIMEOUT).read()
        except OSError as error:
            raise SupportIQError(f"The SupportIQ server could not be reached ({error}).") from error

    def receive(self, request_id: int) -> dict:
        while True:
            try:
                message = self.messages.get(timeout=TIMEOUT)
            except queue.Empty:
                raise SupportIQError("The SupportIQ server did not answer in time.") from None
            if message is None:
                raise SupportIQError("The SupportIQ connection closed.")
            if message.get("id") == request_id:
                return message

    def close(self) -> None:
        pass


class _Client:
    def __init__(self, config: dict) -> None:
        kind = (config.get("transport") or ("stdio" if config.get("command") else "http")).lower()
        if kind == "stdio":
            self.transport = _Stdio(config)
        elif kind == "sse":
            self.transport = _Sse(config)
        elif kind in ("http", "streamable-http"):
            self.transport = _Http(config)
        else:
            raise SupportIQError(f"Unknown SupportIQ transport: {kind}")
        self.counter = 0
        self.rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "prometheus-case-guide", "version": "1.0"}})
        self.transport.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def rpc(self, method: str, params: dict) -> dict:
        self.counter += 1
        message = {"jsonrpc": "2.0", "id": self.counter, "method": method, "params": params}
        if isinstance(self.transport, _Http):
            answer = self.transport.request(message)
        else:
            self.transport.send(message)
            answer = self.transport.receive(self.counter)
        if "error" in answer:
            raise SupportIQError(f"SupportIQ returned an error: {answer['error'].get('message', answer['error'])}")
        return answer.get("result", {})

    def tools(self) -> list[dict]:
        return self.rpc("tools/list", {}).get("tools", [])

    def call(self, name: str, arguments: dict) -> dict:
        return self.rpc("tools/call", {"name": name, "arguments": arguments})

    def close(self) -> None:
        self.transport.close()


# ---------------------------------------------------------------------------------------------- reading the case
def _pick_tool(tools: list[dict], config: dict) -> dict:
    if config.get("tool"):
        found = next((t for t in tools if t["name"] == config["tool"]), None)
        if found:
            return found
        raise SupportIQError(f"The SupportIQ tool '{config['tool']}' does not exist. Available: {', '.join(t['name'] for t in tools)}")
    scored = sorted(((0 if re.search(r"get.*case|case.*(detail|get|read|lookup|info)", t["name"], re.I) else 1 if "case" in t["name"].lower() else 2, t) for t in tools),
                    key=lambda item: item[0])
    if not scored or scored[0][0] == 2:
        raise SupportIQError(f"No case tool was found in SupportIQ. Set \"tool\" in the configuration. Available: {', '.join(t['name'] for t in tools)}")
    return scored[0][1]


def _argument_name(tool: dict, config: dict) -> str:
    if config.get("caseArgument"):
        return config["caseArgument"]
    schema = tool.get("inputSchema") or {}
    properties = list(schema.get("properties", {}))
    required = [p for p in schema.get("required", []) if p in properties]
    for name in required + properties:
        if re.search(r"case|number|id", name, re.I):
            return name
    return (required + properties or ["caseNumber"])[0]


def _strip(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text))).strip()


def _find(data, keys: tuple[str, ...], depth: int = 3):
    if isinstance(data, dict):
        lowered = {re.sub(r"[^a-z]", "", k.lower()): v for k, v in data.items()}
        for key in keys:
            if lowered.get(key) not in (None, "", [], {}):
                return lowered[key]
        if depth:
            for value in data.values():
                found = _find(value, keys, depth - 1)
                if found not in (None, "", [], {}):
                    return found
    elif isinstance(data, list) and depth:
        for value in data[:3]:
            found = _find(value, keys, depth - 1)
            if found not in (None, "", [], {}):
                return found
    return None


def _note_text(item) -> str:
    if isinstance(item, str):
        return _strip(item)
    if isinstance(item, dict):
        text = _find(item, NOTE_TEXT_KEYS, 1)
        who = _find(item, ("author", "from", "createdby", "sender"), 1)
        when = _find(item, ("date", "createdon", "timestamp", "sent", "created"), 1)
        prefix = " ".join(str(v) for v in (when, who if isinstance(who, str) else None) if v)
        body = _strip(str(text)) if text else ""
        return f"{prefix}: {body}".strip(": ") if body else ""
    return ""


def parse_case(number: str, result: dict, config: dict | None = None) -> CaseInfo:
    custom = (config or {}).get("fields", {})
    text = "\n".join(block.get("text", "") for block in result.get("content", []) if block.get("type") == "text")
    data = result.get("structuredContent")
    if data is None:
        try:
            data = json.loads(text)
        except ValueError:
            data = None
    if result.get("isError"):
        raise SupportIQError(f"SupportIQ could not return case {number}: {_strip(text)[:200]}")
    if data is None:
        return CaseInfo(number, description=_strip(text)[:MAX_TEXT])
    title = _find(data, tuple(k.lower() for k in custom.get("title", ())) + TITLE_KEYS)
    description = _find(data, tuple(k.lower() for k in custom.get("description", ())) + DESCRIPTION_KEYS)
    notes = _find(data, tuple(k.lower() for k in custom.get("notes", ())) + NOTE_KEYS)
    items = notes if isinstance(notes, list) else [notes] if notes else []
    lines = [line for line in (_note_text(item)[:800] for item in items[:20]) if line]
    return CaseInfo(number, _strip(str(title or "")), _strip(str(description or "")), lines)


def fetch_case(number: str) -> CaseInfo:
    config = load_config()
    if not config:
        raise SupportIQError("SupportIQ is not configured. Copy config/supportiq.example.json to config/supportiq.json and fill it in (see the README).")
    client = _Client(config)
    try:
        tool = _pick_tool(client.tools(), config)
        arguments = {**config.get("arguments", {}), _argument_name(tool, config): number}
        return parse_case(number, client.call(tool["name"], arguments), config)
    finally:
        client.close()


if __name__ == "__main__":
    configuration = load_config()
    if not configuration:
        sys.exit("No configuration found: copy config/supportiq.example.json to config/supportiq.json first.")
    if "--list-tools" in sys.argv:
        session = _Client(configuration)
        try:
            for item in session.tools():
                print(item["name"], "-", (item.get("description") or "")[:100], "| arguments:", list((item.get("inputSchema") or {}).get("properties", {})))
        finally:
            session.close()
    if "--case" in sys.argv:
        info = fetch_case(sys.argv[sys.argv.index("--case") + 1])
        print("Title:", info.title, "\nDescription:", info.description[:500], "\nNotes:", len(info.notes))
        for note in info.notes[:5]:
            print(" -", note[:160])
