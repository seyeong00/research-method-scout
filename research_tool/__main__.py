"""Run with python3 -m research_tool from the repository root."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

from . import __version__
from .catalog import FIELDS, domain_names
from .codex_exec import CodexExecClient
from .decisions import load_history, record_decision
from .llm import ChatClient, ReplayClient
from .pipeline import run_pipeline
from .retrieval import fingerprint, retrieve
from .revision import revise_report
from .text_input import read_prose, run_text
from .workspace import InputError, inspect_workspace


def _client(args, inspection=None):
    if getattr(args, "replay", None):
        if not inspection.method["is_example"]:
            raise InputError("직접 작성한 응답 재생은 is_example: true인 예제에만 사용할 수 있습니다.")
        return ReplayClient(args.replay, fingerprint(inspection))
    timeout = {} if args.timeout is None else {"timeout": args.timeout}
    if args.live:
        tokens = 6000 if args.max_output_tokens is None else args.max_output_tokens
        return ChatClient.from_env(tokens, **timeout)
    if args.codex_exec:
        if args.max_output_tokens is not None:
            raise InputError("--max-output-tokens는 HTTP API 옵션입니다. Codex에는 --timeout을 사용할 수 있습니다.")
        return CodexExecClient(**timeout)
    return None


def _show_progress(message):
    print(message, file=sys.stderr, flush=True)


def _ask(args, fields):
    if args.text is not None and args.file is not None:
        raise InputError("연구 설명은 명령줄 텍스트와 --file 중 하나로 입력하세요.")
    if args.file is not None:
        with args.file.open(encoding="utf-8") as stream:
            description = read_prose(stream)
    elif args.text is not None:
        description = args.text
    else:
        if sys.stdin.isatty():
            print("연구 방법과 관심 분야를 자유롭게 입력하세요. 여러 줄을 붙여 넣은 뒤 새 줄에서 Ctrl+D로 마칩니다.",
                  file=sys.stderr, flush=True)
        description = read_prose(sys.stdin)
    output = args.output_dir or Path("runs") / datetime.now(timezone.utc).strftime("ask-%Y%m%dT%H%M%S%fZ")
    manifest = run_text(description, args.source, args.corpus, output, _client(args),
                        example=args.example, query=args.query, per_domain=args.per_domain,
                        history_paths=args.history, fields=fields, progress=_show_progress)
    if manifest["status"] == "prepared":
        print(f"방법 설명과 첨부 자료를 정리할 요청을 저장했습니다. {output / 'intake.request.json'}")
    else:
        report = output / "report.md"
        print(report.read_text(encoding="utf-8"))
        print(f"보고서를 {report}에 저장했습니다.")
        if manifest["status"] == "needs_input":
            print(f"설명을 보완하려면 {output / 'description.txt'}에 답을 덧붙여 --file로 다시 입력하세요.")
            if args.source or args.corpus:
                print(f"이번 문헌은 --corpus로 {output / 'input'} 폴더를 지정해 재사용할 수 있습니다.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python3 -m research_tool",
        description="연구 초안을 바탕으로 적용 분야와 첫 비교 실험을 추천합니다.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("fields", help="미리 정리한 탐색 분야와 대표 학회 보기")
    ask = commands.add_parser("ask", help="연구 메모나 초안으로 적용 분야와 첫 실험 추천받기")
    ask.add_argument("text", nargs="?", help="연구 방법 설명. 생략하면 표준 입력에서 여러 줄을 읽습니다.")
    ask.add_argument("--file", type=Path, help="연구 방법을 적은 UTF-8 텍스트 파일")
    ask.add_argument("--source", action="append", type=Path, default=[], help="논문 발췌문이나 메모 텍스트 파일 (반복 가능)")
    ask.add_argument("--corpus", type=Path, help="이미 등록한 문헌을 가져올 기존 작업 폴더")
    ask.add_argument("--example", action="store_true", help="방법과 첨부 텍스트가 가상 시연 자료임을 표시")
    ask.add_argument("--output-dir", type=Path, help="결과를 저장할 새 폴더 (기본 runs/ask-실행시각)")
    run = commands.add_parser("run", help="이전 보고서 갱신 또는 저장한 입력으로 후보 생성")
    run.add_argument("workspace", type=Path, help="이전 실행 폴더(result.json) 또는 입력 작업폴더(method.json)")
    run.add_argument("--output-dir", required=True, type=Path)
    for command in (ask, run):
        command.add_argument("--query", help="로컬 근거를 검색할 때 쓸 검색어")
        command.add_argument("--per-domain", type=int, default=3 if command is ask else None,
                             help="새로 검색할 분야별 근거 수 (기본 3)")
        modes = command.add_mutually_exclusive_group(required=True)
        modes.add_argument("--dry-run", action="store_true", help="모델 호출 없이 첫 요청 미리보기")
        if command is run:
            modes.add_argument("--replay", type=Path, help="직접 작성한 예제 응답으로 처리 흐름 재생")
        modes.add_argument("--live", action="store_true", help="환경 변수로 지정한 LLM API 호출")
        modes.add_argument("--codex-exec", action="store_true", help="로그인한 Codex CLI로 모델 호출")
        command.add_argument("--max-output-tokens", type=int, help="HTTP API 호출당 출력 토큰 상한 (기본 6000)")
        command.add_argument("--timeout", type=int, metavar="초",
                             help="단계별 제한 시간 1~300초 (기본값: Codex 300초, HTTP API 60초)")
        command.add_argument("--history", type=Path, action="append", default=[], help="이전 결정 JSON (여러 번 지정 가능)")
    decide = commands.add_parser("decide", help="후보에 대한 연구자의 채택·기각·보류와 결과 기록")
    decide.add_argument("run_dir", type=Path)
    decide.add_argument("--candidate", required=True)
    decide.add_argument("--status", required=True, choices=("accepted", "rejected", "deferred"))
    decide.add_argument("--reason", required=True)
    decide.add_argument("--outcome", default="아직 실험하지 않음")
    decide.add_argument("--output", required=True, type=Path)
    search = commands.add_parser("search", help="대상 분야에서 검색되는 문헌 근거 확인")
    search.add_argument("workspace", type=Path)
    search.add_argument("--query", help="생략하면 방법 프로필에서 검색어 구성")
    search.add_argument("--per-domain", type=int, default=3)
    for command in (ask, run, search):
        command.add_argument("--field", action="append", default=[], metavar="분야",
                             help="탐색할 분야 이름 또는 ID (반복 가능). 이전 보고서에서는 갱신할 분야를 선택합니다.")
    args = parser.parse_args(argv)
    try:
        if args.command == "fields":
            print("탐색 분야 · 선택 ID · 문헌을 찾을 학회")
            for field_id, field in FIELDS.items():
                print(f"{field['name']} · {field_id} · {', '.join(field['venues'])}")
            return 0
        fields = domain_names(getattr(args, "field", []))
        if "" in fields:
            raise InputError("--field에 분야 이름이나 ID를 입력하세요.")
        if args.command == "ask":
            return _ask(args, fields)
        if args.command == "decide":
            record_decision(args.run_dir, args.candidate, args.status, args.reason, args.outcome, args.output)
            print(f"결정 기록 저장: {args.output}")
            return 0
        if args.command == "run" and (args.workspace / "result.json").is_file():
            if args.replay or args.query is not None or args.per_domain is not None:
                raise InputError("보고서 갱신은 저장된 근거를 사용합니다. 재생·검색 옵션은 입력 작업폴더에 사용하세요.")
            summary = revise_report(args.workspace, args.output_dir, _client(args), fields, args.history,
                                    progress=_show_progress)
            if summary["status"] == "completed":
                _show_progress(f"갱신한 보고서를 {args.output_dir / 'report.md'}에 저장했습니다.")
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0
        result = inspect_workspace(args.workspace, target_domains=fields or None)
        summary = result.summary()
        if result.valid and args.command == "search":
            summary = retrieve(result, query=args.query, per_domain=args.per_domain)
        if result.valid and args.command == "run":
            client = _client(args, result)
            history = load_history(args.history, result.method)
            if args.replay and history:
                raise InputError("재생 응답은 이전 결정이 없는 예제에 고정되어 있습니다. 기록 반영은 --dry-run, --live 또는 --codex-exec로 확인하세요.")
            per_domain = 3 if args.per_domain is None else args.per_domain
            summary = run_pipeline(result, args.output_dir, client, per_domain, args.query, history,
                                   progress=_show_progress)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if result.valid else 1
    except (OSError, UnicodeError, InputError) as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
