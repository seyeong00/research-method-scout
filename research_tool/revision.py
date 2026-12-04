"""Update selected cards in a completed report, preserving its other candidates and order."""

from .catalog import domain_name, field_guide
from .contracts import STAGE_SCHEMAS, validate_schema
from .decisions import load_history
from .llm import parse_json
from .pipeline import PipelineRun, render_markdown, write_json
from .workspace import InputError


def select_cards(cards, fields, decisions):
    by_id = {card["candidate"]["id"]: card for card in cards}
    if len(by_id) != len(cards):
        raise InputError("이전 보고서에 중복된 후보 ID가 있습니다.")
    domains = {cid: domain_name(card["candidate"]["domain"]) for cid, card in by_id.items()}
    missing = set(fields) - set(domains.values())
    if missing:
        raise InputError("이전 보고서에 후보가 없는 분야입니다: " + ", ".join(sorted(missing)))
    decided = set()
    for record in decisions:
        old = record["candidate"]
        cid = old["id"]
        if (cid not in by_id or domains[cid] != domain_name(old["domain"])
                or by_id[cid]["candidate"]["problem"] != old["problem"]):
            raise InputError(f"결정 파일의 후보가 이전 보고서와 일치하지 않습니다: {cid}")
        if fields and domains[cid] not in fields:
            raise InputError(f"결정 파일의 후보가 --field 범위 밖에 있습니다: {cid}")
        decided.add(cid)
    if fields:
        return [card for cid, card in by_id.items() if domains[cid] in fields]
    if decided:
        return [by_id[cid] for cid in by_id if cid in decided]
    return cards


def apply_update(card, update, draft, decision_ids):
    candidate = card["candidate"]
    evidence_status = card.get("revision", {}).get("evidence_status", card["final_status"])
    card["revision"] = {key: update[key] for key in ("verdict", "response", "alternative")}
    card["revision"]["decision_ids"] = decision_ids
    candidate["first_check" if draft else "next_action"] = update["first_check"]
    if update["revised_plan"]:
        plan = update["revised_plan"][0]
        candidate["hypothesis"] = plan["hypothesis"]
        if draft:
            candidate.update(plan["experiment"])
        else:
            candidate["experiment"] = plan["experiment"]
    verdict = update["verdict"]
    if draft:
        card["final_status"] = {"revise": "hypothesis", "hold": "hold", "reject": "reject"}[verdict]
    else:
        # Revising an experiment cannot clear the original evidence checks.
        card["revision"]["evidence_status"] = evidence_status
        card["final_status"] = evidence_status
        if verdict == "reject" or (verdict == "hold" and evidence_status != "reject"):
            card["final_status"] = verdict


def revise_report(parent, output_dir, client, fields, history_paths, progress=None):
    manifest_file = parent / "manifest.json"
    if manifest_file.is_file():
        manifest = parse_json(manifest_file.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("status") != "completed":
            raise InputError("완료된 실행의 보고서를 선택하세요.")
    result = parse_json((parent / "result.json").read_text(encoding="utf-8"))
    try:
        context = result["context"]
        method = context["method"]
        fingerprint = context["retrieval"]["input_fingerprint"]
        cards = result["cards"]
        history = load_history(history_paths, method)
        targets = select_cards(cards, fields, history)
    except (KeyError, TypeError, AttributeError) as exc:
        raise InputError("이전 보고서의 후보 또는 입력 정보가 올바르지 않습니다.") from exc
    if not targets:
        raise InputError("이전 보고서에 갱신할 후보가 없습니다.")
    # Older runs can lack input/. The result contains the method and evidence used for that report.
    history_by_id = {record["id"]: record for record in context.get("history", [])}
    history_by_id.update((record["id"], record) for record in history)
    context["history"] = list(history_by_id.values())
    selected_ids = [card["candidate"]["id"] for card in targets]
    relevant = [r for r in context["history"] if r["candidate"]["id"] in selected_ids]
    draft = context.get("basis") == "draft"
    stage = "revise_draft" if draft else "revise_evidence"
    request = {"method": method, "targets": targets, "researcher_decisions": relevant,
               "field_catalog": field_guide([c["candidate"]["domain"] for c in targets])}
    if not draft:
        request["evidence"] = (context["retrieval"]["evidence"] + context["venue_evidence"]
                               + context.get("method_evidence", []))

    with PipelineRun(output_dir, client, progress) as run:
        run.manifest.update(parent_run=str(parent), input_fingerprint=fingerprint,
                            updated_candidate_ids=selected_ids, history_ids=[r["id"] for r in relevant])
        write_json(output_dir / "context.json", context)
        answer = run.invoke(stage, request)
        if client is None:
            return run.manifest
        errors = validate_schema(answer, STAGE_SCHEMAS[stage], stage)
        if errors:
            raise InputError("갱신 응답 검사 실패:\n" + "\n".join(errors))
        updates = {row["candidate_id"]: row for row in answer["updates"]}
        if set(updates) != set(selected_ids) or len(updates) != len(answer["updates"]):
            raise InputError("선택한 후보마다 정확히 한 번씩 갱신해야 합니다.")

        for card in targets:
            cid = card["candidate"]["id"]
            decision_ids = [r["id"] for r in relevant if r["candidate"]["id"] == cid]
            apply_update(card, updates[cid], draft, decision_ids)

        result.update(mode=run.mode, llm_executed=True, parent_run=str(parent), updated_candidate_ids=selected_ids)
        report = render_markdown(result)
        (output_dir / "report.md").write_text(report, encoding="utf-8")
        write_json(output_dir / "result.json", result)
        run.manifest["status"] = "completed"
        return run.manifest
