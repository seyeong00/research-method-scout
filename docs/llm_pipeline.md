# 모델 설정과 결과 기록

## 실행 방식

| 선택 | 설정과 용도 |
| --- | --- |
| `--codex-exec` | 설치하고 로그인한 Codex CLI(명령줄 프로그램)의 모델을 사용한다. 각 단계는 읽기 전용 임시 폴더에서 실행한다. |
| `--live` | Chat Completions 호환 API를 사용한다. `LLM_MODEL`과 원격 서버 인증용 `LLM_API_KEY`를 환경 변수로 설정한다. 기본 주소는 `https://api.openai.com/v1`이고 `LLM_BASE_URL`로 바꿀 수 있다. |
| `--dry-run` | 첫 요청을 파일로 저장한다. `ask`는 텍스트 정리 요청을, 입력 작업 폴더를 읽는 `run`은 초안 추천 또는 문헌 기반 후보 생성 요청을 저장한다. 이전 보고서 폴더를 읽는 `run`은 초안 기반이면 `revise_draft.request.json`, 문헌 기반이면 `revise_evidence.request.json`에 갱신 요청을 저장한다. LLM 호출은 0회다. |
| `run --replay 파일` | 입력·원문 해시가 일치하는 가상 예제에서 수동 응답을 재생한다. |

모델 호출을 시작할 때 터미널의 표준 오류 출력에 현재 단계를 한 줄로 표시한다. `--timeout`은 각 호출에 적용되며 1~300초로 지정할 수 있다. 기본값은 Codex 실행 300초, HTTP API 60초다. HTTP API에서는 `--max-output-tokens`로 호출당 출력 한도를 조절한다(기본 6000, 최대 32000). 서버는 JSON 객체 응답과 `max_completion_tokens`를 지원해야 한다. 로컬 HTTP 서버는 루프백 주소에서 키 없이 사용할 수 있다. 환경 변수는 실행 전에 설정한다. [API 요청 형식](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create) · [Codex 비대화형 실행](https://developers.openai.com/codex/noninteractive/)

## 어떤 자료가 모델로 가는가

1. `ask`의 첫 호출에는 연구 메모, `--source`로 첨부한 텍스트 전문, 기존 문헌 폴더의 분야 이름, 내장 분야 목록과 `--field`로 선택한 범위가 들어간다. 코드가 추출한 조건과 인용을 각각 원래 메모와 발췌문에서 확인한다. 작동 원리를 읽을 수 없거나 문헌 기반 검토에 필요한 입력이 부족하면 `needs_input` 상태로 질문과 검색어를 제시하고, 탐색 분야에 등록된 학회 링크를 함께 보여준다.
2. 초안만 주면 두 번째 호출(`draft_plan`)에서 모델이 방법 프로필과 분야 목록, 지정한 이전 결정을 보고 분야와 실험을 함께 고른다. 코드는 인용이 방법 구절에 있는지, 각 요청 분야에 실험 또는 생략 이유가 있는지 확인한다. 보고서에는 비교표와 실험 상세를, `result.json`에는 외부 검증 전 가설(`hypothesis`)로 기록한다.
3. 문헌 기반 후보 생성에는 방법 프로필, 해당 분야에서 검색된 근거 구절과 출처, 등록된 학회의 모집 안내, 기존 주장에 연결된 근거, 사용자가 지정한 이전 결정이 들어간다. 내장 목록에서 해당 분야의 학회와 워크로드도 설계 예시로 전달한다. 인용 검사는 원문이 등록된 근거 ID를 대조한다. 검색은 제공된 자료에서 영문 단어와 한글 단어·인접 두 글자의 일치를 사용한다. `--query`로 검색어를, `--per-domain`으로 분야별 근거 수를 조절한다.
4. 문헌 기반 실행에서 모델이 최대 세 후보의 적용 근거와 첫 비교 실험을 작성한다. 후보가 있으면 근거의 충분성, 전제 충돌, 실험의 판별력과 자원을 다시 검토한다. 코드가 근거 참조와 필수 조건을 검사하고 최종 제안·보류·제외 상태를 정한다. 초안만 사용하는 `ask`는 최대 2회, 저장된 초안 입력을 재사용하는 `run`은 1회 호출한다. 문헌 기반 실행은 각각 최대 3회와 2회다.

## 무엇을 읽고 재사용하는가

- `report.md`에서 후보별 판단과 다음 행동을 먼저 본다. 검토할 후보에는 첫 실험의 가설·비교군·지표·반증 조건을, 제외 후보에는 제외 이유와 관련 근거를 제시한다. `result.json`에는 원래 실험안, 한계, 검토 의견과 요구한 수정 사항을 보관한다.
- `ask` 실행의 `description.txt`에 답을 덧붙여 `--file`로 다시 입력할 수 있다. 저장된 `input/`은 다음 `--corpus`에 쓸 수 있다. [입력 형식](input_format.md)
- `context.json`은 사용한 자료와 입력 경고, 단계별 요청·응답 파일은 모델에 주고받은 내용이다. `manifest.json`에 완료·실패 상태, 모드, 호출 시도 횟수와 시간을 기록한다. HTTP 응답에 있는 토큰 사용량을 기록하며 비용 미집계 값은 `null`이다. 호출 실패 시 오류를 기록하고 종료한다.

### 기존 보고서 갱신

`run runs/first --codex-exec --history 결정파일 --output-dir runs/second`는 이전 보고서에 저장된 방법·근거와 결정 기록을 사용해 선택한 후보를 한 번의 모델 호출로 갱신한다. 새 보고서에는 전체 후보가 기존 순서대로 담긴다. `--query`, `--per-domain`, `--replay`는 입력 작업 폴더로 실행할 때만 쓸 수 있다.

결정 파일의 후보 ID, 분야, 대상 문제는 이전 보고서의 후보와 일치해야 한다. `--field`는 해당 분야의 기존 후보를, `--history`만 지정하면 결정 파일이 가리키는 후보를 선택한다. 두 옵션을 함께 쓸 때 결정 파일은 선택한 분야에 속해야 한다. 둘 다 생략하면 전체 후보를 재검토한다. 갱신된 폴더도 다음 `decide`와 `run`의 입력이 된다. `manifest.json`에는 이전 실행 경로와 갱신한 후보 ID가 기록된다. [생성·검토·갱신 예시](../README.md)

### 오프라인 예제 재현

저장소 루트에서 다음 명령을 실행하면 저장된 응답으로 보고서(`runs/demo/report.md`)를 재현하고 후보에 대한 결정을 기록할 수 있다. 마지막 명령은 그 결정을 포함한 모델 요청을 미리 저장한다. 세 명령 모두 LLM 호출은 0회다.

```bash
python3 -m research_tool run examples/demo \
  --replay examples/demo/responses.json \
  --output-dir runs/demo
python3 -m research_tool decide runs/demo --candidate db-reuse --status deferred \
  --reason "적용 조건을 확인한 뒤 재검토" --output runs/decisions/db-reuse.json
python3 -m research_tool run examples/demo --dry-run --history runs/decisions/db-reuse.json \
  --output-dir runs/demo-with-history
```

`decide`는 상태 `accepted`, `rejected`, `deferred`와 연구자의 이유를 기록한다. 파일럿 관측은 `--outcome`에 적는다. `--history`는 같은 방법 ID와 같은 입력 유형(실제 연구 또는 가상 예제)의 결정 파일을 한 번에 최대 20개까지 받는다.
