import json
import os
import queue
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from escalation import i18n, report, supportiq
from escalation.conversation import Case, Engine

sys.path.insert(0, str(Path(__file__).parent))
import fake_supportiq_mcp as fake  # noqa: E402

NUMBER = fake.CASE["caseNumber"]


class _Env:
    def __init__(self, config: dict) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.file = self.dir / "supportiq.json"
        self.file.write_text(json.dumps(config), encoding="utf-8")

    def __enter__(self):
        os.environ["SUPPORTIQ_CONFIG"] = str(self.file)
        return self

    def __exit__(self, *exc):
        os.environ.pop("SUPPORTIQ_CONFIG", None)
        shutil.rmtree(self.dir, ignore_errors=True)


STDIO = {"transport": "stdio", "command": sys.executable, "args": [str(Path(__file__).parent / "fake_supportiq_mcp.py")]}


class ParsingTests(unittest.TestCase):
    def test_case_number_is_found_only_in_short_messages(self):
        self.assertEqual(supportiq.find_case_number(f"case {NUMBER}"), NUMBER)
        self.assertEqual(supportiq.find_case_number(NUMBER), NUMBER)
        self.assertIsNone(supportiq.find_case_number("subscription 00000000-1111-2222-3333-444444444444"))
        self.assertIsNone(supportiq.find_case_number(f"{NUMBER} " + "log line " * 60))

    def test_parse_nested_json_html_and_notes(self):
        result = {"content": [{"type": "text", "text": json.dumps({"case": fake.CASE})}]}
        info = supportiq.parse_case(NUMBER, result)
        self.assertEqual(info.title, "Missing custom Prometheus metrics on AKS")
        self.assertNotIn("<p>", info.description)
        self.assertEqual(len(info.notes), 2)
        self.assertIn("2026-11-30 Customer", info.notes[0])

    def test_plain_text_becomes_the_description(self):
        info = supportiq.parse_case(NUMBER, {"content": [{"type": "text", "text": "Customer reports no metrics"}]})
        self.assertEqual(info.description, "Customer reports no metrics")


class TransportTests(unittest.TestCase):
    def test_stdio_server(self):
        with _Env(STDIO):
            info = supportiq.fetch_case(NUMBER)
            self.assertIn("redis", info.text())
            with self.assertRaises(supportiq.SupportIQError):
                supportiq.fetch_case("2412010040009999")

    def test_missing_configuration(self):
        with _Env(STDIO):
            os.environ["SUPPORTIQ_CONFIG"] = str(Path(tempfile.gettempdir()) / "does-not-exist.json")
            with self.assertRaises(supportiq.SupportIQError):
                supportiq.fetch_case(NUMBER)

    def test_streamable_http_server(self):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                answer = fake.handle(message)
                if answer is None:
                    self.send_response(202)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if message["method"] == "tools/call":
                    body = ("event: message\ndata: " + json.dumps(answer) + "\n\n").encode()
                    kind = "text/event-stream"
                else:
                    body, kind = json.dumps(answer).encode(), "application/json"
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Mcp-Session-Id", "abc")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with _Env({"transport": "http", "url": f"http://127.0.0.1:{server.server_address[1]}/mcp"}):
                self.assertIn("redis", supportiq.fetch_case(NUMBER).text())
        finally:
            server.shutdown()
            server.server_close()

    def test_sse_server(self):
        outbox: queue.Queue = queue.Queue()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b"event: endpoint\ndata: /messages\n\n")
                self.wfile.flush()
                while True:
                    answer = outbox.get()
                    if answer is None:
                        return
                    self.wfile.write(("event: message\ndata: " + json.dumps(answer) + "\n\n").encode())
                    self.wfile.flush()

            def do_POST(self):  # noqa: N802
                answer = fake.handle(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                if answer is not None:
                    outbox.put(answer)
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with _Env({"transport": "sse", "url": f"http://127.0.0.1:{server.server_address[1]}/sse"}):
                self.assertIn("redis", supportiq.fetch_case(NUMBER).text())
        finally:
            outbox.put(None)
            server.shutdown()
            server.server_close()


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.original = report.CASES_DIR
        report.CASES_DIR = self.tmp
        self.engine = Engine(report_builder=report.build)
        self.case = Case()

    def tearDown(self):
        i18n.set_language("en")
        report.CASES_DIR = self.original
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_case_number_fills_in_the_case_from_supportiq(self):
        with _Env(STDIO):
            out = self.engine.start(self.case)
            self.assertIn("SupportIQ", "\n".join(m["text"] for m in out))
            out = self.engine.reply(self.case, f"case {NUMBER}")
            text = "\n".join(m["text"] for m in out)
            self.assertIn(f"Read case {NUMBER} from SupportIQ", text)
            self.assertIn("2 notes and emails", text)
            self.assertEqual(self.case.suggested, "custom")
            self.assertEqual(self.case.facts["case_number"], NUMBER)
            self.assertEqual(self.case.facts["platform"], "aks")
            self.assertTrue(self.case.facts["aks_id"].endswith("managedClusters/aks-demo"))
            self.assertEqual(self.engine.summary(self.case)["caseNumber"], NUMBER)
            self.engine.reply(self.case, action="confirm:custom")
            self.engine.reply(self.case, action="done_facts")
            self.engine.reply(self.case, action="report")
            markdown = (self.tmp / self.case.id / "technical-report.md").read_text(encoding="utf-8")
            self.assertIn(f"| Case number | {NUMBER} |", markdown)
            self.assertIn("aks-demo", markdown)

    def test_errors_ask_the_engineer_to_describe_the_issue(self):
        with _Env(STDIO):
            self.engine.start(self.case)
            out = self.engine.reply(self.case, "case 2412010040009999")
            self.assertIn("could not be read from SupportIQ", out[0]["text"])
            self.assertIn("Describe the issue", out[0]["text"])
            self.assertIsNone(self.case.suggested)
            self.assertIsNone(self.case.facts["case_number"])

    def test_not_configured_is_explained_and_not_advertised(self):
        os.environ["SUPPORTIQ_CONFIG"] = str(Path(tempfile.gettempdir()) / "does-not-exist.json")
        try:
            out = self.engine.start(self.case)
            self.assertNotIn("SupportIQ", "\n".join(m["text"] for m in out))
            out = self.engine.reply(self.case, f"case {NUMBER}")
            self.assertIn("SupportIQ is not configured", out[0]["text"])
        finally:
            os.environ.pop("SUPPORTIQ_CONFIG", None)


if __name__ == "__main__":
    unittest.main()
