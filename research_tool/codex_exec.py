"""Codex CLI transport for the research pipeline."""

import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time

from .contracts import STAGE_SCHEMAS
from .llm import Completion, LLMError


class CodexExecClient:
    mode = "codex_exec"

    def __init__(self, timeout=300):
        if not 1 <= timeout <= 300:
            raise LLMError("Codex 단계별 제한 시간은 1~300초여야 합니다.")
        self.timeout = timeout

    def complete(self, stage, messages):
        schema = STAGE_SCHEMAS[stage]
        instructions, data = messages
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="research-codex-") as directory:
            root = Path(directory)
            schema_path = root / "schema.json"
            output = root / "answer.json"
            schema_path.write_text(json.dumps(schema), encoding="utf-8")
            command = [
                "codex", "exec", "--sandbox", "read-only", "--ephemeral", "--skip-git-repo-check",
                "--disable", "shell_tool", "-c", 'web_search="disabled"',
                "--output-schema", str(schema_path), "--output-last-message", str(output), "-",
            ]
            prompt = (instructions["content"] + "\n도구 호출 없이 아래 입력 JSON만 사용하라.\n\n"
                      + data["content"]).encode("utf-8")
            try:
                process = subprocess.Popen(command, cwd=root, stdin=subprocess.PIPE,
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                           start_new_session=os.name == "posix")
            except FileNotFoundError:
                raise LLMError("codex 실행 파일을 찾을 수 없습니다. Codex CLI 설치와 PATH를 확인하세요.") from None
            try:
                process.communicate(prompt, timeout=self.timeout)
            except subprocess.TimeoutExpired:
                raise LLMError(f"codex exec가 단계 제한 시간 {self.timeout}초를 초과했습니다.") from None
            finally:
                if process.poll() is None:
                    # The npm launcher can have a separate native Codex child.
                    if os.name == "posix":
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    else:
                        process.kill()
                    process.wait()
            if process.returncode:
                raise LLMError(f"codex exec 종료 코드 {process.returncode}. "
                               "codex login status와 같은 환경에서의 codex exec 실행을 확인하세요.")
            if not output.is_file():
                raise LLMError("codex exec가 최종 응답 파일을 생성하지 않았습니다.")
            with output.open("rb") as handle:
                raw = handle.read(2_000_001)
            if len(raw) > 2_000_000:
                raise LLMError("Codex 응답이 2 MB 한도를 넘었습니다.")
            content = raw.decode("utf-8")
            if not content.strip():
                raise LLMError("codex exec의 최종 응답이 비어 있습니다.")
        return Completion(content, {"stage": stage, "mode": self.mode, "usage": {},
                                    "elapsed_seconds": round(time.monotonic() - started, 3), "cost": None})
