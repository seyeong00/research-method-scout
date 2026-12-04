"""Explicit researcher decisions that can be reused by subsequent runs."""

from datetime import datetime, timezone
from pathlib import Path
import uuid

from .contracts import CANDIDATE, DRAFT_CANDIDATE, enum, obj, TEXT, validate_schema
from .llm import parse_json
from .pipeline import write_json
from .workspace import InputError


DECISION = obj(
    id=TEXT, created_at=TEXT, method_id=TEXT, input_fingerprint=TEXT,
    input_kind=enum("example", "research"), run_mode=enum("live", "codex_exec", "replay"),
    candidate=CANDIDATE, status=enum("accepted", "rejected", "deferred"),
    reason=TEXT, outcome=TEXT,
)
DRAFT_DECISION = obj(**{**DECISION["properties"], "basis": enum("draft"), "candidate": DRAFT_CANDIDATE})


def _decision_errors(record):
    draft = isinstance(record, dict) and record.get("basis") == "draft"
    return validate_schema(record, DRAFT_DECISION if draft else DECISION, "decision")


def load_history(paths, method):
    if len(paths) > 20:
        raise InputError("한 번에 사용할 결정 기록은 최대 20개입니다.")
    records, seen = [], set()
    for path in paths:
        record = parse_json(Path(path).read_text(encoding="utf-8"))
        errors = _decision_errors(record)
        if errors:
            raise InputError("결정 기록 형식 오류:\n" + "\n".join(errors))
        if record["method_id"] != method["id"]:
            raise InputError("다른 연구 방법의 결정 기록입니다.")
        expected_kind = "example" if method["is_example"] else "research"
        if record["input_kind"] != expected_kind:
            raise InputError("가상 입력과 실제 연구의 결정 기록을 섞을 수 없습니다.")
        if record["id"] in seen:
            continue
        seen.add(record["id"])
        records.append(record)
    return records


def record_decision(run_dir, candidate_id, status, reason, outcome, output):
    result = parse_json((run_dir / "result.json").read_text(encoding="utf-8"))
    try:
        matches = [c["candidate"] for c in result["cards"] if c["candidate"]["id"] == candidate_id]
        if len(matches) != 1:
            raise InputError("실행 결과에 해당 후보가 없거나 ID가 중복되었습니다.")
        record = {
            "id": uuid.uuid4().hex, "created_at": datetime.now(timezone.utc).isoformat(),
            "method_id": result["context"]["method"]["id"],
            "input_fingerprint": result["context"]["retrieval"]["input_fingerprint"],
            "input_kind": "example" if result["is_example"] else "research",
            "run_mode": result["mode"], "candidate": matches[0], "status": status,
            "reason": reason, "outcome": outcome,
        }
        if result["context"].get("basis") == "draft":
            record["basis"] = "draft"
    except (KeyError, TypeError):
        raise InputError("지원하는 연구 기회 결과 파일이 아닙니다.") from None
    errors = _decision_errors(record)
    if errors:
        raise InputError("결정 기록 형식 오류:\n" + "\n".join(errors))
    output.parent.mkdir(parents=True, exist_ok=True)
    write_json(output, record)
    return record
