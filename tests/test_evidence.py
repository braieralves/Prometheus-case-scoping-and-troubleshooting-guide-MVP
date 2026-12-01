import io
import json
import shutil
import tarfile
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from urllib.request import Request, urlopen

from escalation import evidence, report, server
from escalation.conversation import Case, Engine

POD = "ama-metrics-5c6d7f8b9-abcde"
FILES = {
    "debugLogs/mdsd_err_%s.log" % POD: "2026-12-01 10:00:00 Response Code: 403 InvalidAccess token=abc123SECRET value\n2026-12-01 10:01:00 ok\n" * 2,
    "debugLogs/%s_addontokenadapter.log" % POD: "time=1 level=info msg=started\nImdsAuthClient failed: 401 Unauthorized\n",
    "debugLogs/%s_promcollector.log" % POD: "ts=1 msg=\"Scrape failed\" target=http://10.0.0.5:8080/metrics err=\"dial tcp 10.0.0.5:8080: connect: connection refused\"\n",
    "debugLogs/nested/MetricsExtensionConsoleDebugLog_%s.log" % POD: "ThrottlingException: ingestion limit exceeded 429 Too Many Requests\n",
    "TroubleshootDump.txt": "ClusterResourceId: '/subscriptions/x/resourceGroups/rg/providers/Microsoft.ContainerService/managedClusters/aks1'\nNo entries with Microsoft-PrometheusMetrics found in the Data Collection Rule\n",
    "cluster/pods.txt": "NAME READY STATUS RESTARTS\n%s   1/2   CrashLoopBackOff   9   2d\nama-metrics-node-xx   2/2   Running   0   2d\n" % POD,
    "cluster/describe.txt": "Last State: Terminated\n  Reason: OOMKilled\n  Exit Code: 137\n",
    "config/ama-metrics-settings-configmap.yaml": "default-scrape-settings-enabled: |-\n  kubelet = true\n  nodeexporter = false\nminimal-ingestion-profile: true\n",
    "azure/dcr.json": json.dumps({"properties": {"dataFlows": [{"streams": ["Microsoft-InsightsMetrics"]}]}}),
    "azure/aks.json": json.dumps({"azureMonitorProfile": {"metrics": {"enabled": False}}}),
    "azure/image.png": b"\x89PNG\r\n\x1a\n\x00\x00\x00binary",
}


def build_zip(files: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


class AnalyzeTests(unittest.TestCase):
    def test_finds_problems_in_folders_subfolders_and_files(self):
        result = evidence.analyze("debugLogs.zip", build_zip(FILES))
        self.assertEqual(result.files, len(FILES))
        self.assertGreaterEqual(result.folders, 4)
        self.assertEqual(result.unreadable, 1)
        self.assertIn("TroubleshootDump.txt", result.key_files)
        found = {(f.hypothesis, f.severity) for f in result.findings}
        for expected in (("ampls", "CRITICAL"), ("auth", "CRITICAL"), ("custom_target", "WARNING"), ("throttling", "CRITICAL"), ("pods", "CRITICAL"),
                         ("settings", "WARNING"), ("dcr", "CRITICAL")):
            self.assertIn(expected, found)
        titles = {f.title for f in result.findings}
        self.assertIn("The DCR has no Prometheus data flow", titles)
        self.assertIn("Managed Prometheus is disabled in the cluster's Azure Monitor profile", titles)
        self.assertIn("No Prometheus DCR is associated with the cluster", titles)
        ampls = next(f for f in result.findings if f.hypothesis == "ampls")
        self.assertTrue(ampls.evidence[0].startswith("debugLogs/mdsd_err_"))
        self.assertNotIn("abc123SECRET", " ".join(ampls.evidence))
        self.assertIn("token=***", " ".join(ampls.evidence))
        self.assertIn("+", ampls.evidence[-1] + "+")
        self.assertEqual(result.findings[0].severity, "CRITICAL")

    def test_tar_gz_and_single_gz(self):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            data = b"Reason: OOMKilled\n"
            info = tarfile.TarInfo("logs/describe.txt")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        result = evidence.analyze("logs.tar.gz", buffer.getvalue())
        self.assertEqual([f.hypothesis for f in result.findings], ["pods"])
        import gzip
        single = evidence.analyze("describe.txt.gz", gzip.compress(b"Back-off restarting failed container\n"))
        self.assertEqual(single.findings[0].title, "A collector pod is in CrashLoopBackOff")

    def test_unsupported_and_oversized_archives_are_rejected(self):
        with self.assertRaises(evidence.EvidenceError):
            evidence.analyze("notes.txt", b"just text")
        original = evidence.MAX_FILES
        evidence.MAX_FILES = 2
        try:
            with self.assertRaises(evidence.EvidenceError):
                evidence.analyze("a.zip", build_zip({"a.txt": "1", "b.txt": "2", "c.txt": "3"}))
        finally:
            evidence.MAX_FILES = original

    def test_nothing_is_written_to_disk_for_unsafe_names(self):
        before = set(Path(tempfile.gettempdir()).glob("evil*"))
        result = evidence.analyze("x.zip", build_zip({"../../evil.txt": "Reason: OOMKilled\n"}))
        self.assertEqual(result.findings[0].hypothesis, "pods")
        self.assertEqual(set(Path(tempfile.gettempdir()).glob("evil*")), before)


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.original = report.CASES_DIR
        report.CASES_DIR = self.tmp
        self.engine = Engine(report_builder=report.build)
        self.case = Case()
        self.engine.start(self.case)

    def tearDown(self):
        report.CASES_DIR = self.original
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_upload_gives_findings_fixes_wiki_and_public_docs(self):
        self.engine.reply(self.case, "No prometheus data at all on the AKS cluster")
        self.engine.reply(self.case, action="confirm:all_default")
        self.engine.reply(self.case, action="done_facts")
        out = self.engine.analyze_archive(self.case, "debugLogs.zip", build_zip(FILES))
        text = "\n".join(m["text"] for m in out)
        self.assertIn("Evidence analyzed: debugLogs.zip", text)
        self.assertIn("Key files found", text)
        self.assertIn("[CRITICAL] Data is refused with 403 InvalidAccess", text)
        self.assertIn("Fix: Check the AMPLS access modes", text)
        self.assertIn("Internal wiki:", text)
        self.assertIn("Public docs:", text)
        self.assertIn("updated order of causes", text)
        self.assertNotIn("abc123SECRET", text)
        self.assertTrue(self.case.findings)
        self.engine.reply(self.case, action="report")
        markdown = (self.tmp / self.case.id / "technical-report.md").read_text(encoding="utf-8")
        self.assertIn("## Evidence reviewed", markdown)
        self.assertNotIn("abc123SECRET", markdown)

    def test_bad_archive_gives_a_message(self):
        out = self.engine.analyze_archive(self.case, "x.zip", b"not an archive")
        self.assertIn("could not be analyzed", out[0]["text"])

    def test_clean_archive_says_so(self):
        out = self.engine.analyze_archive(self.case, "ok.zip", build_zip({"logs/a.log": "all good\n"}))
        self.assertIn("No known problem pattern", out[0]["text"])


class ServerTests(unittest.TestCase):
    def test_upload_endpoint(self):
        tmp = Path(tempfile.mkdtemp())
        original = report.CASES_DIR
        report.CASES_DIR = tmp
        httpd = server.serve(port=0)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            def post(path, data, kind="application/octet-stream"):
                request = Request(f"http://127.0.0.1:{port}{path}", data=data, headers={"Content-Type": kind})
                try:
                    with urlopen(request, timeout=30) as response:
                        return response.status, json.load(response)
                except Exception as error:  # noqa: BLE001
                    return error.code, json.load(error)

            _, first = post("/api/chat", b"{}", "application/json")
            case_id = first["caseId"]
            status, answer = post(f"/api/upload?case={case_id}&name=debugLogs.zip", build_zip(FILES))
            self.assertEqual(status, 200)
            self.assertIn("Evidence analyzed", answer["messages"][0]["text"])
            self.assertEqual(post("/api/upload?case=../../x&name=a.zip", b"x")[0], 400)
            self.assertEqual(post(f"/api/upload?case={case_id}&name=a.zip", b"")[0], 400)
        finally:
            httpd.shutdown()
            httpd.server_close()
            report.CASES_DIR = original
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
