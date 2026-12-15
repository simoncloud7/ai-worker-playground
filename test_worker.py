import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import worker


class WorkerTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.repo = Path(directory)
        self.git("init", "-q")
        (self.repo / "README.md").write_text("Committed README\n", encoding="utf-8")
        (self.repo / "binary.dat").write_bytes(b"\x00\xff")
        (self.repo / "large.txt").write_bytes(b"x" * (worker.MAX_FILE_BYTES + 1))
        (self.repo / "link.md").symlink_to("README.md")
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com",
                 "commit", "-qm", "Create fixture")
        self.commit = self.git("rev-parse", "HEAD").strip()
        (self.repo / "README.md").write_text("Uncommitted change\n", encoding="utf-8")
        (self.repo / "untracked.txt").touch()

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True)

    def task(self, action="list_files", **fields):
        task = {"task_id": "test-1", "repo": str(self.repo), "action": action}
        task.update(fields)
        return task

    def cli(self, data):
        process = subprocess.run(
            [sys.executable, str(Path(worker.__file__).resolve())],
            cwd=self.repo,
            input=data,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(process.stderr, "")
        return process.returncode, [json.loads(line) for line in process.stdout.splitlines()]

    def test_cli_reports_progress_and_lists_committed_regular_files(self):
        code, events = self.cli(json.dumps(self.task()))
        self.assertEqual(code, 0)
        self.assertEqual([event["status"] for event in events],
                         ["accepted", "running", "running", "completed"])
        self.assertEqual([events[1]["stage"], events[2]["stage"]], ["reading_repo", "executing"])
        self.assertTrue(all(event["task_id"] == "test-1" for event in events))
        self.assertEqual(events[-1]["commit"], self.commit)
        self.assertEqual(events[-1]["result"]["files"], ["README.md", "binary.dat", "large.txt"])

    def test_cli_reports_malformed_and_invalid_tasks(self):
        for data, task_id, error in (
            ("{", None, "Invalid JSON"),
            ("[]", None, "JSON object"),
            (json.dumps(self.task("unknown")), "test-1", "action must be"),
            (json.dumps(self.task("summarize_file")), "test-1", "path must be"),
        ):
            with self.subTest(data=data):
                code, events = self.cli(data)
                self.assertEqual(code, 1)
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["task_id"], task_id)
                self.assertEqual(events[0]["status"], "failed")
                self.assertIn(error, events[0]["error"])

    def test_cli_reports_repo_failure_after_accepting_task(self):
        code, events = self.cli(json.dumps(self.task(repo=str(self.repo / "missing"))))
        self.assertEqual(code, 1)
        self.assertEqual([event["status"] for event in events], ["accepted", "running", "failed"])
        self.assertIn("local Git checkout", events[-1]["error"])

    def test_summarize_uses_committed_content_and_reports_model_result(self):
        response = {"status": "completed", "output": [
            {"type": "message", "content": [{"type": "output_text", "text": "Project overview."}]},
        ]}
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key", "OPENAI_MODEL": "test-model"}), \
                patch("worker.urlopen", return_value=io.BytesIO(json.dumps(response).encode())) as urlopen:
            events = []
            self.assertEqual(worker.run_task(self.task("summarize_file", path="README.md"), events.append), 0)

        request = urlopen.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(request.full_url, worker.OPENAI_URL)
        self.assertEqual(request.get_header("Authorization"), "Bearer test-key")
        self.assertEqual(payload["model"], "test-model")
        self.assertFalse(payload["store"])
        self.assertEqual(json.loads(payload["input"]), {"path": "README.md", "contents": "Committed README\n"})
        self.assertEqual(events[-1]["status"], "completed")
        self.assertEqual(events[-1]["result"], {"path": "README.md", "summary": "Project overview."})

    def test_summarize_rejects_unsupported_paths_and_content_before_network(self):
        for path, error in (
            ("../README.md", "regular tracked file"),
            ("link.md", "regular tracked file"),
            ("untracked.txt", "regular tracked file"),
            ("binary.dat", "UTF-8 text"),
            ("large.txt", "exceeds"),
        ):
            with self.subTest(path=path), patch("worker.urlopen") as urlopen:
                events = []
                self.assertEqual(worker.run_task(self.task("summarize_file", path=path), events.append), 1)
                self.assertEqual(events[-1]["status"], "failed")
                self.assertIn(error, events[-1]["error"])
                urlopen.assert_not_called()

    def test_summarize_reports_missing_key_and_http_failure(self):
        task = self.task("summarize_file", path="README.md")
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}), patch("worker.urlopen") as urlopen:
            events = []
            self.assertEqual(worker.run_task(task, events.append), 1)
            self.assertIn("OPENAI_API_KEY", events[-1]["error"])
            urlopen.assert_not_called()

        api_error = HTTPError(worker.OPENAI_URL, 429, "rate limited", {}, None)
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}), patch("worker.urlopen", side_effect=api_error):
            events = []
            self.assertEqual(worker.run_task(task, events.append), 1)
            self.assertEqual(events[-1]["status"], "failed")
            self.assertIn("HTTP 429", events[-1]["error"])


if __name__ == "__main__":
    unittest.main()
