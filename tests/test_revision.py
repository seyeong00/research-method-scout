import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from research_tool.__main__ import main
from research_tool.llm import Completion


DEMO = Path(__file__).resolve().parents[1] / "examples" / "demo"


class ReportRevisionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.parent = self.root / "first"
        self.decision = self.root / "decision.json"
        self.output = self.root / "second"
        self.run_cli("run", DEMO, "--replay", DEMO / "responses.json", "--output-dir", self.parent)
        self.run_cli("decide", self.parent, "--candidate", "db-reuse", "--status", "deferred",
                     "--reason", "실제 반복 비율 확인", "--output", self.decision)

    def run_cli(self, *args, success=True):
        stderr = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
            status = main(list(map(str, args)))
        self.assertEqual(status, 0 if success else 1, stderr.getvalue())
        return stderr.getvalue()

    def read(self, directory, name="result.json"):
        return json.loads((directory / name).read_text())

    def update(self, row_ids, *args, success=True):
        updates = [{"candidate_id": cid, "verdict": "hold", "response": "반복 비율은 아직 확인되지 않았다.",
                    "first_check": "로그에서 같은 입력의 비율 측정", "revised_plan": [], "alternative": None}
                   for cid in row_ids]
        with patch("research_tool.__main__.ChatClient.from_env") as factory:
            client = factory.return_value
            client.mode = "live"
            client.complete.return_value = Completion(json.dumps({"updates": updates}), {})
            self.run_cli("run", self.parent, "--live", "--output-dir", self.output, *args, success=success)
            return client.complete

    def test_history_selects_one_card_and_revision_can_be_used_again(self):
        old = self.read(self.parent)
        calls = self.update(["db-reuse"], "--history", self.decision)
        stage, messages = calls.call_args.args
        self.assertEqual(stage, "revise_evidence")
        request = json.loads(messages[1]["content"])["context"]
        self.assertEqual([c["candidate"]["id"] for c in request["targets"]], ["db-reuse"])
        self.assertEqual(request["researcher_decisions"][0]["reason"], "실제 반복 비율 확인")
        new = self.read(self.output)
        self.assertEqual([c["candidate"]["id"] for c in new["cards"]],
                         [c["candidate"]["id"] for c in old["cards"]])
        self.assertEqual(old["cards"][1], new["cards"][1])
        self.assertEqual(new["cards"][0]["candidate"]["next_action"], "로그에서 같은 입력의 비율 측정")
        self.assertEqual(old, self.read(self.parent))
        report = (self.output / "report.md").read_text()
        self.assertIn("기존 후보 재검토 · 보류", report)
        self.assertIn("실제 반복 비율 확인", report)
        third = self.root / "third"
        followup = self.root / "followup.json"
        self.run_cli("decide", self.output, "--candidate", "db-reuse", "--status", "accepted",
                     "--reason", "파일럿 착수", "--outcome", "저장된 로그 확보", "--output", followup)
        self.run_cli("run", self.output, "--dry-run", "--history", followup, "--output-dir", third)
        request = json.loads(self.read(third, "revise_evidence.request.json")[1]["content"])["context"]
        self.assertEqual([r["reason"] for r in request["researcher_decisions"]], ["실제 반복 비율 확인", "파일럿 착수"])
        self.assertIn("revision", request["targets"][0])

    def test_field_only_and_all_candidates(self):
        old = self.read(self.parent)
        for name, args, expected in [
            ("field", ["--field", "DB"], ["db-reuse"]),
            ("all", [], [c["candidate"]["id"] for c in old["cards"]]),
        ]:
            out = self.root / name
            self.run_cli("run", self.parent, "--dry-run", *args, "--output-dir", out)
            self.assertEqual(self.read(out, "manifest.json")["updated_candidate_ids"], expected)
            self.assertFalse((out / "result.json").exists())

    def test_conflicting_selectors_and_unmatched_feedback_fail_before_model_call(self):
        self.update([], "--history", self.decision, "--field", "ml-systems", success=False).assert_not_called()
        self.update([], "--field", "hpc", success=False).assert_not_called()
        record = self.read(self.root, self.decision.name)
        record["candidate"]["id"] = "missing"
        self.decision.write_text(json.dumps(record))
        self.update([], "--history", self.decision, success=False).assert_not_called()

    def test_rejects_replacement_extra_missing_or_duplicate_id(self):
        for name, ids in [("replacement", ["different"]), ("missing", []),
                          ("extra", ["db-reuse", "other"]), ("duplicate", ["db-reuse", "db-reuse"])]:
            self.output = self.root / name
            self.update(ids, "--field", "database", success=False)
            self.assertFalse((self.output / "result.json").exists())
            self.assertEqual(self.read(self.output, "manifest.json")["status"], "failed")


if __name__ == "__main__":
    unittest.main()
