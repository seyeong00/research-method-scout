"""Chat Completions transport and explicitly labeled offline response replay."""

from dataclasses import dataclass
from http.client import HTTPException
import json
import os
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .workspace import InputError, _unique_keys


class LLMError(InputError):
    pass


def parse_json(text):
    def reject_constant(value):
        raise InputError(f"JSON에 허용되지 않는 상수: {value}")
    try:
        return json.loads(text, object_pairs_hook=_unique_keys, parse_constant=reject_constant)
    except (ValueError, TypeError, RecursionError) as exc:
        raise LLMError("유효한 JSON 응답이 아닙니다. 중복 키, 코드 블록과 NaN도 허용하지 않습니다.") from exc


@dataclass
class Completion:
    content: str
    metadata: dict


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ChatClient:
    mode = "live"

    def __init__(self, base_url, model, api_key="", max_tokens=6000, timeout=60):
        try:
            parsed = urlparse(base_url)
            localhost = parsed.hostname in ("localhost", "127.0.0.1", "::1")
            valid = parsed.scheme == "https" or (parsed.scheme == "http" and localhost)
            valid = valid and bool(parsed.hostname) and not any(
                (parsed.username, parsed.password, parsed.query, parsed.fragment))
            parsed.port  # Check malformed ports without including credentials in errors.
        except ValueError:
            valid = False
        if not valid:
            raise LLMError("LLM_BASE_URL에는 인증정보 없는 HTTPS URL 또는 로컬 HTTP URL이 필요합니다.")
        if not model.strip():
            raise LLMError("LLM_MODEL을 설정하세요.")
        if not localhost and not api_key.strip():
            raise LLMError("원격 API 호출에는 LLM_API_KEY가 필요합니다.")
        if not 1 <= max_tokens <= 32000 or not 1 <= timeout <= 300:
            raise LLMError("출력 한도는 1~32000토큰, 제한 시간은 1~300초여야 합니다.")
        self.endpoint = base_url.rstrip("/") + "/chat/completions"
        self.model, self.api_key = model, api_key
        self.max_tokens, self.timeout = max_tokens, timeout

    @classmethod
    def from_env(cls, max_tokens=6000, timeout=60):
        return cls(os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1"),
                   os.environ.get("LLM_MODEL", ""), os.environ.get("LLM_API_KEY", ""),
                   max_tokens, timeout)

    def complete(self, stage, messages):
        payload = {"model": self.model, "messages": messages,
                   "response_format": {"type": "json_object"},
                   "max_completion_tokens": self.max_tokens, "stream": False}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        request = Request(self.endpoint, data=json.dumps(payload).encode(), headers=headers, method="POST")
        started = time.monotonic()
        try:
            with build_opener(NoRedirect()).open(request, timeout=self.timeout) as response:
                raw = response.read(2_000_001)
        except HTTPError as exc:
            # Provider error bodies can echo credentials or private inputs. Never log them.
            status = exc.code
            exc.close()
            raise LLMError(f"LLM HTTP 오류 {status}. 모델·인증·한도·API 호환성을 확인하세요. 자동 재시도하지 않습니다.") from None
        except (URLError, TimeoutError, OSError, HTTPException):
            raise LLMError("LLM 연결 실패 또는 시간 초과입니다. 자동 재시도하지 않습니다.") from None
        if len(raw) > 2_000_000:
            raise LLMError("API 응답이 2 MB 한도를 넘었습니다.")
        try:
            body = parse_json(raw.decode("utf-8"))
            choice = body["choices"][0]
            message = choice["message"]
            if message.get("refusal"):
                raise LLMError("모델이 요청을 거부했습니다.")
            if choice["finish_reason"] != "stop":
                raise LLMError("모델 응답이 정상 종료되지 않았습니다. 토큰 한도나 응답 상태를 확인하세요.")
            content = message["content"]
            if not isinstance(content, str) or not content.strip():
                raise LLMError("모델이 텍스트 응답을 반환하지 않았습니다.")
            usage = body.get("usage") or {}
            if not isinstance(usage, dict):
                usage = {}
            safe_usage = {key: usage[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                          if type(usage.get(key)) is int and usage[key] >= 0}
            reported_model = body.get("model")
            reported_model = reported_model if isinstance(reported_model, str) else None
        except (KeyError, IndexError, TypeError, AttributeError, UnicodeError):
            raise LLMError("Chat Completions 응답 형식이 아닙니다.") from None
        return Completion(content, {
            "stage": stage, "mode": self.mode, "requested_model": self.model,
            "reported_model": reported_model, "usage": safe_usage,
            "elapsed_seconds": round(time.monotonic() - started, 3), "cost": None,
        })


class ReplayClient:
    mode = "replay"

    def __init__(self, path: Path, input_fingerprint: str):
        self.fixture = parse_json(path.read_text(encoding="utf-8"))
        if not isinstance(self.fixture, dict) or self.fixture.get("origin") != "handwritten_fixture":
            raise LLMError("재생 자료에는 origin: handwritten_fixture 표시가 필요합니다.")
        if self.fixture.get("input_fingerprint") != input_fingerprint:
            raise LLMError("재생 자료와 현재 입력의 해시가 다릅니다. 다른 입력에 예제 응답을 재사용할 수 없습니다.")
        if not isinstance(self.fixture.get("responses"), dict):
            raise LLMError("재생 자료의 responses가 없습니다.")

    def complete(self, stage, messages):
        if stage not in self.fixture["responses"]:
            raise LLMError(f"재생 자료에 {stage} 응답이 없습니다.")
        content = self.fixture["responses"][stage]
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        return Completion(content, {"stage": stage, "mode": self.mode,
                                    "origin": "handwritten_fixture", "usage": {},
                                    "elapsed_seconds": 0, "cost": None})
