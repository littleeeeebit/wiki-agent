# GPT-6.3 Astra → GPT-5.6 Luna 라우팅 방어 명세

`gpt-6.3-astra`를 선택했음에도 서버가 무통보로 `gpt-5.6-luna`에 라우팅하면서 `gpt-6.3-astra` 쿼터를 차감하는 현상(참고: `Armancollab/gpt-6-3-astra-routing-evidence`, `openai/codex#69123`, `#69605`, `#67455`, `#69659`, `#64618`)을 구독 환경 안에서 탐지·차단·우회·예방하기 위한 구현 명세다.

전제 제약:

- 유료 Platform API(`OPENAI_API_KEY`) 전환은 비용 문제로 사용하지 않는다.
- OpenAI 고객지원 문의·수동 에스컬레이션에 의존하지 않는다.
- 클라이언트에서 서버 내부 라우터를 직접 바꿀 수 없으므로, 사전·실행 중 오디오 검증, 자동 대기/대체 모델 라우팅, 일반 Codex 전송 차단, 재플래그 예방 가드로 쿼터 기만을 원천 봉쇄한다.

## 1. 적용 범위

1. `wiki-agent` 앱 전체: 채팅, 작업(`work`), 계획, 리팩터링, PR 리뷰 루프(`loop`) 등 `ChatSession`을 거치는 모든 `codex:gpt-6.3-astra` 실행 경로.
2. 평소 직접 쓰는 일반 Codex CLI / 데스크톱 앱: 유저 전역 `~/.codex/hooks.json`의 `UserPromptSubmit` 훅.

두 경로는 하나의 공유 상태 파일과 단일 백그라운드 감시기를 공유해 중복 프로브를 막는다.

## 2. 구현 전 1회 실측 확인 (필수 선행 단계)

구현을 시작하기 전에 로컬에 설치된 공식 `codex` 바이너리로 `codex app-server`의 `localAudio` 프로브 동작을 1회 실측한다.

1. 0.1초 무음 PCM `.wav` 임시 파일을 생성해 `codex app-server`(`turn/start`, `model="gpt-6.3-astra"`, `effort="low"`, `input=[{"type": "localAudio", "path": ...}, {"type": "text", "text": "ok"}]`)로 보낸다.
2. 환경변수 `WIKI_ASTRA_PROBE=1`을 넣어 자가 프로브가 훅을 재귀 호출하지 않도록 한다.
3. 성공 응답 형식과 `Audio input is not supported` 실패 응답이 JSON-RPC `error`로 오는지, `turn/completed` 또는 `error` 알림 이벤트로 오는지 실제 포맷을 확인하고 파서를 그 포맷에 맞춘다.
4. 프로브용 임시 스레드가 사용자 세션 목록을 오염시키지 않도록 `ephemeral` 옵션 또는 스레드 정리 방법이 있으면 적용한다.

## 3. 핵심 공유 모듈: `tool/agent/astra_guard.py`

`tool/agent/` 파이프라인에 위치하며, `tool/lint.py`의 `PIPELINES` 규칙을 지키기 위해 `agent`와 `common`만 import한다. 외부(`tool/main/*`, `tool/astra_guard_hook.py`)에서 쓰는 공개 심볼은 `tool/agent/__init__.py`의 `__all__`로 노출한다.

### 3.1 상태 모델 및 공유 저장소

- 상태 파일: `common.paths.DATA / "astra-guard.json"` (원자적 `common.swap` 쓰기 + 크로스 프로세스 파일 락).
- 설정 파일: `common.paths.DATA / "astra-guard-settings.json"` (`common.settings.saved` 사용).
- 상태 값:
  - `healthy`: 최근 오디오 프로브 통과 (`checked_at` 기준 5분 TTL 캐시).
  - `degraded_luna`: 오디오 프로브에서 `Audio input is not supported` (대소문자 무관, 오디오 미지원 에러 패턴) 확인됨.
  - `degraded_unverified`: 타임아웃·네트워크·5xx 등 애매한 오류로 1회 짧은 재시도(3~5초) 후에도 통과하지 못함. 안전 우선 정책(Fail-Closed)에 따라 `degraded_luna`와 동일하게 차단/우회 발동.
- 기록 필드: `status`, `reason`, `checked_at` (epoch), `expires_at` (healthy TTL 300초), `next_probe_at` (degraded 시 +180초), `probe_in_flight` (단일 비행 락/스탬프), `watcher_pid`.

### 3.2 오디오 프로브 및 판정 규칙

- 프로브 입력: 코드 내 바이트로 즉시 생성 가능한 0.1초 무음 RIFF/WAVE PCM(16kHz mono 16-bit) 임시 파일 (프로브 종료 시 삭제).
- 싱글 플라이트(Single-flight): 동시에 여러 세션이나 훅이 검사를 요청하면 락으로 1회만 프로브를 실행하고 결과를 공유한다.
- 판정:
  1. `localAudio` 턴이 정상 응답(`turn/completed` 무오류 또는 정상 `delta`/`done`) → `healthy` (5분 캐시).
  2. `audio input is not supported` 계열 오류 → 즉시 `degraded_luna` (재시도 없이 확정).
  3. 그 외 애매한 오류(타임아웃, 연결 종료, 5xx, capacity 오류 등) → 3~5초 대기 후 정확히 1회 재시도. 여전히 미통과 시 `degraded_unverified` 확정(Fail-Closed).

### 3.3 검사 타이밍

1. 세션 시작/턴 시작 전: `gpt-6.3-astra` 요청 시 공유 상태를 읽는다. 5분 이내 `healthy`면 프로브 없이 즉시 통과한다. 만료되었거나 상태가 없으면 오디오 프로브 1회를 실행한다.
2. 실행 중 이상 징후 감지 시 즉시 캐시 무효화 + 재검사:
   - `at capacity` / `server_overloaded` 계열 오류 발생 시.
   - 추론 토큰 절벽 급락 감지 시: 요청 effort가 `high`, `xhigh`, `max`, `ultra` 중 하나이고, 완료된 턴의 `out >= 500`인데 `reasoning / out < 0.08` 또는 `reasoning <= 20`인 경우 (`openai/codex#69605` 실측 근거).
3. 백그라운드 3분 재검사: 상태가 `degraded_luna` 또는 `degraded_unverified`인 동안 180초(3분) 간격으로 오디오 프로브를 실행한다. 프로브가 `healthy`로 돌아오면 즉시 상태를 갱신하고 대기 중인 세션/워처를 깨운다.

### 3.4 Codex 동시 실행 제한 (재플래그 예방)

- `astra_guard.py`에 설정 가능한 동시성 제한기(기본 최대 1개, 허용 범위 1~10)를 둔다.
- `ChatSession`에서 Codex 턴이 실행될 때 슬롯을 획득하고 턴 종료/중단(`finally`) 시 반드시 반납한다.
- 대기 중에는 `halt` / `end` 신호로 즉시 취소 가능해야 하며, 대기 사유를 한국어 `tool` 이벤트로 알린다.

## 4. `wiki-agent` 앱 동작

### 4.1 설정 스키마 및 API

기본 설정값:

```json
{
  "enabled": true,
  "mode": "wait",
  "fallback_model": "",
  "fallback_effort": "high",
  "max_codex_concurrent": 1
}
```

- `mode`:
  - `"wait"`: 3분 간격 오디오 검사 대기 후 진짜 `gpt-6.3-astra` 복구 시 자동 재개.
  - `"fallback"`: 설정된 `fallback_model` + `fallback_effort`로 자동 전환하고, 백그라운드 3분 오디오 검사로 복구되면 바로 다음 턴부터 `gpt-6.3-astra`로 자동 복귀.
  - `mode == "fallback"`인데 `fallback_model`이 비어 있거나 사용 불가하면 안전하게 `"wait"` 모드로 동작한다(열화된 Astra로 절대 그냥 보내지 않는다).
- 서버 라우트 (`tool/main/app.py`):
  - `GET /api/astra-guard/settings`
  - `POST /api/astra-guard/settings` (엄격 검증: `enabled: StrictBool`, `mode: Literal["wait", "fallback"]`, `fallback_model: str`, `fallback_effort: str`, `max_codex_concurrent: StrictInt` 1~10; `fallback_model`이 비어 있지 않으면 `channels`에 등록된 유효 모델인지 검증).
  - `GET /api/astra-guard/status` (현재 상태, 사유, 마지막 검사 시각, 다음 재검사 시각 반환).
  - `POST /api/astra-guard/probe` (수동 즉시 재검사 트리거 후 최신 상태 반환).
  - 위 쓰기 경로들을 `tool/main/app.py`의 `machine_settings` 집합에 등록해 독립 설정 창(`SettingsWindow`)에서 `X-Project` 없이 저장 가능하게 한다.

### 4.2 설정 UI (`web/src/components/Settings.tsx`, `web/src/lib/api.ts`)

기존 설정 화면 패턴(`Part`, `Row`, `Settings.tsx`의 일괄 저장 흐름)에 맞춰 `GPT-6.3 Astra 보호` 섹션을 추가한다.

- 보호 활성화 토글
- 대응 모드 선택 (`3분 간격 오디오 검사 후 자동 재개` / `설정된 대체 모델로 자동 전환`)
- 대체 모델 + 추론 강도 선택기 (`options.models`, `effortPicker` 재사용; `codex:gpt-6.3-astra` 자기 자신은 제외)
- Codex 최대 동시 실행 수 입력 (기본 `1`, 1~10)
- 현재 상태 표시(정상 / 5.6 Luna 우회 감지 / 검증 실패) + 마지막 검사 시각 + `지금 다시 검사` 버튼

### 4.3 `ChatSession` 통합 (`tool/agent/chat_session.py`, `tool/agent/chat_busy.py`)

대상 판별: 원래 요청된 모델(`intended_model`)이 `codex:gpt-6.3-astra`인 모든 세션.

1. 턴 시작 전 게이트:
   - `guard.ensure_ready(halt)`로 현재 상태를 확인한다.
   - `healthy`인 경우:
     - 직전 턴이 `fallback` 모델에서 실행됐다면(`_fallback_active`), 원래 `codex:gpt-6.3-astra` + 원래 `effort`로 자동 복귀하고 최근 대화 맥락 인계 블록을 붙여 턴을 실행한다.
     - 사용자에게 한국어 안내 이벤트를 남긴다(`GPT-6.3 Astra 정상 복구 확인 — 6.3 Astra로 자동 복귀한다`).
   - `degraded_luna` 또는 `degraded_unverified`인 경우:
     - `mode == "wait"` (또는 유효한 `fallback_model` 없음):
       - 한국어 상태 이벤트를 내보내고(`GPT-6.3 Astra가 5.6 Luna로 우회(또는 검증 실패)되어 3분마다 오디오 검사를 돌리며 대기한다`), 3분 주기로 재검사하면서 `healthy`가 될 때까지 대기한다(`halt`/`end` 시 즉시 중단).
       - 복구되면 원래 턴을 이어서 실행한다.
     - `mode == "fallback"` (유효한 `fallback_model` 설정됨):
       - 백그라운드 3분 오디오 감시기가 돌도록 보장한다.
       - 세션의 실제 실행 모델을 `fallback_model`/`fallback_effort`로 전환하고(`_fallback_active = True`), 한국어 안내 이벤트를 남긴다(`GPT-6.3 Astra 이상 감지 — 설정된 대체 모델(<model>)로 전환해 계속 진행한다`).
       - 전환된 턴의 메타(`event.meta["actual_model"]`, `event.meta["fallback_from"]`)에 실제 실행 모델 정보를 기록한다.
2. 대화 맥락 인계 (Context Handoff):
   - `ChatSession`은 최근 완료된 `(user, assistant)` 턴들을 bounded buffer(예: 최근 6턴, 총 문자 수 상한 약 12,000자)로 보관한다.
   - `gpt-6.3-astra → fallback` 또는 `fallback → gpt-6.3-astra`로 공급자/모델이 전환되는 첫 턴에, 직전 대화 흐름을 정리한 컨텍스트 블록을 프롬프트 앞에 자동으로 첨부한다.
   - 프로바이더별 `session_id`를 분리 보관하거나 전환 시 안전하게 새 스레드를 열어 문맥 손실 없이 이어가게 한다.
3. 실행 중 이상 징후 연동 (`chat_busy.py` + `chat_session.py`):
   - `chat_busy.patiently`에서 `gpt-6.3-astra` 턴이 `BUSY`(`at capacity` / `server_overloaded`)로 거절되면, 기존처럼 30~600초 무한 재시도 루프를 돌리지 않고 즉시 `AstraGuard` 캐시를 무효화한 뒤 오디오 프로브를 실행한다.
   - 프로브가 `degraded_*`이면 즉시 설정된 모드(`wait` 3분 대기 또는 `fallback` 대체 모델 전환)로 핸드오프한다. 프로브가 `healthy`로 나오더라도 capacity 재시도는 과도한 연타를 피하도록 백오프를 존중한다.
   - 정상 완료된 `gpt-6.3-astra` 턴의 토큰 사용량(`used["out"]`, `used["reasoning"]`)이 추론 절벽 조건에 해당하면 캐시를 무효화하고 즉시 재검사를 트리거해, 실제로 Luna로 떨어졌다면 다음 턴(또는 즉시 경고)에 반영한다.

### 4.4 PR 리뷰 루프 (`tool/main/loop.py`)

- `mode == "fallback"`일 때 PR 리뷰 루프 역시 `ChatSession`의 자동 전환 규칙을 그대로 따른다.
- 리뷰 턴이 대체 모델로 실행된 경우, 리뷰 결과 메타데이터·기록·로그에는 실제 리뷰를 수행한 모델(`actual_model`)을 저장한다. 대체 모델이 수행한 리뷰를 `gpt-6.3-astra`로 거짓 기록하지 않는다.

## 5. 일반 Codex CLI / 데스크톱 앱 보호

### 5.1 훅 스크립트: `tool/astra_guard_hook.py`

- 유저 전역 `~/.codex/hooks.json`의 `UserPromptSubmit` 이벤트에 등록한다(`tool/apply.py`의 `configure`, `wiring_drift` 및 관련 테스트 동기화).
- `.wiki/adapter.toml`이 없는 일반 폴더에서도 동작해야 한다. `tool/hook.py`에 전역 훅 허용 목록(예: `GLOBAL = {"astra_guard_hook.py"}`)을 두어 프로젝트 연결 여부와 무관하게 실행되도록 한다.
- 빠른 통과 조건 (지연 0ms):
  1. 환경변수 `WIKI_ASTRA_PROBE=1`인 경우.
  2. 설정에서 `enabled`가 `false`인 경우.
  3. 현재 Codex 세션의 대상 모델이 `gpt-6.3-astra`가 아닌 경우 (stdin payload의 `model` 필드 우선 확인, 없으면 `~/.codex/config.toml`의 최상위 `model` 확인).
- 실행 흐름:
  1. 공유 상태 파일 `astra-guard.json` 확인 → 유효한 `healthy`(5분 미만)면 `{}` 출력 후 즉시 통과.
  2. 캐시 만료/부재 시 `astra_guard`의 단일 비행 오디오 프로브 실행 (`UserPromptSubmit` 훅 타임아웃은 45초로 여유 확보).
  3. 상태가 `degraded_luna` 또는 `degraded_unverified`면:
     - `wiki-agent` 서버가 꺼져 있어도 3분 간격으로 재검사하는 경량 백그라운드 워처(`python tool/astra_guard_hook.py --watch`, Windows 콘솔 깜빡임 없는 `common.process.background_options()` 사용, PID 락으로 중복 실행 방지, `healthy` 복구 시 자동 종료)를 보장한다.
     - 아래 형식으로 전송을 즉시 차단한다:
       ```json
       {
         "decision": "block",
         "reason": "GPT-6.3 Astra가 현재 5.6 Luna로 우회(또는 검증 실패) 중이어서 쿼터 보호를 위해 전송을 차단했습니다. 3분마다 자동 오디오 재검사 중이며, 정상 복구되면 자동으로 해제됩니다."
       }
       ```
- `tool/lint.py`의 `missing_hook_guards` 규칙을 만족하도록 `if __name__ == "__main__":` 최상위를 `try/except`로 감싼다. 예기치 않은 예외 시에도 추적 로그만 `stderr`로 남기고 안전하게 종료한다.

## 6. 편집 대상 파일 요약

- 신규:
  - `tool/agent/astra_guard.py`
  - `tool/astra_guard_hook.py`
  - `tool/test_astra_guard.py`
- 수정:
  - `tool/agent/__init__.py`
  - `tool/agent/chat_session.py`
  - `tool/agent/chat_busy.py`
  - `tool/main/app.py`
  - `tool/main/loop.py`
  - `tool/hook.py`
  - `tool/apply.py`
  - `web/src/lib/api.ts`
  - `web/src/components/Settings.tsx`
  - 관련 기존 테스트(`tool/test_apply.py`, `tool/test_codex_hooks.py`, `tool/test_hook.py`, `tool/test_loop.py`, `tool/test_agent.py` 등)

## 7. 완료 조건 및 검증 게이트

구현 완료 보고 전에 아래 검증을 모두 통과해야 한다.

1. 로컬 `codex app-server` `localAudio` 프로브 1회 실측 결과 기록.
2. 단위·통합 테스트 (`tool/test_astra_guard.py` 포함):
   - 오디오 프로브 성공(`healthy` 5분 캐시), `Audio input is not supported`(`degraded_luna`), 타임아웃/5xx 1회 재시도 후 Fail-Closed(`degraded_unverified`).
   - 3분 간격 재검사 후 `healthy` 복귀 및 자동 재개(`wait` 모드).
   - `fallback` 모드 자동 전환 + 최근 대화 맥락 인계 + 백그라운드 3분 재검사 복구 시 다음 턴 `gpt-6.3-astra` 자동 복귀.
   - `fallback_model` 미설정 시 안전하게 `wait` 모드로 폴백.
   - PR 리뷰 루프 대체 모델 전환 시 실제 수행 모델명 기록 검증.
   - `chat_busy`에서 Astra `at capacity` 시 무한 재시도 대신 즉시 오디오 프로브 연동.
   - Codex 동시 실행 제한(기본 1개, 설정 변경 반영, `halt` 취소 가능).
   - 추론 토큰 절벽 급락 시 캐시 무효화 및 재검사 트리거.
   - `tool/astra_guard_hook.py`: `WIKI_ASTRA_PROBE=1` 통과, 비-Astra 모델 통과, `healthy` 캐시 즉시 통과, `degraded_*` 시 `decision: "block"` 및 백그라운드 워처 기동, 비연결 폴더에서도 전역 동작.
   - `/api/astra-guard/settings`, `/status`, `/probe` API 및 `machine_settings` 허용 검증.
3. 저장소 게이트:
   - `python tool/lint.py --check`
   - `python -m ruff check tool`
   - `python tool/debt.py check` (`main` 대비 신규 위반 0건)
   - `python -m pytest -q` (신규 + 영향 테스트 전체 통과)
   - `web/` 빌드 및 린트 (`npm run build`, `npm run lint` 등)
