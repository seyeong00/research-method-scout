"""Deterministic, local evidence retrieval; scores are lexical, not scientific."""

import hashlib
import json
import re

from .catalog import domain_name, domain_names
from .workspace import InputError, Inspection


def fingerprint(inspection: Inspection) -> str:
    value = {"inputs": inspection.input_hashes,
             "documents": {key: doc["sha256"] for key, doc in inspection.documents.items()}}
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+|[가-힣]+", text.lower())
    # Korean character bigrams tolerate particles without a morphology dependency.
    result = set(words)
    for word in words:
        if re.fullmatch(r"[가-힣]+", word):
            result.update(word[i:i + 2] for i in range(len(word) - 1))
    return result


def method_query(method):
    return " ".join([method["mechanism"] or "", method["problem"] or "",
                     *method["improvement_targets"], *method["assumptions"]])


def retrieve(inspection: Inspection, query=None, per_domain=3) -> dict:
    if not inspection.valid:
        raise InputError("입력 검사 실패:\n" + "\n".join(inspection.errors))
    if not 1 <= per_domain <= 20:
        raise InputError("분야별 근거 수는 1~20 사이여야 합니다.")
    method = inspection.method
    if query is None:
        query = method_query(method)
    query_tokens = tokens(query)
    sources = {s["id"]: s for s in inspection.corpus["sources"]}
    source_domains = {sid: set(domain_names(s["domains"])) for sid, s in sources.items()}
    labels = {}
    for domain in method["target_domains"]:
        labels.setdefault(domain_name(domain), domain)
    groups, selected = [], {}
    for name, domain in labels.items():
        ranked, seen = [], set()
        for evidence in inspection.corpus["evidence"]:
            source = sources[evidence["source_id"]]
            if name not in source_domains[source["id"]] or source["kind"] == "cfp":
                continue
            words = tokens(" ".join([source["title"], evidence["claim"], evidence["quote"]]))
            overlap = sorted(query_tokens & words)
            if not overlap:
                continue
            score = len(overlap) / max(1, len(query_tokens))
            ranked.append((score, evidence["id"], overlap, evidence, source))
        hits = []
        for score, eid, overlap, evidence, source in sorted(ranked, key=lambda x: (-x[0], x[1])):
            # Collapse duplicate quotations even if they have different evidence IDs.
            signature = (source["url"] or source["id"], source["version"],
                         " ".join(evidence["quote"].split()))
            if signature in seen:
                continue
            seen.add(signature)
            hits.append({"evidence_id": eid, "score": round(score, 4), "matched_terms": overlap})
            selected[eid] = {**evidence, "source": source}
            if len(hits) == per_domain:
                break
        groups.append({"domain": domain, "hits": hits,
                       "status": "found" if hits else "no_matching_evidence"})
    return {
        "query": query, "algorithm": "word-and-korean-bigram-overlap-v1",
        "per_domain": per_domain, "groups": groups, "evidence": list(selected.values()),
        "input_fingerprint": fingerprint(inspection),
        "limitations": "로컬 등록 근거의 문자열 검색입니다. 의미적 적용 가능성과 중요성 점수가 아닙니다.",
    }
