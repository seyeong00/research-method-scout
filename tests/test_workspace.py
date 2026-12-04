import contextlib
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from research_tool.__main__ import main
from research_tool.catalog import FIELDS
from research_tool.workspace import empty_inputs, inspect_workspace


DEMO = Path(__file__).resolve().parents[1] / "examples" / "demo"


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root / "input"
        shutil.copytree(DEMO, self.workspace)

    def edit(self, name, change):
        path = self.workspace / name
        data = json.loads(path.read_text())
        change(data)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def run_cli(self, *args):
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            status = main(list(map(str, args)))
        return status, output.getvalue(), errors.getvalue()

    def test_example_is_valid_but_warns_about_synthetic_evidence(self):
        result = inspect_workspace(self.workspace)
        self.assertTrue(result.valid, result.errors)
        self.assertEqual(len(result.documents), 2)
        self.assertTrue(any("가상 자료" in message for message in result.warnings))
        self.assertTrue(any("사람이 검토" in message for message in result.warnings))

    def test_fields_command_lists_the_documented_presets_without_a_workspace(self):
        status, stdout, err = self.run_cli("fields")
        self.assertEqual((status, err), (0, ""))
        guide = (DEMO.parents[1] / "docs/field_catalog.md").read_text(encoding="utf-8")
        rows = [line.split("|")[1].strip() for line in guide.splitlines() if line.startswith("| ")][2:]
        self.assertCountEqual(rows, [field["name"] for field in FIELDS.values()])
        for field_id, field in FIELDS.items():
            self.assertIn(f"{field['name']} · {field_id} ·", stdout)
            for url in field["venues"].values():
                self.assertIn(url, guide)

    def test_search_and_run_match_legacy_domain_tags_and_keep_the_original_scope(self):
        def change_corpus(corpus):
            corpus["sources"][0]["domains"] = ["고에너지 물리 컴퓨팅"]
            corpus["venues"].append({"id": "example-venue", "name": "가상 학회", "year": 2025,
                                     "track": None, "domains": ["high performance computing"],
                                     "scope_evidence_ids": []})
        self.edit("corpus.json", change_corpus)
        self.edit("method.json", lambda method: method.update(target_domains=[]))
        original = (self.workspace / "method.json").read_bytes()
        fields = ("--field", "hpc", "--field", "고성능컴퓨팅", "--field", "기계학습")
        status, stdout, err = self.run_cli("search", self.workspace, *fields)
        self.assertEqual((status, err), (0, ""))
        search = json.loads(stdout)
        self.assertEqual([g["domain"] for g in search["groups"]], ["고성능 컴퓨팅(HPC)", "기계학습"])
        self.assertTrue(all(g["hits"] for g in search["groups"]))
        output = self.root / "preview"
        status, _, err = self.run_cli("run", self.workspace, "--dry-run", "--output-dir", output, *fields)
        self.assertEqual((status, err), (0, ""))
        context = json.loads((output / "context.json").read_text())
        self.assertEqual(context["retrieval"], search)
        self.assertEqual(context["venues"][0]["id"], "example-venue")
        self.assertEqual(context["venue_evidence"], [])
        self.assertEqual([g["name"] for g in context["field_catalog"]], ["고성능 컴퓨팅(HPC)"])
        self.assertEqual((self.workspace / "method.json").read_bytes(), original)

    def test_replay_rejects_a_changed_field_selection(self):
        output = self.root / "other-scope"
        status, _, err = self.run_cli("run", self.workspace, "--field", "DB", "--output-dir", output,
                                      "--replay", self.workspace / "responses.json")
        self.assertEqual(status, 1)
        self.assertIn("해시", err)
        self.assertFalse(output.exists())

    def test_missing_reference_and_invented_quote_are_rejected(self):
        mutations = [
            (lambda c: c["evidence"][0].update(source_id="missing"), "source_id"),
            (lambda c: c["evidence"][0].update(quote="측정 결과 50% 빨라졌다."), "인용 구절"),
            (lambda c: c["sources"].append(c["sources"][0].copy()), "중복 ID"),
        ]
        original = (self.workspace / "corpus.json").read_text()
        for mutation, expected in mutations:
            with self.subTest(expected=expected):
                (self.workspace / "corpus.json").write_text(original)
                self.edit("corpus.json", mutation)
                result = inspect_workspace(self.workspace)
                self.assertFalse(result.valid)
                self.assertTrue(any(expected in e for e in result.errors), result.errors)

    def test_whitespace_in_quotes_is_normalized(self):
        self.edit("corpus.json", lambda c: c["evidence"][0].update(
            quote="같은 데이터 버전에\n동일한 집계 질의가 반복되는 상황을 가정한다."))
        self.assertTrue(inspect_workspace(self.workspace).valid)

    def test_missing_local_document_prevents_planning(self):
        (self.workspace / "documents/database.txt").unlink()
        output = self.root / "preview"
        status, _, _ = self.run_cli("run", self.workspace, "--dry-run", "--output-dir", output)
        self.assertEqual(status, 1)
        self.assertFalse(output.exists())

    def test_outside_path_and_symlink_are_rejected(self):
        outside = self.root / "private.txt"
        outside.write_text("private source")
        link = self.workspace / "documents/link.txt"
        link.symlink_to(outside)
        for path in ("../private.txt", str(outside), "documents/link.txt"):
            with self.subTest(path=path):
                self.edit("corpus.json", lambda c: c["sources"][0].update(content_path=path))
                result = inspect_workspace(self.workspace)
                self.assertFalse(result.valid)
                self.assertNotIn("private source", str(result.documents))

    def test_actual_method_cannot_use_synthetic_sources(self):
        self.edit("method.json", lambda m: m.update(is_example=False))
        result = inspect_workspace(self.workspace)
        self.assertFalse(result.valid)
        self.assertTrue(any("가상 자료를 섞을" in e for e in result.errors))

    def test_confirmed_claim_requires_reviewed_evidence(self):
        for refs in ([], ["example-db-repeat"], ["missing"]):
            with self.subTest(refs=refs):
                self.edit("method.json", lambda m: m["claims"][0].update(
                    status="confirmed", evidence_ids=refs))
                self.assertFalse(inspect_workspace(self.workspace).valid)

    def test_malformed_inputs_produce_errors_not_tracebacks(self):
        mutations = [
            lambda m: m.update(schema_version=True),
            lambda m: m.update(resources=[]),
            lambda m: m.update(target_domains=[{}]),
            lambda m: m["claims"][0].update(evidence_ids=[{}]),
            lambda m: m.update(mechanisim="typo"),
        ]
        original = (self.workspace / "method.json").read_text()
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                (self.workspace / "method.json").write_text(original)
                self.edit("method.json", mutation)
                status, _, stderr = self.run_cli("search", self.workspace)
                self.assertEqual(status, 1)
                self.assertNotIn("Traceback", stderr)

    def test_duplicate_json_keys_are_rejected(self):
        (self.workspace / "method.json").write_text('{"id":"first", "id":"second"}')
        result = inspect_workspace(self.workspace)
        self.assertFalse(result.valid)
        self.assertTrue(any("중복된 JSON 키" in e for e in result.errors))

    def test_venue_must_reference_cfp_evidence(self):
        venue = {"id": "venue", "name": "Example", "year": 2026,
                 "track": None, "domains": ["databases"],
                 "scope_evidence_ids": ["example-db-repeat"]}
        self.edit("corpus.json", lambda c: c["venues"].append(venue))
        result = inspect_workspace(self.workspace)
        self.assertFalse(result.valid)
        self.assertTrue(any("CFP" in e for e in result.errors))

    def test_unfilled_method_warns_about_unknown_inputs(self):
        method, corpus = empty_inputs()
        (self.workspace / "method.json").write_text(json.dumps(method), encoding="utf-8")
        (self.workspace / "corpus.json").write_text(json.dumps(corpus), encoding="utf-8")
        result = inspect_workspace(self.workspace)
        self.assertTrue(result.valid)
        self.assertIsNone(result.method["mechanism"])
        self.assertTrue(any("mechanism" in w for w in result.warnings))

    def test_saved_workspace_preview_never_overwrites_an_existing_run(self):
        output = self.root / "preview"
        args = ("run", self.workspace, "--dry-run", "--output-dir", output)
        self.assertEqual(self.run_cli(*args)[0], 0)
        original = (output / "context.json").read_bytes()
        context = json.loads(original)
        self.assertEqual(context["method"]["id"], "example-selective-reuse")
        self.assertEqual(len(context["retrieval"]["input_fingerprint"]), 64)
        self.assertEqual(self.run_cli(*args)[0], 1)
        self.assertEqual((output / "context.json").read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
