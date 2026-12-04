"""Validate and present exploratory experiments derived from a method description."""

from .catalog import domain_name, domain_names
from .contracts import DRAFT_PLAN, validate_schema
from .workspace import InputError


def validate_draft_plan(plan, context):
    errors = validate_schema(plan, DRAFT_PLAN, "draft_plan")
    if errors:
        raise InputError("초안 추천 형식 오류:\n" + "\n".join(errors))

    method = context["method"]
    requested = set(domain_names(method["target_domains"]))
    allowed = requested or {f["name"] for f in context["field_catalog"]}
    if not requested and (not plan["candidates"] or plan["skipped_fields"]):
        raise InputError("자동 추천에는 선택한 분야의 실험 후보만 제시해야 합니다.")
    phrases = [method["mechanism"], method["problem"], *method["improvement_targets"],
               *method["tradeoffs"], *method["assumptions"], *method["exclusion_conditions"]]
    phrases = [" ".join(phrase.split()) for phrase in phrases if phrase]
    ids = set()
    covered = set()
    for item in plan["candidates"] + plan["skipped_fields"]:
        domain = domain_name(item["domain"])
        if domain not in allowed or domain in covered:
            raise InputError(f"허용 범위 밖이거나 중복된 추천 분야입니다: {domain}")
        covered.add(domain)
        item["domain"] = domain
    for candidate in plan["candidates"]:
        quote = " ".join(candidate["draft_quote"].split())
        if not any(quote in phrase for phrase in phrases):
            raise InputError("추천에 사용한 인용이 방법 설명에서 추출한 구절과 다릅니다.")
        if candidate["id"] in ids:
            raise InputError("중복 후보 ID: " + candidate["id"])
        ids.add(candidate["id"])
    if requested - covered:
        raise InputError("추천이나 보류 이유가 빠진 요청 분야: " + ", ".join(sorted(requested - covered)))


REVISION_LABELS = {"hold": "보류", "reject": "제외 제안", "revise": "실험안 검토"}


def revision_summary(result):
    ids = result.get("updated_candidate_ids", [])
    if not ids:
        return []
    labels = [f"{c['candidate']['domain']} (`{c['candidate']['id']}`)" for c in result["cards"]
              if c["candidate"]["id"] in ids]
    return ["**이번에 갱신한 후보** " + ", ".join(labels), ""]


def revision_lines(card, context):
    revision = card.get("revision")
    if not revision:
        return []
    lines = []
    status = {"accepted": "채택", "deferred": "보류", "rejected": "기각"}
    for record in context["history"]:
        if record["id"] in revision["decision_ids"]:
            lines += [f"**연구자 결정 · {status[record['status']]}** {record['reason']}", ""]
            if record["outcome"] != "아직 실험하지 않음":
                lines += [f"**관측 결과** {record['outcome']}", ""]
    lines += [f"**기존 후보 재검토 · {REVISION_LABELS[revision['verdict']]}** {revision['response']}", ""]
    if revision["alternative"]:
        lines += ["**같은 분야의 대안** " + revision["alternative"], ""]
    return lines


def render_draft_report(result):
    context = result["context"]
    cards = result["cards"]
    lines = ["# 추천 분야와 첫 실험", "", "초안 기반 제안입니다. 대상 분야의 병목과 개선 효과는 검증할 가설입니다.", ""]
    if result["is_example"]:
        lines += ["가상 예제 입력입니다.", ""]
    lines += revision_summary(result)
    if cards:
        lines += ["| 추천 분야 | 대상 문제 | 추천 이유 | 첫 실험 | 먼저 확인할 조건 |",
                  "| --- | --- | --- | --- | --- |"]
    for rank, card in enumerate(cards, 1):
        candidate = card["candidate"]
        experiment = f"{candidate['workload']} · {candidate['metric']}"
        cells = [candidate["domain"], candidate["problem"], candidate["rationale"], experiment, candidate["first_check"]]
        if "revision" in card:
            revision = card["revision"]
            cells[2] = REVISION_LABELS[revision["verdict"]] + " · " + revision["response"]
        cells = [" ".join(cell.split()).replace("|", r"\|") for cell in cells]
        cells[0] = f"[{rank}. {cells[0]}](#experiment-{rank})"
        lines.append("| " + " | ".join(cells) + " |")

    venues = {field["name"]: field["venues"] for field in context["field_catalog"]}
    for rank, card in enumerate(cards, 1):
        candidate = card["candidate"]
        lines += ["", f'<a id="experiment-{rank}"></a>', "",
                  f"## {rank}. {candidate['domain']} · {candidate['problem']}", "",
                  f"후보 ID `{candidate['id']}`", "", *revision_lines(card, context), "**방법 설명에서 가져온 구절**", "",
                  "> " + " ".join(candidate["draft_quote"].split()), ""]
        for key, label in (("hypothesis", "검증할 가설"), ("first_check", "착수 전 측정"),
                           ("workload", "실험 대상과 입력"), ("baseline", "비교군"),
                           ("controls", "고정할 조건"), ("metric", "측정 지표"), ("falsification", "반증 조건")):
            lines.append(f"- **{label}** {candidate[key]}")
        links = venues.get(candidate["domain"], {})
        if links:
            lines += ["", "관련 문헌을 찾을 학회 · " + " · ".join(f"[{k}]({v})" for k, v in links.items())]
    if result["skipped_fields"]:
        lines += ["", "## 이번에 실험을 제안하지 않은 분야", ""]
        lines.extend(f"- **{x['domain']}** {x['reason']}" for x in result["skipped_fields"])
    return "\n".join(lines) + "\n"
