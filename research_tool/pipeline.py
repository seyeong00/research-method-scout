"""Search -> generate -> validate -> critique; keep artifacts even on failure."""

from datetime import datetime, timezone
import json
from pathlib import Path

from . import __version__
from .catalog import domain_names, field_guide
from .contracts import validate_generation, validate_review
from .draft import render_draft_report, revision_lines, revision_summary, validate_draft_plan
from .llm import parse_json
from .prompts import PROMPT_VERSION, messages
from .retrieval import retrieve
from .workspace import InputError


def write_json(path, value):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


class MoreInputNeeded(InputError):
    def __init__(self, message, questions):
        super().__init__(message)
        self.questions = questions


METHOD_QUESTIONS = {
    "mechanism": "방법이 실제로 어떤 작업을 어떻게 처리하나요?",
    "problem": "지금 해결하려는 병목은 무엇인가요?",
    "improvement_targets": "어떤 지표로 개선을 판단하나요?",
    "assumptions": "어떤 조건에서 이 방법이 효과를 낼 수 있나요?",
    "target_domains": "탐색할 분야가 있다면 알려 주세요. 분야를 열어 두려면 살펴볼 자료를 첨부하세요.",
}


def build_context(inspection, per_domain=3, query=None, history=None):
    retrieval = retrieve(inspection, query=query, per_domain=per_domain)
    if not inspection.corpus["sources"]:
        if not inspection.method["mechanism"]:
            raise MoreInputNeeded("추천에 사용할 작동 원리가 필요합니다.", [METHOD_QUESTIONS["mechanism"]])
        targets = domain_names(inspection.method["target_domains"])
        return {"basis": "draft", "method": inspection.method, "retrieval": retrieval,
                "field_catalog": field_guide(targets or None), "history": history or [],
                "warnings": inspection.warnings}
    missing = [key for key in METHOD_QUESTIONS if not inspection.method[key]]
    source_question = "대상 문제를 설명하는 논문 발췌문이나 연구 메모를 --source로 추가하거나 --corpus로 문헌 작업 폴더를 지정하세요."
    if missing:
        questions = [METHOD_QUESTIONS[key] for key in missing
                     if key != "target_domains" or inspection.corpus["evidence"]]
        if not inspection.corpus["evidence"]:
            questions.append(source_question)
        raise MoreInputNeeded("후보 생성에 필요한 입력이 없습니다: " + ", ".join(missing), questions)
    if not retrieval["evidence"]:
        questions = [source_question]
        if inspection.corpus["evidence"]:
            questions.insert(0, "대상 분야에서 일치하는 근거를 찾지 못했습니다. 분야를 확인하고 자료에 쓰인 표현을 --query로 지정해 보세요.")
        raise MoreInputNeeded("대상 분야에서 일치하는 근거를 찾지 못했습니다. 검색어 또는 자료를 보완하세요.", questions)
    # Include CFP evidence only for selected target-domain venues. Do not send full documents.
    domains = set(domain_names(inspection.method["target_domains"]))
    venues = [v for v in inspection.corpus["venues"] if domains.intersection(domain_names(v["domains"]))]
    scope_ids = {eid for v in venues for eid in v["scope_evidence_ids"]}
    source_map = {s["id"]: s for s in inspection.corpus["sources"]}
    scope = [{**e, "source": source_map[e["source_id"]]}
             for e in inspection.corpus["evidence"] if e["id"] in scope_ids]
    method_ids = {eid for c in inspection.method["claims"] for eid in c["evidence_ids"]}
    method_evidence = [{**e, "source": source_map[e["source_id"]]}
                       for e in inspection.corpus["evidence"] if e["id"] in method_ids]
    return {"method": inspection.method, "retrieval": retrieval,
            "field_catalog": field_guide(domains),
            "venues": venues, "venue_evidence": scope, "method_evidence": method_evidence,
            "history": history or [], "warnings": inspection.warnings}


def final_cards(generation, review, context):
    reviews = {r["candidate_id"]: r for r in review["reviews"]}
    sources = {e["source_id"]: e["source"] for e in context["retrieval"]["evidence"]
               + context["method_evidence"]}
    method = context["method"]
    cards = []
    for candidate in generation["candidates"]:
        report = reviews[candidate["id"]]
        holds = []
        if any(item["assessment"] != "compatible" for item in candidate["assumption_checks"]):
            holds.append("적용 조건에 미확인 또는 충돌 항목이 있습니다.")
        expected_conditions = set(method["assumptions"] + method["exclusion_conditions"])
        checked = {item["condition"] for item in candidate["assumption_checks"]}
        if expected_conditions - checked:
            holds.append("방법의 적용 조건 또는 제외 조건 검토가 누락되었습니다.")
        if any(candidate[key]["status"] != "supported" for key in ("problem", "importance")):
            holds.append("문제 또는 중요성의 근거가 확정되지 않았습니다.")
        if not any(sources[r["source_id"]]["kind"] == "paper" for r in candidate["related_work"]):
            holds.append("비교할 실제 선행 논문이 확보되지 않았습니다.")
        if method["unknowns"] or not any(method["resources"].values()):
            holds.append("사용자의 미확인 조건 또는 자원 정보를 보완해야 합니다.")
        if method["is_example"]:
            holds.append("가상 입력 예제입니다. 실제 연구 진행 근거가 아닙니다.")
        if report["required_changes"]:
            holds.append("비판 검토가 요구한 수정 사항이 남아 있습니다.")
        if candidate["status"] == "reject" or report["verdict"] == "reject":
            status = "reject"
        elif holds or candidate["status"] == "hold" or report["verdict"] == "hold":
            status = "hold"
        else:
            status = "proposed"
        cards.append({"candidate": candidate, "review": report,
                      "final_status": status, "program_checks": holds})
    return cards


def render_markdown(result):
    context = result["context"]
    if context.get("basis") == "draft":
        return render_draft_report(result)
    evidence = {e["id"]: e for e in context["retrieval"]["evidence"]
                + context["venue_evidence"] + context.get("method_evidence", [])}
    sources = {e["source_id"]: e["source"] for e in evidence.values()}
    cited = {}

    def references(ids):
        marks = []
        for eid in dict.fromkeys(ids):
            number = cited.setdefault(eid, len(cited) + 1)
            marks.append(f"[^{number}]")
        return "".join(marks)

    def source_title(source):
        title = source["title"]
        return f"[{title}](<{source['url']}>)" if source["url"] else title

    lines = ["# 적용 후보와 첫 실험", ""]
    if result["mode"] == "replay":
        lines += ["가상 자료와 수동 응답을 재생한 시연입니다. LLM을 호출하지 않았습니다.", ""]
    elif result["is_example"]:
        lines += ["가상 자료로 생성한 실험 제안입니다.", ""]
    lines += revision_summary(result)
    domains = [group["domain"] for group in context["retrieval"]["groups"]]
    if domains:
        lines += ["**탐색 분야** " + ", ".join(domains), ""]
    status = {"proposed": "실험 검토", "hold": "보류", "reject": "제외"}
    claim_status = {"supported": "근거 연결", "inference": "추론", "unknown": "미확인"}
    assumption = {"compatible": "충족", "unknown": "미확인", "conflict": "충돌"}
    exclusion = {"compatible": "해당 없음", "unknown": "미확인", "conflict": "해당"}
    for card in result["cards"]:
        c, r = card["candidate"], card["review"]
        evidence_status = card.get("revision", {}).get("evidence_status", card["final_status"])
        label = status[evidence_status]
        if "revision" in card:
            label = "기존 문헌 검토 · " + label
        lines += [f"## {c['title']}", "", f"**{label}** · {c['domain']} · `{c['id']}`", ""]
        lines += revision_lines(card, context)
        # Explain the decision that actually determined the status.
        notes = c["limitations"]
        note_refs = ""
        held_by_checks = evidence_status == "hold" and c["status"] == "proposed" and r["verdict"] == "proceed"
        review_status = {"proceed": "proposed", "hold": "hold", "reject": "reject"}[r["verdict"]]
        if held_by_checks:
            notes = card["program_checks"]
        elif r["issues"] and review_status == evidence_status:
            notes = r["issues"]
            note_refs = references(r["evidence_ids"])
        label = {"hold": "보류 이유", "reject": "제외 이유", "proposed": "실험 전 확인할 한계"}[evidence_status]
        if "revision" in card:
            label = "기존 문헌 검토 · " + label
        lines += [f"**{label}**{note_refs}", ""]
        lines.extend("- " + note for note in dict.fromkeys(notes))
        lines.append("")
        if "revision" in card:
            lines += ["**재검토 후 먼저 확인할 일** " + c["next_action"], ""]
        elif r["required_changes"] and (review_status == card["final_status"] or held_by_checks):
            action_label = "재검토 조건" if card["final_status"] == "reject" else "먼저 확인할 일"
            lines += [f"**{action_label}** " + r["required_changes"][0], ""]
        elif card["final_status"] != "reject" and not held_by_checks:
            lines += ["**다음 행동** " + c["next_action"], ""]
        for label, key in (("대상 문제", "problem"), ("중요성", "importance")):
            claim = c[key]
            lines.append(f"- **{label} · {claim_status[claim['status']]}** {claim['text']}{references(claim['evidence_ids'])}")
        lines.append(f"- **적용 이유** {c['transfer_rationale']}")
        for item in c["assumption_checks"]:
            label, values = (("제외 조건", exclusion) if item["condition"] in context["method"]["exclusion_conditions"]
                             else ("적용 조건", assumption))
            lines.append(f"- **{label} · {values[item['assessment']]}** {item['condition']} — "
                         f"{item['reason']}{references(item['evidence_ids'])}")
        for work in c["related_work"]:
            lines.append(f"- **선행 방법과의 차이** {work['difference']} · {source_title(sources[work['source_id']])}")

        if card["final_status"] == "reject":
            lines.append("")
            continue
        lines += ["", "### 첫 실험 계획", "", f"**가설** {c['hypothesis']}", ""]
        exp = c["experiment"]
        for key, label in (("workload", "대상"), ("baselines", "비교군"), ("variables", "바꿀 조건"),
                           ("metrics", "측정 지표"), ("procedure", "절차"), ("analysis", "분석"),
                           ("falsification", "반증 조건"), ("resources", "필요 자원")):
            value = exp[key]
            lines.append(f"- **{label}** " + (" · ".join(value) if isinstance(value, list) else value))
        if exp["ablation"]:
            lines.append(f"- **핵심 요소의 기여를 가르는 비교** {exp['ablation']}")
        lines.append("")

    if result["abstention_reasons"]:
        lines += ["## 제안을 보류한 이유", ""]
        lines += ["- " + reason for reason in result["abstention_reasons"]]
        lines += [""]
    missing = [g["domain"] for g in context["retrieval"]["groups"] if not g["hits"]]
    if missing:
        lines += ["**검색 근거가 없는 분야** " + ", ".join(missing), ""]
    if cited:
        lines += ["## 인용한 근거", ""]
        coverage = {"abstract": "초록", "excerpt": "발췌", "note": "메모", "full_text": "본문"}
        review = {"unreviewed": "의미 검토 전", "supports_claim": "등록 주장 지지", "contradicts_claim": "등록 주장과 상충"}
        for eid, number in cited.items():
            item = evidence[eid]
            source = item["source"]
            quote = " ".join(item["quote"].split())
            lines += [f"[^{number}]: “{quote}” · {item['locator']} · {coverage[source['coverage']]} · "
                      f"{review[item['review_status']]} · {source_title(source)}", ""]
    return "\n".join(lines) + "\n"


STAGE_PROGRESS = {
    "intake": "문서를 읽는 중입니다.",
    "draft_plan": "적용 분야를 탐색하고 첫 실험을 설계하는 중입니다.",
    "generation": "문헌을 바탕으로 적용 후보와 첫 실험을 정리하는 중입니다.",
    "review": "실험 계획을 검토하는 중입니다.",
    "revise_draft": "선택한 후보와 첫 실험을 다시 검토하는 중입니다.",
    "revise_evidence": "선택한 후보의 근거와 실험을 다시 검토하는 중입니다.",
}


class PipelineRun:
    """Record every stage of a single run in a new directory."""

    def __init__(self, output_dir, client, progress=None):
        self.output_dir, self.client = output_dir, client
        self.progress = progress
        self.mode = client.mode if client else "dry_run"
        self.manifest = {
            "tool_version": __version__, "prompt_version": PROMPT_VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(), "mode": self.mode,
            "input_fingerprint": None, "history_ids": [], "status": "running",
            "api_attempts": 0, "llm_executed": False, "calls": [],
        }
        if self.mode == "codex_exec":
            self.manifest["codex_exec_attempts"] = 0

    def __enter__(self):
        self.output_dir.mkdir(parents=True, exist_ok=False)
        return self

    def __exit__(self, exc_type, exc, traceback):
        if exc is not None:
            self.manifest.update(status="failed", error=str(exc))
        write_json(self.output_dir / "manifest.json", self.manifest)

    def invoke(self, stage, context, generation=None):
        request = messages(stage, context, generation)
        write_json(self.output_dir / f"{stage}.request.json", request)
        if self.client is None:
            self.manifest["status"] = "prepared"
            return None
        live = self.mode in ("live", "codex_exec")
        if live:
            if self.progress is not None:
                self.progress(STAGE_PROGRESS[stage])
            counter = "api_attempts" if self.mode == "live" else "codex_exec_attempts"
            self.manifest[counter] += 1
            # A transport may fail after the model has already seen the request.
            if not self.manifest["llm_executed"]:
                self.manifest["llm_executed"] = None
        completion = self.client.complete(stage, request)
        self.manifest["llm_executed"] = live
        self.manifest["calls"].append(completion.metadata)
        (self.output_dir / f"{stage}.response.txt").write_text(completion.content, encoding="utf-8")
        return parse_json(completion.content)


def plan_from_context(run, context):
    output_dir = run.output_dir
    run.manifest.update(input_fingerprint=context["retrieval"]["input_fingerprint"],
                        history_ids=[record["id"] for record in context["history"]])
    write_json(output_dir / "context.json", context)
    from_draft = context.get("basis") == "draft"
    generation = run.invoke("draft_plan" if from_draft else "generation", context)
    if run.client is None:
        return run.manifest
    result = {"result_version": 2 if from_draft else 1, "mode": run.mode, "is_example": context["method"]["is_example"],
              "llm_executed": run.manifest["llm_executed"], "context": context}
    if from_draft:
        validate_draft_plan(generation, context)
        result["cards"] = [{"candidate": c, "final_status": "hypothesis"} for c in generation["candidates"]]
        result["skipped_fields"] = generation["skipped_fields"]
    else:
        validate_generation(generation, context)
        write_json(output_dir / "generation.json", generation)
        review = {"reviews": []}
        if generation["candidates"]:
            review = run.invoke("review", context, generation)
            validate_review(review, generation, context)
        write_json(output_dir / "review.json", review)
        result["cards"] = final_cards(generation, review, context)
        result["abstention_reasons"] = generation["abstention_reasons"]
    write_json(output_dir / "result.json", result)
    (output_dir / "report.md").write_text(render_markdown(result), encoding="utf-8")
    run.manifest["status"] = "completed"
    return run.manifest


def run_pipeline(inspection, output_dir: Path, client=None, per_domain=3, query=None, history=None, *, progress=None):
    context = build_context(inspection, per_domain, query, history)
    with PipelineRun(output_dir, client, progress) as run:
        return plan_from_context(run, context)
