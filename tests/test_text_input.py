import contextlib
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from research_tool.__main__ import main
from research_tool.contracts import INTAKE
from research_tool.decisions import record_decision
from research_tool.llm import Completion
from research_tool.workspace import empty_inputs, inspect_workspace


DEMO = Path(__file__).resolve().parents[1] / "examples" / "demo"
NOTE = ("반복 계산 때문에 대기 시간이 길다. 같은 입력이 반복되면 이전 결과를 재사용한다.\n"
        "대기 시간을 줄이고 싶다. 아직 측정 전이다.")
QUOTE = "같은 데이터 버전에 동일한 집계 질의가 반복되는 상황을 가정한다."


def intake_response():
    empty, _ = empty_inputs()
    method = {key: empty[key] for key in INTAKE["properties"]["method"]["properties"]}
    method.update(name=None, mechanism="이전 결과를 재사용한다", problem="반복 계산 때문에 대기 시간이 길다",
                  improvement_targets=["대기 시간"], assumptions=["같은 입력이 반복되면"])
    return {"method": method, "sources": [], "search_queries": ["반복 질의", "repeated queries"]}


def excerpt():
    return {"document_id": "text-source-1", "domains": ["데이터베이스"],
            "paper_title": None, "paper_url": None, "quotes": [QUOTE]}


def draft_candidate(domain="데이터베이스"):
    return {"id": "query-reuse", "domain": domain, "problem": "집계 질의의 반복 계산 비용",
            "draft_quote": "이전 결과를 재사용한다", "rationale": "같은 버전의 반복 질의는 계산을 공유할 수 있다.",
            "hypothesis": "반복 비율이 높으면 처리 시간이 감소할 것이다.",
            "first_check": "질의 로그에서 동일 입력의 반복 비율을 측정한다.",
            "workload": "동일 버전 테이블에 집계 질의를 재생한다.", "baseline": "캐시를 끈 동일 처리기",
            "controls": "데이터와 요청 순서 고정", "metric": "질의 처리 시간",
            "falsification": "높은 반복 비율에서도 시간이 줄지 않는다."}


class TextInputTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "run"
        self.source = self.root / "연구 발췌.txt"
        self.source.write_text("가상 예제\n\n" + QUOTE.replace("동일한 ", "동일한\n"), encoding="utf-8")

    def cli(self, *args, stdin="", output=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("sys.stdin", io.StringIO(stdin)), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = main(["ask", "--output-dir", str(output or self.output), *map(str, args)])
        return status, stdout.getvalue(), stderr.getvalue()

    def client(self, *responses):
        patcher = patch("research_tool.__main__.ChatClient.from_env")
        client = patcher.start().return_value
        self.addCleanup(patcher.stop)
        client.mode = "live"
        pending = iter(responses)
        client.complete.side_effect = lambda stage, request: Completion(json.dumps(next(pending)), {"stage": stage})
        return client

    def test_inline_file_and_multiline_stdin_prepare_same_request_offline(self):
        path = self.root / "연구 방법.txt"
        path.write_text(NOTE, encoding="utf-8")
        for name, args in (("inline", [NOTE]), ("file", ["--file", path]), ("stdin", [])):
            with self.subTest(name=name), patch("research_tool.llm.build_opener") as transport:
                output = self.root / name
                status, _, err = self.cli("--dry-run", "--source", self.source, *args, stdin=NOTE, output=output)
                self.assertEqual((status, err), (0, ""))
                transport.assert_not_called()
                request = json.loads((output / "intake.request.json").read_text())
                self.assertNotIn(NOTE, request[0]["content"])
                data = json.loads(request[1]["content"])["context"]
                self.assertEqual(data["description"], NOTE)
                self.assertEqual(data["documents"]["text-source-1"]["text"], self.source.read_text())
                self.assertFalse((output / "generation.request.json").exists())

    def test_text_and_excerpt_reach_review_and_save_valid_reusable_inputs(self):
        draft = intake_response()
        draft["sources"] = [excerpt()]
        fixture = (DEMO / "responses.json").read_text().replace("example-db-repeat", "text-quote-1")
        responses = json.loads(fixture)["responses"]
        client = self.client(draft, {"candidates": responses["generation"]["candidates"][:1], "abstention_reasons": []},
                             {"reviews": responses["review"]["reviews"][:1]})
        status, report, err = self.cli("--live", "--example", "--source", self.source, NOTE)
        self.assertEqual(status, 0, err)
        self.assertEqual(err.splitlines(), ["문서를 읽는 중입니다.", "문헌을 바탕으로 적용 후보와 첫 실험을 정리하는 중입니다.",
                                          "실험 계획을 검토하는 중입니다."])
        self.assertIn("실험 계획", report)
        self.assertIn("발췌 파일 3행", report)
        self.assertEqual([call.args[0] for call in client.complete.call_args_list], ["intake", "generation", "review"])
        saved = inspect_workspace(self.output / "input")
        self.assertTrue(saved.valid, saved.errors)
        self.assertEqual(saved.method["target_domains"], ["데이터베이스"])
        self.assertEqual(saved.corpus["sources"][0]["kind"], "synthetic")
        self.assertEqual(saved.corpus["evidence"][0]["review_status"], "unreviewed")
        self.assertIn("동일한\n집계", saved.corpus["evidence"][0]["quote"])
        self.assertEqual(json.loads((self.output / "manifest.json").read_text())["api_attempts"], 3)

    def test_method_alone_recommends_fields_and_reuses_decision(self):
        draft = intake_response()
        draft["method"]["assumptions"] = []
        plan = {"candidates": [draft_candidate()], "skipped_fields": []}
        client = self.client(draft, plan)
        status, report, err = self.cli("--live", stdin=NOTE)
        self.assertEqual(status, 0, err)
        self.assertEqual([call.args[0] for call in client.complete.call_args_list], ["intake", "draft_plan"])
        context = json.loads((self.output / "context.json").read_text())
        self.assertEqual(len(context["field_catalog"]), 12)
        self.assertEqual(context["retrieval"]["evidence"], [])
        self.assertEqual(err.splitlines(), ["문서를 읽는 중입니다.", "적용 분야를 탐색하고 첫 실험을 설계하는 중입니다."])
        self.assertNotIn("문서를 읽는 중입니다.", report)
        self.assertIn("| 추천 분야 |", report)
        self.assertIn("#experiment-1", report)
        self.assertIn("검증할 가설", report)
        for key in ("workload", "baseline", "controls", "metric", "falsification", "draft_quote"):
            self.assertIn(plan["candidates"][0][key], report)
        decision = self.root / "decision.json"
        record_decision(self.output, "query-reuse", "deferred", "먼저 로그 확보", "미실행", decision)
        self.client(draft, plan)
        rerun = self.root / "next"
        self.assertEqual(self.cli("--live", "--history", decision, NOTE, output=rerun)[0], 0)
        request = json.loads((rerun / "draft_plan.request.json").read_text())
        self.assertEqual(json.loads(request[1]["content"])["context"]["history"][0]["reason"], "먼저 로그 확보")

    def test_ask_decide_run_revises_experiment_in_place_with_separate_alternative(self):
        chosen = dict(draft_candidate("스토리지"), id="object-cache")
        plan = {"candidates": [draft_candidate(), chosen], "skipped_fields": []}
        self.client(intake_response(), plan)
        self.assertEqual(self.cli("--live", NOTE)[0], 0)
        decision = self.root / "decision.json"
        out = self.root / "revision"
        experiment = {k: chosen[k] for k in ("workload", "baseline", "controls", "metric", "falsification")}
        experiment["workload"] = "같은 객체 범위를 반복해서 읽는다."
        answer = {"updates": [{"candidate_id": chosen["id"], "verdict": "hold", "response": "적중률이 미확인이다.",
                               "first_check": "요청 로그에서 적중률을 측정한다.", "alternative": "불변 객체를 비교한다.",
                               "revised_plan": [{"hypothesis": "반복 읽기가 빠를 것이다.", "experiment": experiment}]}]}
        client = self.client(answer)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["decide", str(self.output), "--candidate", chosen["id"], "--status", "deferred",
                                   "--reason", "반복 읽기 비율 확인", "--output", str(decision)]), 0)
            self.assertEqual(main(["run", str(self.output), "--live", "--history", str(decision),
                                   "--output-dir", str(out)]), 0)
        self.assertEqual(client.complete.call_args.args[0], "revise_draft")
        before = json.loads((self.output / "result.json").read_text())
        after = json.loads((out / "result.json").read_text())
        self.assertEqual(after["cards"][0], before["cards"][0])
        updated = after["cards"][1]
        self.assertEqual(updated["candidate"]["id"], chosen["id"])
        self.assertEqual(updated["candidate"]["problem"], chosen["problem"])
        self.assertEqual(updated["candidate"]["workload"], experiment["workload"])
        self.assertEqual(updated["final_status"], "hold")
        report = (out / "report.md").read_text()
        for phrase in ["기존 후보 재검토 · 보류", "같은 분야의 대안", "반복 읽기 비율 확인", experiment["workload"]]:
            self.assertIn(phrase, report)

    def test_field_flags_override_prose_scope_and_filter_sources(self):
        draft = intake_response()
        draft["method"]["target_domains"] = ["스토리지"]
        draft["sources"] = [{**excerpt(), "domains": ["databases"]}]
        client = self.client(draft, {"candidates": [], "abstention_reasons": ["선행 방법 추가 확인"]})
        status, report, err = self.cli("--live", "--example", "--source", self.source, "--corpus", DEMO,
                                       "--field", "DB", "--field", "데이터베이스", "--field", "HCI", NOTE)
        self.assertEqual(status, 0, err)
        targets = ["데이터베이스", "인간–컴퓨터 상호작용(HCI)"]
        intake = json.loads(client.complete.call_args_list[0].args[1][1]["content"])["context"]
        self.assertEqual(intake["requested_domains"], targets)
        self.assertIn("스토리지", [field["name"] for field in intake["field_catalog"]])
        saved = inspect_workspace(self.output / "input")
        self.assertEqual(saved.method["target_domains"], targets)
        self.assertEqual(saved.corpus["sources"][-1]["domains"], ["데이터베이스"])
        context = json.loads((self.output / "context.json").read_text())
        self.assertEqual([field["name"] for field in context["field_catalog"]], targets)
        self.assertEqual([g["status"] for g in context["retrieval"]["groups"]],
                         ["found", "no_matching_evidence"])
        self.assertNotIn("synthetic-ml-note", [e["source_id"] for e in context["retrieval"]["evidence"]])
        self.assertIn("검색 근거가 없는 분야", report)

    def test_draft_scope_uses_flags_then_prose_and_covers_all_requested_fields(self):
        draft = intake_response()
        draft["method"]["target_domains"] = ["고에너지 물리 컴퓨팅"]
        for name, args, target, workload, skipped in (
            ("prose", [], "고성능 컴퓨팅(HPC)", "동일 체크포인트에서 후처리 계산을 반복한다.", []),
            ("flags", ["--field", "storage", "--field", "사용자 분야"], "스토리지", "반복 객체 읽기를 재생한다.",
             [{"domain": "사용자 분야", "reason": "워크로드 정의 필요"}]),
        ):
            candidate = dict(draft_candidate(target), workload=workload)
            plan = {"candidates": [candidate], "skipped_fields": skipped}
            self.client(draft, plan)
            output = self.root / name
            status, report, err = self.cli("--live", *args, NOTE + " HPC에서 찾아줘.", output=output)
            self.assertEqual(status, 0, err)
            context = json.loads((output / "context.json").read_text())
            self.assertEqual([f["name"] for f in context["field_catalog"]], [target])
            self.assertEqual(inspect_workspace(output / "input").corpus["evidence"], [])
            self.assertIn(workload, report)
            self.assertIn(skipped[0]["reason"] if skipped else "CHEP", report)

    def test_draft_rejects_out_of_scope_missing_fields_and_invented_quotes(self):
        for name, item, flags in (
            ("scope", draft_candidate("네트워크"), ["--field", "DB"]),
            ("missing", draft_candidate(), ["--field", "DB", "--field", "HCI"]),
            ("quote", dict(draft_candidate(), draft_quote="unreported results"), []),
        ):
            self.client(intake_response(), {"candidates": [item], "skipped_fields": []})
            output = self.root / name
            status, _, err = self.cli("--live", *flags, NOTE, output=output)
            self.assertEqual(status, 1, err)
            self.assertFalse((output / "result.json").exists())
            self.assertEqual(json.loads((output / "manifest.json").read_text())["status"], "failed")

    def test_supplied_paper_metadata_and_quotes_stay_unreviewed(self):
        title, url = "Test paper", "https://example.org/paper"
        self.source.write_text(f"{title}\n{url}\n{QUOTE}", encoding="utf-8")
        draft = intake_response()
        draft["sources"] = [{**excerpt(), "paper_title": title, "paper_url": url}]
        self.client(draft, {"candidates": [], "abstention_reasons": ["확인할 근거가 더 필요하다."]})
        status, _, err = self.cli("--live", "--source", self.source, NOTE)
        self.assertEqual(status, 0, err)
        saved = inspect_workspace(self.output / "input")
        self.assertTrue(saved.valid, saved.errors)
        source = saved.corpus["sources"][0]
        self.assertEqual((source["kind"], source["coverage"], source["url"]), ("paper", "excerpt", url))
        self.assertEqual(saved.corpus["evidence"][0]["review_status"], "unreviewed")

    def test_corpus_reuse_does_not_require_or_send_an_old_method(self):
        library = self.root / "corpus"
        shutil.copytree(DEMO, library)
        (library / "method.json").unlink()
        original = (library / "corpus.json").read_bytes()
        client = self.client(intake_response(), {"candidates": [], "abstention_reasons": ["검토할 논문 필요"]})
        status, report, err = self.cli("--live", "--example", "--corpus", library, NOTE)
        self.assertEqual(status, 0, err)
        self.assertIn("검토할 논문 필요", report)
        intake = json.loads(client.complete.call_args_list[0].args[1][1]["content"])["context"]
        self.assertEqual(intake["documents"], {})
        self.assertCountEqual(intake["available_domains"], ["데이터베이스", "기계학습"])
        self.assertEqual((library / "corpus.json").read_bytes(), original)
        self.assertEqual(len(inspect_workspace(self.output / "input").documents), 2)

    def test_hallucinated_data_cannot_become_input_or_evidence(self):
        for label, change in (
            ("quote", lambda d: d["sources"][0].update(quotes=["이전 결과를 재사용한다"])),
            ("resource", lambda d: d["method"]["resources"].update(hardware=["GPU 8대"])),
            ("claim", lambda d: d["method"].update(claims=[{"text": NOTE, "status": "confirmed"}])),
            ("source", lambda d: d["sources"][0].update(document_id="../../outside")),
            ("paper", lambda d: d["sources"][0].update(paper_title="가상 예제", paper_url="https://example.org/")),
        ):
            with self.subTest(label=label):
                draft = intake_response()
                draft["sources"] = [excerpt()]
                change(draft)
                client = self.client(draft)
                output = self.root / label
                status, _, err = self.cli("--live", "--source", self.source, NOTE, output=output)
                self.assertEqual(status, 1, err)
                client.complete.assert_called_once()
                self.assertFalse((output / "input").exists())
                self.assertFalse((output / "result.json").exists())
                self.assertEqual(json.loads((output / "manifest.json").read_text())["status"], "failed")

    def test_rejects_empty_input_conflicts_and_existing_output_before_call(self):
        client = self.client()
        for args in (["--live", "  "], ["--file", self.source, NOTE, "--live"],
                     ["--live", "--corpus", DEMO, NOTE]):
            with self.subTest(args=args):
                self.assertEqual(self.cli(*args)[0], 1)
                self.assertFalse(self.output.exists())
        self.output.mkdir()
        self.assertEqual(self.cli("--live", NOTE)[0], 1)
        self.assertEqual(list(self.output.iterdir()), [])
        client.complete.assert_not_called()

    def test_oversize_excerpt_stops_before_first_model_call(self):
        self.source.write_text("a" * 80_000, encoding="utf-8")
        client = self.client()
        status, _, err = self.cli("--live", "--source", self.source, NOTE)
        self.assertEqual(status, 1)
        self.assertIn("80,000", err)
        self.assertFalse(self.output.exists())
        client.complete.assert_not_called()
