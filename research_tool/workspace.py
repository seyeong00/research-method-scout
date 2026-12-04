"""Load research inputs and check their structure and local evidence links.

These checks establish file consistency, not scientific validity. Source URLs,
locator accuracy and whether a quotation supports a claim need human review.
"""

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlparse


class InputError(ValueError):
    """A readable error for invalid research inputs."""


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InputError(f"중복된 JSON 키: {key}")
        result[key] = value
    return result


@dataclass
class Inspection:
    method: dict = field(default_factory=dict)
    corpus: dict = field(default_factory=dict)
    documents: dict = field(default_factory=dict)
    input_hashes: dict = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return not self.errors

    def summary(self) -> dict:
        return {
            "valid": self.valid,
            "errors": self.errors,
            "warnings": self.warnings,
            "counts": {key: len(self.corpus.get(key, []))
                       for key in ("sources", "venues", "evidence")
                       if isinstance(self.corpus.get(key, []), list)},
            "verification_scope": "JSON 구조, 로컬 파일, 근거 ID, 인용 문자열만 검사",
        }


def _shape(obj, spec, location, errors):
    if not isinstance(obj, dict):
        errors.append(f"{location}: JSON 객체가 필요합니다.")
        return False
    ok = True
    for key in obj.keys() - spec.keys():
        errors.append(f"{location}.{key}: 알 수 없는 필드입니다.")
        ok = False
    for key, kind in spec.items():
        value = obj.get(key)
        if key not in obj or not isinstance(value, kind) or (
            kind is int and isinstance(value, bool)
        ):
            errors.append(f"{location}.{key}: 필수 필드가 없거나 자료형이 잘못되었습니다.")
            ok = False
        elif isinstance(value, str) and not value.strip():
            errors.append(f"{location}.{key}: 빈 문자열 대신 값을 입력하거나 허용된 null을 사용하세요.")
            ok = False
    return ok


def _strings(values, location, errors):
    if any(not isinstance(v, str) or not v.strip() for v in values):
        errors.append(f"{location}: 비어 있지 않은 문자열 목록이 필요합니다.")


def _choice(value, choices, location, errors):
    if value not in choices:
        errors.append(f"{location}: 허용 값은 {', '.join(choices)}입니다.")


ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]*$"


def _identifier(value, location, errors):
    if not re.fullmatch(ID_PATTERN, value):
        errors.append(f"{location}: ID는 영문 또는 숫자로 시작하고 영문, 숫자, _, -, .만 사용할 수 있습니다.")


def _read_local(root, relative):
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts:
        raise InputError(f"작업 폴더 내부 상대 경로가 필요합니다: {relative}")
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root):
        raise InputError(f"작업 폴더 밖을 가리키는 경로입니다: {relative}")
    raw = resolved.read_bytes()
    return raw.decode("utf-8"), hashlib.sha256(raw).hexdigest()


def _read_json(root, name, inspection):
    try:
        content, digest = _read_local(root, name)
        data = json.loads(content, object_pairs_hook=_unique_keys)
        inspection.input_hashes[name] = digest
        return data
    except (OSError, UnicodeError, ValueError) as exc:
        inspection.errors.append(f"{name}: {exc}")
        return None


METHOD = {
    "schema_version": int, "id": str, "name": str, "is_example": bool,
    "mechanism": (str, type(None)), "problem": (str, type(None)),
    "improvement_targets": list, "tradeoffs": list, "assumptions": list,
    "exclusion_conditions": list, "claims": list, "resources": dict,
    "source_domains": list, "target_domains": list, "unknowns": list,
}
SOURCE = {
    "id": str, "title": str, "kind": str, "url": (str, type(None)),
    "version": str, "content_path": str, "coverage": str, "domains": list,
}
EVIDENCE = {
    "id": str, "source_id": str, "locator": str, "quote": str,
    "claim": str, "review_status": str,
}
VENUE = {
    "id": str, "name": str, "year": int, "track": (str, type(None)),
    "domains": list, "scope_evidence_ids": list,
}
CLAIM = {"text": str, "status": str, "evidence_ids": list}
RESOURCES = {"hardware": list, "data": list, "code": list,
             "time_budget": (str, type(None))}


def _records(items, spec, name, errors):
    records = {}
    for i, item in enumerate(items):
        location = f"{name}[{i}]"
        if not _shape(item, spec, location, errors):
            continue
        _identifier(item["id"], f"{location}.id", errors)
        if item["id"] in records:
            errors.append(f"{location}.id: 중복 ID {item['id']}")
        else:
            records[item["id"]] = item
    return records


def inspect_workspace(path: Path, *, method=None, target_domains=None) -> Inspection:
    """Inspect the files, optionally checking a corpus against a supplied method."""
    root = path.resolve()
    result = Inspection()
    if method is None:
        method = _read_json(root, "method.json", result)
    corpus = _read_json(root, "corpus.json", result)
    method_ok = _shape(method, METHOD, "method", result.errors)
    corpus_ok = _shape(corpus, {"schema_version": int, "sources": list,
                              "venues": list, "evidence": list}, "corpus", result.errors)
    if not method_ok or not corpus_ok:
        return result
    result.method, result.corpus = method, corpus
    for name, obj in (("method", method), ("corpus", corpus)):
        if obj["schema_version"] != 1:
            result.errors.append(f"{name}.schema_version: 지원하는 버전은 1입니다.")
    _identifier(method["id"], "method.id", result.errors)
    for key in ("improvement_targets", "tradeoffs", "assumptions",
                "exclusion_conditions", "source_domains", "target_domains", "unknowns"):
        _strings(method[key], f"method.{key}", result.errors)
    if target_domains is not None and target_domains != method["target_domains"]:
        # Bind replays to the effective search scope while keeping the original file hashes.
        result.method = method = {**method, "target_domains": list(target_domains)}
        encoded = json.dumps(method["target_domains"], ensure_ascii=False).encode("utf-8")
        result.input_hashes["target_domains_override"] = hashlib.sha256(encoded).hexdigest()
    if _shape(method["resources"], RESOURCES, "method.resources", result.errors):
        for key in ("hardware", "data", "code"):
            _strings(method["resources"][key], f"method.resources.{key}", result.errors)
        if not any(method["resources"].values()):
            result.warnings.append("사용 가능한 자원이 입력되지 않았습니다.")
    required = ["mechanism"]
    if corpus["sources"]:
        required.extend(["problem", "improvement_targets", "assumptions", "target_domains"])
    for key in required:
        if not method[key]:
            result.warnings.append(f"method.{key}: 실제 후보 생성 전에 입력이 필요합니다.")
    if method["unknowns"]:
        result.warnings.append("방법 프로필에 아직 확인하지 않은 항목이 있습니다.")
    if method["is_example"]:
        result.warnings.append("가상 방법 예제입니다. 실제 연구 결과로 사용하지 마세요.")

    sources = _records(corpus["sources"], SOURCE, "sources", result.errors)
    evidence = _records(corpus["evidence"], EVIDENCE, "evidence", result.errors)
    venues = _records(corpus["venues"], VENUE, "venues", result.errors)
    if sources and not evidence:
        result.warnings.append("등록한 문헌에서 인용할 근거를 추가해야 합니다.")
    for sid, source in sources.items():
        _choice(source["kind"], ("paper", "cfp", "research_note", "synthetic"),
                f"sources.{sid}.kind", result.errors)
        _choice(source["coverage"], ("abstract", "full_text", "excerpt", "note"),
                f"sources.{sid}.coverage", result.errors)
        _strings(source["domains"], f"sources.{sid}.domains", result.errors)
        url = source["url"]
        if source["kind"] in ("paper", "cfp") and url is None:
            result.errors.append(f"sources.{sid}.url: 논문·CFP에는 출처 URL이 필요합니다.")
        if url is not None:
            try:
                parsed = urlparse(url)
                valid_url = parsed.scheme in ("http", "https") and bool(parsed.hostname)
            except ValueError:
                valid_url = False
            if not valid_url:
                result.errors.append(f"sources.{sid}.url: 올바른 HTTP(S) URL이 필요합니다.")
        if source["kind"] == "synthetic":
            result.warnings.append(f"{sid}: 가상 자료이며 실제 문헌 근거가 아닙니다.")
            if not method["is_example"]:
                result.errors.append(f"{sid}: 실제 연구 입력에 가상 자료를 섞을 수 없습니다.")
        if source["coverage"] in ("abstract", "excerpt"):
            result.warnings.append(f"{sid}: 원문 일부만 확보했습니다. 세부 실험 설정을 추정하지 마세요.")
        try:
            content, digest = _read_local(root, source["content_path"])
            if not content.strip():
                raise InputError("원문 파일이 비어 있습니다.")
            result.documents[sid] = {"content": content, "sha256": digest,
                                     "content_path": source["content_path"]}
        except (OSError, UnicodeError, ValueError) as exc:
            result.errors.append(f"sources.{sid}.content_path: {exc}")

    for eid, item in evidence.items():
        _choice(item["review_status"], ("unreviewed", "supports_claim", "contradicts_claim"),
                f"evidence.{eid}.review_status", result.errors)
        if item["source_id"] not in sources:
            result.errors.append(f"evidence.{eid}: 존재하지 않는 source_id {item['source_id']}")
        elif item["source_id"] in result.documents:
            content = result.documents[item["source_id"]]["content"]
            if " ".join(item["quote"].split()) not in " ".join(content.split()):
                result.errors.append(f"evidence.{eid}: 인용 구절이 로컬 원문에 없습니다.")
        if item["review_status"] == "unreviewed":
            result.warnings.append(f"{eid}: 인용이 주장을 뒷받침하는지 사람이 검토해야 합니다.")

    def check_refs(refs, location):
        _strings(refs, location, result.errors)
        for ref in refs:
            if isinstance(ref, str) and ref not in evidence:
                result.errors.append(f"{location}: 존재하지 않는 근거 ID {ref}")

    for vid, venue in venues.items():
        _strings(venue["domains"], f"venues.{vid}.domains", result.errors)
        if not 1900 <= venue["year"] <= 9999:
            result.errors.append(f"venues.{vid}.year: 학회 연도를 확인하세요.")
        check_refs(venue["scope_evidence_ids"], f"venues.{vid}.scope_evidence_ids")
        if not venue["scope_evidence_ids"]:
            result.warnings.append(f"{vid}: 학회 범위를 뒷받침하는 근거가 없습니다.")
        for ref in venue["scope_evidence_ids"]:
            if isinstance(ref, str) and ref in evidence:
                source = sources.get(evidence[ref]["source_id"])
                if source and source["kind"] != "cfp":
                    result.errors.append(f"venues.{vid}: 학회 범위 근거 {ref}는 CFP 자료여야 합니다.")

    for i, claim in enumerate(method["claims"]):
        location = f"method.claims[{i}]"
        if not _shape(claim, CLAIM, location, result.errors):
            continue
        _choice(claim["status"], ("confirmed", "hypothesis", "unknown"),
                f"{location}.status", result.errors)
        check_refs(claim["evidence_ids"], f"{location}.evidence_ids")
        if claim["status"] == "confirmed":
            if not claim["evidence_ids"]:
                result.errors.append(f"{location}: 확인된 주장에는 검토한 근거가 필요합니다.")
            for ref in claim["evidence_ids"]:
                if isinstance(ref, str) and ref in evidence:
                    if evidence[ref]["review_status"] != "supports_claim":
                        result.errors.append(f"{location}: 근거 {ref}의 지지 여부가 확인되지 않았습니다.")
    result.warnings.append("URL의 실제 존재, 원문 위치와 주장 지지 여부는 자동 검증하지 않습니다.")
    return result


def empty_inputs() -> tuple[dict, dict]:
    method: dict[str, Any] = {
        "schema_version": 1, "id": "my-method", "name": "내 연구 방법",
        "is_example": False, "mechanism": None, "problem": None,
        "improvement_targets": [], "tradeoffs": [], "assumptions": [],
        "exclusion_conditions": [], "claims": [],
        "resources": {"hardware": [], "data": [], "code": [], "time_budget": None},
        "source_domains": [], "target_domains": [], "unknowns": [],
    }
    return method, {"schema_version": 1, "sources": [], "venues": [], "evidence": []}
