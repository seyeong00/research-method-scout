"""Small JSON Schema subset shared by prompts and response validation."""

from .workspace import ID_PATTERN, InputError, _identifier


TEXT = {"type": "string", "minLength": 1}
IDENTIFIER = {**TEXT, "pattern": ID_PATTERN}
OPTIONAL_TEXT = {"type": ["string", "null"], "minLength": 1}


def array(items=TEXT, minimum=0, maximum=100):
    return {"type": "array", "items": items, "minItems": minimum, "maxItems": maximum}


def enum(*values):
    return {**TEXT, "enum": list(values)}


def obj(**properties):
    return {"type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


INTAKE = obj(
    method=obj(
        name=OPTIONAL_TEXT, mechanism=OPTIONAL_TEXT, problem=OPTIONAL_TEXT,
        improvement_targets=array(), tradeoffs=array(), assumptions=array(),
        exclusion_conditions=array(), source_domains=array(), target_domains=array(),
        claims=array(obj(text=TEXT, status=enum("hypothesis", "unknown"))),
        resources=obj(hardware=array(), data=array(), code=array(), time_budget=OPTIONAL_TEXT),
        unknowns=array(),
    ),
    sources=array(obj(document_id=TEXT, domains=array(), paper_title=OPTIONAL_TEXT,
                      paper_url=OPTIONAL_TEXT, quotes=array())),
    search_queries=array(maximum=5),
)
CLAIM = obj(text=TEXT, status=enum("supported", "inference", "unknown"), evidence_ids=array())
EXPERIMENT = obj(
    workload=TEXT, baselines=array(minimum=1), variables=array(minimum=1),
    metrics=array(minimum=1), procedure=array(minimum=1), analysis=TEXT,
    ablation=OPTIONAL_TEXT, falsification=TEXT, resources=array(minimum=1), confounders=array(minimum=1),
)
CANDIDATE = obj(
    id=IDENTIFIER, title=TEXT, domain=TEXT, problem=CLAIM, importance=CLAIM,
    transfer_rationale=TEXT,
    assumption_checks=array(obj(condition=TEXT, assessment=enum("compatible", "unknown", "conflict"),
                                reason=TEXT, evidence_ids=array()), minimum=1),
    related_work=array(obj(source_id=TEXT, difference=TEXT)),
    hypothesis=TEXT, experiment=EXPERIMENT, limitations=array(minimum=1),
    status=enum("proposed", "hold", "reject"), next_action=TEXT,
)
GENERATION = obj(candidates=array(CANDIDATE, maximum=3), abstention_reasons=array())
DRAFT_EXPERIMENT = obj(workload=TEXT, baseline=TEXT, controls=TEXT, metric=TEXT, falsification=TEXT)
DRAFT_CANDIDATE = obj(id=IDENTIFIER, domain=TEXT, problem=TEXT, draft_quote=TEXT, rationale=TEXT,
                      hypothesis=TEXT, first_check=TEXT, **DRAFT_EXPERIMENT["properties"])
DRAFT_PLAN = obj(candidates=array(DRAFT_CANDIDATE, maximum=3),
                 skipped_fields=array(obj(domain=TEXT, reason=TEXT)))
REVIEW = obj(reviews=array(obj(
    candidate_id=IDENTIFIER, verdict=enum("proceed", "hold", "reject"),
    issues=array(), required_changes=array(), evidence_ids=array(),
), maximum=3))
def revision_schema(experiment):
    return obj(updates=array(obj(
        candidate_id=IDENTIFIER, verdict=enum("revise", "hold", "reject"), response=TEXT,
        first_check=TEXT, revised_plan=array(obj(hypothesis=TEXT, experiment=experiment), maximum=1),
        alternative=OPTIONAL_TEXT,
    ), minimum=1, maximum=3))


STAGE_SCHEMAS = {"intake": INTAKE, "draft_plan": DRAFT_PLAN, "generation": GENERATION, "review": REVIEW,
                 "revise_draft": revision_schema(DRAFT_EXPERIMENT), "revise_evidence": revision_schema(EXPERIMENT)}


def validate_schema(value, schema, path="response") -> list[str]:
    errors = []
    kind = schema["type"]
    if kind == ["string", "null"]:
        if value is None:
            return []
        kind = "string"
    if kind == "object":
        if not isinstance(value, dict):
            return [f"{path}: 객체가 필요합니다."]
        required = schema["properties"]
        for key in required.keys() - value.keys():
            errors.append(f"{path}.{key}: 필수 항목이 없습니다.")
        for key in value.keys() - required.keys():
            errors.append(f"{path}.{key}: 허용하지 않는 항목입니다.")
        for key in required.keys() & value.keys():
            errors.extend(validate_schema(value[key], required[key], f"{path}.{key}"))
    elif kind == "array":
        if not isinstance(value, list):
            return [f"{path}: 목록이 필요합니다."]
        if not schema["minItems"] <= len(value) <= schema["maxItems"]:
            errors.append(f"{path}: 항목 수가 허용 범위를 벗어났습니다.")
        for i, item in enumerate(value):
            errors.extend(validate_schema(item, schema["items"], f"{path}[{i}]"))
    elif kind == "string":
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{path}: 비어 있지 않은 문자열이 필요합니다.")
        elif "enum" in schema and value not in schema["enum"]:
            errors.append(f"{path}: 허용 값 {schema['enum']} 중 하나가 필요합니다.")
        elif schema.get("pattern") == ID_PATTERN:
            _identifier(value, path, errors)
    return errors


def _raise(errors):
    if errors:
        raise InputError("모델 응답 검사 실패:\n" + "\n".join(errors))


def validate_generation(value, context):
    _raise(validate_schema(value, GENERATION))
    evidence = {e["id"]: e for e in context["retrieval"]["evidence"] + context["venue_evidence"]
                + context["method_evidence"]}
    source_ids = {e["source_id"] for e in context["retrieval"]["evidence"] + context["method_evidence"]}
    domains = {g["domain"]: {h["evidence_id"] for h in g["hits"]}
               for g in context["retrieval"]["groups"]}
    errors, seen = [], set()
    if not value["candidates"] and not value["abstention_reasons"]:
        errors.append("후보가 없으면 abstention_reasons가 필요합니다.")
    if context.get("one_candidate_per_field"):
        selected = [c["domain"] for c in value["candidates"]]
        if len(selected) != len(set(selected)):
            errors.append("요청한 분야마다 첫 실험을 한 개만 제안하세요.")
    for candidate in value["candidates"]:
        cid = candidate["id"]
        if cid in seen:
            errors.append(f"중복 후보 ID: {cid}")
        seen.add(cid)
        if candidate["domain"] not in domains:
            errors.append(f"{cid}: 요청하지 않은 분야입니다.")
        for claim in (candidate["problem"], candidate["importance"], *candidate["assumption_checks"]):
            for ref in claim["evidence_ids"]:
                if ref not in evidence:
                    errors.append(f"{cid}: 모델에 제공하지 않은 근거 ID {ref}")
            status = claim.get("status", claim.get("assessment"))
            if status in ("supported", "compatible") and not claim["evidence_ids"]:
                errors.append(f"{cid}: supported/compatible 판단에는 근거가 필요합니다.")
        if not set(candidate["problem"]["evidence_ids"]) & domains.get(candidate["domain"], set()):
            errors.append(f"{cid}: 해당 분야 문제를 뒷받침하는 검색 근거가 없습니다.")
        for related in candidate["related_work"]:
            if related["source_id"] not in source_ids:
                errors.append(f"{cid}: 모델에 제공하지 않은 선행 자료 {related['source_id']}")
    _raise(errors)


def validate_review(value, generation, context):
    _raise(validate_schema(value, REVIEW))
    expected = {c["id"] for c in generation["candidates"]}
    actual = [r["candidate_id"] for r in value["reviews"]]
    errors = []
    if set(actual) != expected or len(actual) != len(expected):
        errors.append("각 후보를 중복이나 누락 없이 정확히 한 번 검토해야 합니다.")
    evidence_ids = {e["id"] for e in context["retrieval"]["evidence"] + context["venue_evidence"]
                    + context["method_evidence"]}
    for review in value["reviews"]:
        if review["verdict"] != "proceed" and not review["issues"]:
            errors.append("보류·제외 판단에는 issues가 필요합니다.")
        if set(review["evidence_ids"]) - evidence_ids:
            errors.append("검토 응답에 제공하지 않은 근거 ID가 있습니다.")
    _raise(errors)
