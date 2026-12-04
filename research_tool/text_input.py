"""Turn a researcher's prose and optional excerpts into a validated workspace."""

from copy import deepcopy
import hashlib
from itertools import count
from pathlib import Path
import re
import tempfile

from .catalog import domain_names, field_guide
from .contracts import INTAKE, validate_schema
from .decisions import load_history
from .pipeline import MoreInputNeeded, PipelineRun, build_context, plan_from_context, write_json
from .prompts import MAX_PROMPT_CHARS
from .retrieval import fingerprint, method_query
from .workspace import InputError, Inspection, empty_inputs, inspect_workspace


def read_prose(stream, limit=MAX_PROMPT_CHARS):
    content = stream.read(limit + 1)
    if len(content) > limit:
        raise InputError("방법 설명과 첨부 자료가 80,000자를 넘습니다. 관련 부분만 발췌하세요.")
    return content


def _check(inspection):
    if not inspection.valid:
        raise InputError("입력 검사 실패:\n" + "\n".join(inspection.errors))
    return inspection


def _free_ids(prefix, existing):
    for number in count(1):
        key = f"{prefix}-{number}"
        if key not in existing:
            yield key


def _check_phrases(phrases, original, location):
    normalized = " ".join(original.split())
    for phrase in phrases:
        if phrase is not None and " ".join(phrase.split()) not in normalized:
            raise InputError(f"{location}: 모델이 입력에 없는 구절을 반환했습니다.")


def _method_from_text(draft, description):
    # Bibliographic text must never supply the researcher's measurements or resources.
    resources = draft["resources"]
    _check_phrases([
        draft["name"], draft["mechanism"], draft["problem"], *draft["improvement_targets"],
        *draft["tradeoffs"], *draft["assumptions"], *draft["exclusion_conditions"],
        *draft["source_domains"], *(claim["text"] for claim in draft["claims"]),
        *resources["hardware"], *resources["data"], *resources["code"], resources["time_budget"],
    ], description, "방법 설명")
    return {
        **draft, "name": draft["name"] or "연구 메모",
        "claims": [{**claim, "evidence_ids": []} for claim in draft["claims"]],
    }


def _import_excerpts(corpus, documents, extracted, example):
    ids = [item["document_id"] for item in extracted]
    if len(ids) != len(documents) or set(ids) != documents.keys():
        raise InputError("첨부 자료의 ID가 누락되거나 중복되었거나 입력과 다릅니다.")
    evidence_ids = _free_ids("text-quote", {e["id"] for e in corpus["evidence"]})
    for item in extracted:
        sid = item["document_id"]
        document = documents[sid]
        content, filename = document["text"], document["filename"]
        title, url = item["paper_title"], item["paper_url"]
        if (title is None) != (url is None):
            raise InputError(f"{filename}: 논문 출처에는 제목과 URL이 함께 필요합니다.")
        _check_phrases([title], content, filename)
        if url is not None:
            links = re.findall(r"""https?://[^\s<>"']+""", content, flags=re.IGNORECASE)
            # Allow trailing prose punctuation, but not a truncated DOI or query string.
            if not any(link.startswith(url) and not link[len(url):].strip(".,;:!?)]}") for link in links):
                raise InputError(f"{filename}: 논문 URL이 첨부 원문과 일치하지 않습니다.")
        kind = "paper" if url else "research_note"
        if example:
            kind = "synthetic"
        corpus["sources"].append({
            "id": sid, "title": title or filename, "url": url, "kind": kind,
            "coverage": "excerpt" if url else "note", "domains": domain_names(item["domains"]),
            "version": "local-sha256-" + hashlib.sha256(content.encode("utf-8")).hexdigest(),
        })
        for quote in item["quotes"]:
            pattern = r"\s+".join(re.escape(word) for word in quote.split())
            match = re.search(pattern, content)
            if match is None:
                raise InputError(f"{filename}: 인용 구절이 첨부 원문에 없습니다.")
            line = 1 + content.count("\n", 0, match.start())
            corpus["evidence"].append({
                "id": next(evidence_ids), "source_id": sid,
                "locator": f"{filename} 발췌 파일 {line}행", "quote": match.group(),
                "claim": match.group(), "review_status": "unreviewed",
            })


def _save_workspace(output_dir, method, corpus, contents):
    # Publish a reusable input directory only after all references and quotes pass.
    with tempfile.TemporaryDirectory(dir=output_dir) as staging:
        root = Path(staging) / "input"
        (root / "documents").mkdir(parents=True)
        for source in corpus["sources"]:
            sid = source["id"]
            source["content_path"] = f"documents/{sid}.txt"
            (root / source["content_path"]).write_text(contents[sid], encoding="utf-8")
        write_json(root / "method.json", method)
        write_json(root / "corpus.json", corpus)
        inspection = _check(inspect_workspace(root))
        root.rename(output_dir / "input")
    return inspection


def _followup_report(method, needed, queries):
    lines = ["# 연구 메모에서 이어갈 작업", ""]
    if method["is_example"]:
        lines += ["가상 예제 입력입니다.", ""]
    if method["mechanism"]:
        lines += ["입력에서 읽은 작동 원리", "", "> " + method["mechanism"], ""]
    lines += ["## 후보 검토에 필요한 정보", ""]
    lines += ["- " + question for question in needed.questions]
    if queries:
        lines += ["", "## 문헌을 찾을 때 쓸 검색어", ""]
        lines += ["- " + query for query in queries]
    if method["target_domains"]:
        lines += ["", "**탐색 분야** " + ", ".join(method["target_domains"])]
    for field in field_guide(method["target_domains"]):
        links = " · ".join(f"[{name}]({url})" for name, url in field["venues"].items())
        lines += ["", f"{field['name']} 문헌을 찾을 곳 · {links}"]
    if not method["target_domains"]:
        lines += ["", "분야와 대표 학회는 `python3 -m research_tool fields`에서 확인할 수 있습니다."]
    return "\n".join(lines) + "\n"


def run_text(description, source_paths, corpus_dir, output_dir, client=None, *,
             example=False, query=None, per_domain=3, history_paths=(), fields=(), progress=None):
    if not description.strip():
        raise InputError("연구 방법을 한 문장 이상 입력하세요.")
    remaining = MAX_PROMPT_CHARS - len(description)
    if remaining < 0:
        raise InputError("방법 설명이 80,000자를 넘습니다. 관련 부분만 발췌하세요.")
    if not 1 <= per_domain <= 20:
        raise InputError("분야별 근거 수는 1~20 사이여야 합니다.")
    method, empty_corpus = empty_inputs()
    digest = hashlib.sha256(description.strip().encode("utf-8")).hexdigest()
    method.update(id=f"method-{digest[:16]}", is_example=example)
    history = load_history(history_paths, method)
    library = (_check(inspect_workspace(corpus_dir, method=method)) if corpus_dir
               else Inspection(corpus=empty_corpus))
    ids = _free_ids("text-source", {s["id"] for s in library.corpus["sources"]})
    documents = {}
    for path in source_paths:
        with path.open(encoding="utf-8") as stream:
            content = read_prose(stream, remaining)
        remaining -= len(content)
        if not content.strip():
            raise InputError(f"{path.name}: 첨부 자료가 비어 있습니다.")
        documents[next(ids)] = {"filename": path.name, "text": content}
    available = sorted({d for s in library.corpus["sources"] for d in s["domains"]})
    requested = domain_names(fields)
    payload = {"description": description, "is_example": example,
               "documents": documents, "available_domains": available,
               "requested_domains": requested, "field_catalog": field_guide()}
    with PipelineRun(output_dir, client, progress) as run:
        (output_dir / "description.txt").write_text(description, encoding="utf-8")
        draft = run.invoke("intake", payload)
        if client is None:
            return run.manifest
        errors = validate_schema(draft, INTAKE, "intake")
        if errors:
            raise InputError("텍스트 정리 응답 검사 실패:\n" + "\n".join(errors))
        method.update(_method_from_text(draft["method"], description))
        corpus = deepcopy(library.corpus)
        _import_excerpts(corpus, documents, draft["sources"], example)
        targets = requested or method["target_domains"]
        if not targets:
            targets = sorted({d for s in corpus["sources"] if s["kind"] != "cfp" for d in s["domains"]})
        method["target_domains"] = domain_names(targets)
        contents = {sid: doc["content"] for sid, doc in library.documents.items()}
        contents.update({sid: doc["text"] for sid, doc in documents.items()})
        inspection = _save_workspace(output_dir, method, corpus, contents)
        write_json(output_dir / "intake.json", draft)
        run.manifest["input_fingerprint"] = fingerprint(inspection)
        if query is None:
            query = " ".join([method_query(method), *draft["search_queries"]]).strip()
        try:
            context = build_context(inspection, per_domain, query, history)
        except MoreInputNeeded as needed:
            report = _followup_report(method, needed, draft["search_queries"])
            (output_dir / "report.md").write_text(report, encoding="utf-8")
            run.manifest["status"] = "needs_input"
            return run.manifest
        if (requested or draft["method"]["target_domains"]) and context.get("basis") != "draft":
            context["one_candidate_per_field"] = True
        return plan_from_context(run, context)
