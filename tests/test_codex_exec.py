import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from research_tool.__main__ import main
from research_tool.decisions import load_history, record_decision


DEMO = Path(__file__).resolve().parents[1] / "examples" / "demo"


class CodexExecTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "run"
        self.bin = self.root / "codex"
        env = patch.dict(os.environ, {"PATH": str(self.root), "FIXTURE": str(DEMO / "responses.json")})
        env.start()
        self.addCleanup(env.stop)

    def executable(self, body):
        self.bin.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
        self.bin.chmod(0o700)

    def run_demo(self, *extra):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return main(["run", str(DEMO), "--codex-exec", "--output-dir", str(self.output), *extra])

    def manifest(self):
        return json.loads((self.output / "manifest.json").read_text())

    def test_both_stages_and_decision_reuse(self):
        self.executable('''import json, os, pathlib, sys
args = sys.argv[1:]
assert args[0] == "exec" and args[-1] == "-"
assert args[args.index("--sandbox") + 1] == "read-only"
schema = json.loads(pathlib.Path(args[args.index("--output-schema") + 1]).read_text())
stage = "review" if "reviews" in schema["properties"] else "generation"
prompt = sys.stdin.buffer.read().decode("utf-8")
assert '"context":' in prompt
assert ('"generation":' in prompt) == (stage == "review")
fixture = json.loads(pathlib.Path(os.environ["FIXTURE"]).read_text())
output = pathlib.Path(args[args.index("--output-last-message") + 1])
output.write_text(json.dumps(fixture["responses"][stage]))
print("diagnostic noise outside the final response")
''')
        with patch.object(subprocess.Popen, "communicate", autospec=True,
                          side_effect=subprocess.Popen.communicate) as communicate:
            self.assertEqual(self.run_demo(), 0)
        self.assertEqual([call.kwargs["timeout"] for call in communicate.call_args_list], [300, 300])
        manifest = self.manifest()
        self.assertEqual([call["stage"] for call in manifest["calls"]], ["generation", "review"])
        self.assertEqual(manifest["codex_exec_attempts"], 2)
        self.assertEqual(manifest["api_attempts"], 0)
        self.assertTrue(manifest["llm_executed"])
        self.assertTrue((self.output / "report.md").is_file())
        decision = self.root / "decision.json"
        record_decision(self.output, "db-reuse", "deferred", "자료 수집", "미실행", decision)
        history = load_history([decision], json.loads((DEMO / "method.json").read_text()))
        self.assertEqual(history[0]["run_mode"], "codex_exec")

    def test_missing_cli_stops_before_review(self):
        self.assertEqual(self.run_demo(), 1)
        self.assertIn("PATH", self.manifest()["error"])
        self.assertFalse((self.output / "review.request.json").exists())

    def test_ask_passes_intake_schema_and_prose_to_cli(self):
        self.executable('''import json, pathlib, sys
args = sys.argv
schema = json.loads(pathlib.Path(args[args.index("--output-schema") + 1]).read_text())
assert set(schema["required"]) == {"method", "sources", "search_queries"}
assert '"description": "반복 계산을 줄이고 싶다."' in sys.stdin.read()
fields = schema["properties"]["method"]["properties"]
method = {k: [] if v["type"] == "array" else None for k, v in fields.items()}
method["resources"] = {"hardware": [], "data": [], "code": [], "time_budget": None}
draft = {"method": method, "sources": [], "search_queries": ["repeated computation"]}
output = pathlib.Path(args[args.index("--output-last-message") + 1])
output.write_text(json.dumps(draft))
''')
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as progress:
            status = main(["ask", "--codex-exec", "--output-dir", str(self.output), "반복 계산을 줄이고 싶다."])
        self.assertEqual(progress.getvalue().splitlines(), ["문서를 읽는 중입니다."])
        self.assertEqual(status, 0)
        self.assertEqual(self.manifest()["status"], "needs_input")
        self.assertEqual(self.manifest()["codex_exec_attempts"], 1)
        self.assertEqual(self.manifest()["api_attempts"], 0)
        self.assertIn("repeated computation", (self.output / "report.md").read_text())

    def test_timeout_records_failure(self):
        self.executable("import time\ntime.sleep(10)")
        self.assertEqual(self.run_demo("--timeout", "1"), 1)
        manifest = self.manifest()
        self.assertIn("1초", manifest["error"])
        self.assertEqual(manifest["status"], "failed")
        self.assertIsNone(manifest["llm_executed"])

    def test_nonzero_exit_keeps_private_stderr_out_of_manifest(self):
        self.executable('import sys\nsys.exit("private-prompt-text")')
        self.assertEqual(self.run_demo(), 1)
        error = self.manifest()["error"]
        self.assertIn("종료 코드 1", error)
        self.assertNotIn("private-prompt-text", error)

    def test_invalid_final_json_stops_after_generation(self):
        self.executable('''import pathlib, sys
pathlib.Path(sys.argv[sys.argv.index("--output-last-message") + 1]).write_text("invalid")
''')
        self.assertEqual(self.run_demo(), 1)
        manifest = self.manifest()
        self.assertTrue(manifest["llm_executed"])
        self.assertEqual(manifest["codex_exec_attempts"], 1)
        self.assertFalse((self.output / "report.md").exists())
