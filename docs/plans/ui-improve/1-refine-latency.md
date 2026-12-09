# Stage 4 (다듬기) 지연 근본 해결 설계 및 명세

## 1. 배경 및 문제 정의

`[화면 개선]`의 4단계(`다듬기`, `UiRefine.tsx`)는 이미 HTML 목업 기반([0-overview.md](./0-overview.md))으로 전환되었으나, 작은 수정(여백·문구·버튼·단일 요소 변형)에도 기본 2~3분이 걸리는 현상이 발생한다.

코드 분석으로 확인된 5가지 근본 원인은 다음과 같다.

| # | 근본 원인 | 현재 코드 위치 |
|---|---|---|
| 1 | 진단용 고추론 설정(`opus · high`)이 4단계 다듬기에도 그대로 고정되고, 텍스트가 있으면 고른 모든 화면 HTML과 전체 진단 목록이 매번 입력됨 | `tool/main/ui_improve.py` (`ROLE`), `tool/main/ui_mockups.py` (`selected`, `revised`), `tool/main/ui_candidates.py` (`revise_text`) |
| 2 | `ui-patch`가 강제가 아니라 권장 수준이라 전체 HTML 재출력이 빈번하고, 공백/개행 1자 불일치에도 `html.count(target) != 1`로 실패해 전체 `:repair` 턴을 1회 더 실행함 | `tool/main/ui_mockups.py` (`PATCH`, `mockup_blocks`), `tool/main/ui_improve.py` (`asked`) |
| 3 | 우클릭 "세 가지로 만들기(`variants`)"가 3개 변형을 병렬이 아닌 직렬 `for` 루프로 3회 연속 LLM 호출함 | `tool/main/ui_variants.py` (`mockup_variants`) |
| 4 | 매 요청마다 도구 없는(`tools=""`) 턴인데도 detached Git worktree 생성과 삭제를 반복하고, `ChatSession`을 `isolated=False`로 매번 새로 부팅·종료해 훅/MCP/스킬 로딩과 프롬프트 캐시 미스가 매번 발생함 | `tool/main/ui_mockups.py` (`built`, `bare_checkout`), `tool/main/refactor.py` (`turn`), `tool/agent/chat_session.py` (`_spawn`, `source_only`) |
| 5 | 핀 합성(`drawn`)과 목업 스냅샷(`shoot_mockups`)마다 Chromium을 콜드 스타트하고 종료하며, 오프라인 로컬 HTML에도 고정 대기(`wait_for_timeout(100)`)를 둠 | `tool/main/ui_candidates.py` (`drawn`), `tool/main/ui_mockups.py` (`shoot_mockups`) |

---

## 2. 목표 및 비목표

### 목표
- 일반 4단계 수정(`revise`): 단일 화면 국소 수정 기준 체감 지연 대폭 단축 (불필요한 worktree I/O 0회, 콜드 스타트 제거, `low` 추론 + `ui-patch` 우선, 재시도 최소화, 브라우저 재사용).
- 3가지 변형(`variants`): 3회 직렬 호출을 단일 턴 3-변형 패치 생성(1-Turn Batched Variants)으로 통합하고, 부분 성공/재개 시에만 남은 변형을 병렬 폴백.
- 기존 불변식 유지:
  - Stage 1~3(8폭 진단·비평·초기 후보 병렬 생성)과 Stage 5(채택·실소스 이식) 계약은 그대로 유지.
  - 레거시 커밋 기반 실행(`legacy_built`) 호환성 유지.
  - `python tool/debt.py check` (`.wiki/ratchet.json` 줄 수 제한 및 6줄 이상 중복 블록 금지) 준수.

### 비목표
- HTML 목업 생성 자체를 제거하거나 실제 앱 실시간 편집(Live A/B)으로 되돌리지 않는다.
- 새로운 외부 Python/Node 패키지 의존성을 추가하지 않는다.

---

## 3. 모듈 분리 및 설계 제약 (Debt/Ratchet 준수)

`.wiki/ratchet.json` 및 `tool/debt.py` 규정에 따라:
- `tool/agent/chat_session.py`(1519줄, 상한 도달), `tool/main/ui_candidates.py`(795줄), `tool/main/ui_improve.py`(764줄)의 줄 수 증가를 최소화한다.
- 신규 로직은 다음 전용 모듈로 분리한다:
  1. `tool/main/ui_sessions.py` — 4단계 목업 전용 추론 강도 결정, 도구 없는 경량 세션 옵션, 후보별 워밍 세션 풀(TTL·해제·동시성 가드).
  2. `tool/main/ui_browser.py` — 스레드 안전한 워밍 Headless Chromium 매니저(지연 시작, 유휴 자동 종료, 죽은 브라우저 자동 복구, 종료 훅 연동) 및 빠른 로컬 HTML 로드 헬퍼.
- 기존 파일(`ui_mockups.py`, `ui_variants.py`, `ui_candidates.py`, `ui_adopt.py`, `ui_improve.py`, `refactor.py`, `chat_session.py`, `UiRefine.tsx`, `UiRevise.tsx`)은 얇은 위임/호출 연결만 추가한다.

---

## 4. 원인별 상세 명세

### 4.1 원인 1 해결: 다듬기 전용 추론 강도(Effort) 및 화면 스코프 축소

#### A. 다듬기 전용 추론 강도 (`ui_sessions.refine_effort`)
- `Revision` (`tool/main/ui_candidates.py`) 및 `Ask` (`tool/main/ui_variants.py`) 요청 모델에 선택 필드 `deep: bool = False` 추가 (기존 클라이언트와 100% 하위 호환).
- `ui_sessions.refine_effort(role: dict, *, deep: bool = False, multi_screen: bool = False, take: bool = False) -> str`:
  - `model = role.get("model") or ""`, `base = role.get("effort") or ""`.
  - `agy:` 모델: `checked_agy` 계약에 따라 `effort`는 항상 `""` 반환(모델 ID에 추론 강도가 포함됨).
  - `deep=True`: 사용자가 명시적으로 "깊게 다시 짜기"를 선택한 경우 `base` 그대로 반환.
  - `deepseek-flash` (`deepseek.MODEL`): 허용값이 `("low", "high", "max")`이므로 `deep=False`이고 `not take`이면 `"low"`, `take=True`이거나 `multi_screen=True`이면 `base` 유지(또는 `"high"`).
  - Claude / Codex 모델:
    - `deep=False`이고 `not take`이고 `not multi_screen`이면, `base`가 `"high"`, `"xhigh"`, `"max"`, `""`일 때 `"low"`로 하향(이미 `"low"` 또는 `"medium"`이면 유지).
    - `take=True` 또는 `multi_screen=True`이고 `deep=False`이면 `"high"`/`"xhigh"`/`"max"`에서 `"medium"`으로 완화.
- `refactor.turn()` 및 `ui_improve.asked()`에 선택 인자 `effort: str | None = None`, `isolated: bool = False`, `git_check: bool = True`, `session_key: tuple | None = None`을 추가한다(기본값은 기존 동작과 완전히 동일).

#### B. 화면 스코프 축소 (`selected` 및 프론트엔드)
- `Revision`에 선택 필드 추가:
  - `screen: str = ""` (현재 보고 있는 화면 이름; 비어 있으면 기존 로직)
  - `scope: Literal["current", "all"] = "current"` (하위 호환을 위해 `screen`이 비어 있고 `pins`/`targets`도 비어 있으면 전체 화면)
- `ui_mockups.selected(screens: list[dict], item: dict) -> list[dict]` 규칙:
  1. `request.get("scope") == "all"` 또는 `request.get("take") is not None`이면 `screens` 전체 반환.
  2. `pins` 또는 `targets`가 있으면 그들이 참조한 화면 집합(`p.get("screen") or request.get("screen") or screens[0]["name"]`)만 반환한다(텍스트 요청이 함께 있어도 `scope != "all"`이면 해당 화면으로 유지).
  3. `pins`/`targets`가 없고 `request.get("screen")`이 유효한 화면 이름이면 `[해당 화면]`만 반환한다.
  4. 그 외(구 클라이언트에서 `text`만 보내고 `screen`이 비어 있는 경우)는 `screens` 전체 반환.
- 프론트엔드 (`UiRefine.tsx`, `UiRevise.tsx`):
  - `RevisionForm`에 경량 토글 추가:
    - `many` (`screens.length > 1`)일 때: `이 화면만` / `모든 화면 함께` (`scope`, 기본값 `'current'`), 요청 시 현재 탭의 `screen: screen.name` 함께 전송.
    - 다듬기 깊이 토글: `빠른 다듬기` (기본, `deep: false`) / `깊게 다시 짜기` (`deep: true`).
  - `VariantPanel` (`UiLive.tsx`): 기존처럼 `screen: screen.name` 전송, `deep` 기본 `false`.

#### C. 국소 다듬기 프롬프트 경량화 (`ui_candidates.revise_text` / `ui_mockups.revised`)
- HTML 목업 국소 수정(`item.get("mockups")`이고 `not request.get("take")`이며 `not request.get("deep")`)일 때:
  - 불필요한 전체 진단 발견 목록 장문(`numbered(...)`)을 생략하고, 요청/핀/우클릭 대상 + `identity` + 대상 화면의 `held_each` 액션 계약만 포함해 입력 토큰을 줄인다.
  - `candidate_shape`의 `answers` 검증은 기존대로 유지(`[]` 허용).

---

### 4.2 원인 2 해결: `ui-patch` 강제 우선, 내성 있는 패치 매칭, 경량 `:repair`

#### A. 패치 우선 프롬프트 (`ui_mockups.PATCH`, `ui-builder.md`)
- `ui_mockups.PATCH` (국소 다듬기 및 변형용)를 명확하게 강화한다:
  - 기본(`deep=False`, `take=None`): 국소 변경 헝크만 담은 `ui-patch:<ScreenName>` JSON 배열(`[{"target": "...", "replacement": "..."}]`) 반환을 우선 지시하고, 페이지 구조의 50% 이상이 바뀌는 경우가 아니면 전체 HTML을 다시 출력하지 않도록 한다.
  - `deep=True` 또는 `take` 포함 시: 기존처럼 `ui-patch` 또는 `ui-mockup` 둘 다 자연스럽게 허용.
- `tool/prompts/ui-builder.md`의 수정 지침도 동일하게 정렬.

#### B. 내성 있는 패치 적용 (`ui_mockups.apply_patch` / `mockup_blocks`)
- `mockup_blocks(said, target_names, previous)`에서 `ui-patch` 적용 시:
  1. 1차 (Exact): `html.count(target) == 1`이면 그대로 치환 (기존 동작과 100% 동일).
  2. 2차 (Line-ending / Trailing-whitespace tolerant unique match): `html.count(target) == 0`이고 `target.strip()`이 비어 있지 않을 때:
     - `\r\n`을 `\n`으로 정규화하고 각 줄의 끝 공백(`rstrip()`)만 제거한 뷰에서 `target`의 줄 시퀀스와 정확히 일치하는 원본 줄 범위를 찾는다.
     - 일치 구간이 정확히 1곳일 때만 해당 원본 스팬을 `replacement`로 치환한다.
     - 일치 구간이 0곳이거나 2곳 이상(모호함)이면 기존과 동일하게 `ValueError("Patch target must occur exactly once in ...")`를 발생시킨다.
  3. 구조 검증(비어 있지 않은 list, 비어 있지 않은 `target` str, `replacement` str)은 기존과 동일하게 엄격 유지.

#### C. 경량 `:repair` 턴 (`ui_improve.asked`)
- `whole=True`일 때 1차 출력이 검증 실패하면, 이전 출력 `said`가 매우 길 때(예: 4,000자 초과) 전체 HTML을 그대로 다시 붙이지 않고 실패 사유(`exc`)와 핵심 요약(최대 2,000자 발췌)만 붙여 교정 턴을 실행한다.
- 교정 턴은 항상 `low` effort(가능한 프로바이더 기준)로 실행해 불필요한 장시간 재추론을 방지한다.

---

### 4.3 원인 3 해결: "세 가지로 만들기(`variants`)" 단일 턴(1-Turn) 3-변형 생성 및 병렬 폴백

#### A. 단일 턴 3-변형 프로토콜 (`ui_variants.mockup_variants`)
- `made`가 비어 있는 일반 진입(`len(made) == 0`)에서는 LLM을 1번만 호출하여 3가지 서로 다른 변형을 한 번에 생성한다.
- 프롬프트(`ui_variants.batched_variant_text`):
  - 현재 화면 HTML 전문을 단 1회만 첨부하고, 선택된 요소(또는 목록 전체)에 대해 방향(`move`, `text`)에 맞는 서로 명확히 다른 3가지 변형(1: 절제/차분, 2: 균형/명확, 3: 과감/대비)을 반환하도록 지시한다.
  - 응답 형식: `ui-variants` JSON 펜스(단일 블록):
    ```json
    [
      {
        "k": 1,
        "label": "short plain line",
        "summary": "what changed and why",
        "answers": [],
        "folded": [],
        "patches": [{"target": "exact unique old HTML", "replacement": "new HTML"}]
      }
    ]
    ```
    (k=1, 2, 3 총 3개 항목. 각 항목은 `patches` 배열을 우선 사용하며, 불가피할 때만 `html` 전체 문자열도 파서가 허용한다.)
- 파서(`ui_variants.parse_batched_variants`):
  - 3개 변형 각각에 `apply_patch`로 원본 `original` HTML에 적용해 최종 HTML을 만든다.
  - 각 변형의 `label`/`summary`/`answers`/`folded`를 기존 `candidate_shape`로 검증한다.
  - 각 변형 HTML이 `original`과 다르고 3개가 서로 중복되지 않음을 검증한다.
  - 3개 모두 유효하면 `variants/1.html`, `2.html`, `3.html`을 저장하고 한 번에 `state="done", shown=1`로 완료한다.

#### B. 부분 성공 / 중단 재개 시 병렬 폴백
- `len(made) > 0` (이전 중단 후 재개)이거나, 단일 턴 호출이 3개를 채우지 못한 경우(예: 1~2개만 유효하거나 포맷 실패):
  - 남은 `k`들을 `ThreadPoolExecutor(max_workers=COUNT)` + `w.child(run)`으로 병렬 생성한다(각 `k`에 서로 다른 스타일 축 힌트 부여).
  - 각 생성 결과는 기존처럼 `original` 및 기존 `made`와 중복 검사하고, 중복 시 1회 재시도한다.
  - `w.absorb(child)` / `w.collect(child)`로 토큰·호출 수 집계와 취소(`halt`) 전파를 안전하게 유지한다.

---

### 4.4 원인 4 해결: 불필요한 Git Worktree 제거, 경량 격리 실행, 후보별 워밍 세션 재사용

#### A. Stage 4에서 Git Worktree 생성/삭제 제거 (`ui_mockups.built`)
- `ui_mockups.built()`에서:
  - 초기 Stage 3 후보 생성 (`not item.get("mockups")`): 소스를 읽어야 하므로(`tools="Read,Glob,Grep"`) 기존대로 `bare_checkout(w.repo, path, run["base"])`를 사용하고 종료 시 `ui_improve.dropped(w.repo, path)` 호출.
  - Stage 4 다듬기(`revise`) 및 목업 변형(`variants`) (`item.get("mockups")`가 이미 존재하고 `tools=""`):
    - `bare_checkout` 및 `ui_improve.dropped`를 호출하지 않는다.
    - 작업 디렉터리(`where`)는 런의 후보 폴더(`ui_improve.folder_of(w.repo.name, w.rid) / "candidates" / str(item["id"])`, 없으면 생성)를 사용한다.
    - `refactor.turn(..., git_check=False)`로 호출해 git 저장소가 아닌 폴더에서도 git 상태 검사를 실행하지 않는다(어차피 `write=False, tools=""`라 파일 쓰기 불가능).

#### B. 도구 없는 턴 경량 기동 (`ChatSession` 및 `ui_sessions.py`)
- `tools == ""`이고 `write == False`인 목업 다듬기 턴에서 불필요한 부팅 오버헤드를 제거한다:
  - Claude / DeepSeek: `isolated=True` 모드(`--setting-sources ""`, `disableAllHooks: True`, `--strict-mcp-config`)를 사용해 사용자/프로젝트 훅·MCP·CLAUDE.md 로딩을 건너뛴다. 워밍 세션은 프로세스가 살아 있는 동안 같은 `stream-json` 파이프로 다음 턴을 보내므로 `--no-session-persistence`가 켜져 있어도 프로세스 내 멀티턴 대화와 프롬프트 캐시가 그대로 유지된다.
  - Codex (`app-server`): 현재 `chat_session.py`의 `source_only`는 `set(self.tools.split(",")) in (SOURCE_TOOLS, SOURCE_TOOLS | WEB_TOOLS)`만 체크해 `tools=""`일 때 오히려 `source_only=False`가 되어 모든 MCP·스킬·셸 도구가 켜지는 문제가 있다.
    - `tools=""` + `not write`일 때 `source_only`와 동일하게 `apps`, `plugins`, `computer_use`, `request_permissions_tool`, `memories`, `shell_tool`, `unified_exec`, `browser_use`, `web_search="disabled"`, `mcp_servers.*.enabled=False`를 적용하고 `dynamicTools`를 등록하지 않으며, `skill_config()` 스캔을 생략한다.
    - `chat_session.py`는 ratchet 상한(1519줄)에 있으므로, 최소 줄 수(기존 조건식 정리 또는 `tool/agent/` 헬퍼 위임)로 적용해 `debt.py check`를 통과해야 한다.
  - Antigravity (`agy:`): 이미 `tools == ""`일 때 MCP 도구를 0개로 바인딩하므로 워밍 세션 재사용으로 ACP 부팅 비용을 절감한다.

#### C. 후보별 워밍 세션 풀 (`tool/main/ui_sessions.py`)
- `MockupSessionPool` (모듈 싱글턴, `threading.Lock` 보호):
  - 키: `(repo_name, rid, cid, model, effort, system_digest)`
  - 상태: 각 슬롯은 `chat: ChatSession`, `in_use: bool`, `last_used: float`, `screens_sent: dict[str, str]`(마지막 턴 완료 시점에 세션이 알고 있는 화면별 HTML 해시).
  - Acquire / Release:
    - 턴 시작 시 같은 키의 유휴(`not in_use` and `chat.alive`) 세션이 있으면 재사용(`warm=True`), 없으면 새 경량 `ChatSession`을 생성.
    - 동일 키가 이미 `in_use`면(병렬 폴백 등) 풀에 넣지 않는 임시 세션을 생성해 경합 없이 실행.
    - 턴 성공 후 `in_use=False`, `last_used=time.monotonic()`으로 반환.
    - 턴이 오류/취소/비정상 종료되면 해당 세션을 `close()`하고 풀에서 제거. 워밍 세션 재사용 중 프로세스 단절 오류(`failed` and `warm=True` and `not w.halt.is_set()`)가 나면 새 세션으로 1회 투명 재시도(전체 HTML 프롬프트 사용)한다.
  - 워밍 턴 프롬프트 최적화 (Delta-aware Prompting):
    - `warm=True`이고 `screens_sent`의 해시가 현재 `read_mockups(item)`과 일치하는 화면에 대해서는 거대한 HTML 전문을 중복 재전송하지 않고 이전 턴의 현재 화면 HTML을 참조하도록 지시한다.
    - 해시가 다르거나(예: `restore`, `accept`, 외부 변경, 첫 턴, 세션 재생성) `warm=False`이면 반드시 전체 HTML 전문을 포함한다.
  - 수명 주기 및 정리 (Leak-free):
    - 유휴 TTL: 10분 (`IDLE_TTL = 600.0`). `acquire` 시점 및 경량 데몬 타이머로 만료 세션 `close()`.
    - 최대 동시 보유 세션 수 상한: `MAX_SESSIONS = 4` (LRU 축출).
    - 명시적 무효화(`ui_sessions.invalidate(repo_name, rid, cid=None)`):
      - `ui_adopt.restore`, `ui_adopt.drop`, `ui_adopt.adopt` 시 해당 `(repo, rid, cid)` 세션 즉시 종료.
      - `ui_improve.removed` / `ui_improve.cancel` 시 해당 `(repo, rid)` 세션 전체 종료.
      - `ui_improve.close_all()` 시 `ui_sessions.close_all()` 호출해 모든 워밍 세션 종료.
  - 테스트 호환성:
    - 기존 유닛 테스트들은 `patch.object(ui_candidates.refactor, "turn", ...)`로 `refactor.turn`을 패치하므로, 워밍 세션 획득/반환은 `refactor.turn()` 내부(`session_key` 옵션)에서 처리해 모킹 테스트가 실제 CLI 프로세스를 띄우지 않고 그대로 통과하도록 한다.

---

### 4.5 원인 5 해결: 워밍 Headless Chromium 재사용 및 로컬 스냅샷 가속

#### A. 워밍 브라우저 매니저 (`tool/main/ui_browser.py`)
- Playwright의 `sync_playwright()`는 생성된 스레드에 바인딩(thread-affine)되므로, 전용 단일 데몬 워커 스레드가 `sync_playwright()`와 `chromium.launch(headless=True)` 인스턴스를 소유하고, 호출자는 `run(fn)`으로 작업을 제출해 결과를 동기적으로 받는 구조(`BrowserPool`)를 사용한다.
  - FastAPI 요청 스레드(`accept_mockup`)와 워커 스레드(`built`, `drawn`, `shoot_mockups`) 어느 쪽에서 호출해도 안전하게 같은 워밍 Chromium을 공유한다.
  - `drawn()`과 `shoot_mockups()`가 매번 Chromium을 새로 띄우지 않아 브라우저 부팅 시간을 단축한다.
- 수명 주기:
  - 첫 호출 시 지연 시작(lazy start).
  - 유휴 TTL: 5분 (`IDLE_TTL = 300.0`) 경과 시 자동 `browser.close()` + playwright stop.
  - 브라우저 크래시/연결 끊김 감지 시 안전하게 재생성 후 1회 재실행.
  - `ui_improve.close_all()` 및 `atexit`에서 `ui_browser.close()` 호출해 잔여 Chromium 프로세스 누수 방지.
- 스냅샷 속도 개선 (`ui_mockups.shoot_mockups`):
  - `ui_browser.run(...)`을 사용해 워밍 브라우저에서 페이지 생성·촬영·닫기 수행.
  - 오프라인 로컬 HTML(`http://**`, `https://**` 모두 abort됨)이므로 고정 `page.wait_for_timeout(100)` 대신 `document.fonts.ready` + `requestAnimationFrame`으로 페인트 완료 직후 즉시 캡처.
  - `ui_candidates.drawn()`도 동일하게 `ui_browser.run(...)`을 재사용해 핀 합성 시 별도 Chromium 기동 제거.

---

## 5. 수정 대상 파일 목록

### 신규 파일
1. `tool/main/ui_sessions.py` — `refine_effort`, `MockupSessionPool`, `invalidate`, `close_all`, HTML 해시 기반 워밍 델타 추적.
2. `tool/main/ui_browser.py` — 스레드 안전한 워밍 Headless Chromium 실행기 (`run`, `close`, 유휴 자동 종료).
3. `tool/test_ui_refine_speed.py` — 이번 설계의 단위·통합 회귀 테스트 전용 파일.

### 수정 파일
1. `tool/main/ui_mockups.py` — `selected()` 스코프 축소, `PATCH` 강화, `apply_patch()`/`mockup_blocks()` 내성 매칭, `built()`에서 Stage 4 worktree 생성/삭제 제거, `generated()`에 `effort`/`isolated`/`git_check`/`session_key` 전달, `shoot_mockups()`의 `ui_browser` 전환 및 빠른 페인트 대기.
2. `tool/main/ui_variants.py` — `Ask.deep`, `mockup_variants()`의 1-Turn 3-변형 생성(`ui-variants`) + 부분/실패 시 병렬 폴백, worktree 미생성 경로 지원.
3. `tool/main/ui_candidates.py` — `Revision`에 `screen`, `scope`, `deep` 추가, `revise_text()` 국소 수정 시 경량 프롬프트 및 `drawn()`의 `ui_browser` 사용. (800줄 상한 엄수)
4. `tool/main/ui_improve.py` — `asked()`의 경량 `:repair` 및 `effort`/`isolated`/`git_check`/`session_key` 전달, `close_all()`/`removed()`에서 `ui_sessions` 및 `ui_browser` 정리 호출. (800줄 상한 엄수)
5. `tool/main/ui_adopt.py` — `adopt`, `restore`, `drop` 시 `ui_sessions.invalidate()` 호출.
6. `tool/main/refactor.py` — `turn()`에 `effort`, `isolated`, `git_check`, `session_key` 선택 인자 지원 및 `ui_sessions` 워밍 세션 연동.
7. `tool/agent/chat_session.py` — `tools == ""`이고 `not write`일 때 Codex `app-server`에서도 불필요한 MCP/스킬/도구 비활성화 (ratchet 1519줄 상한 엄수).
8. `tool/prompts/ui-builder.md` — 국소 수정 시 `ui-patch` 강제 우선 지침 반영.
9. `web/src/components/UiRefine.tsx`, `web/src/components/UiRevise.tsx` — 다중 화면 시 `이 화면만`/`모든 화면 함께` 스코프 토글 및 `빠른 다듬기`/`깊게 다시 짜기` 토글 추가, 요청 body에 `screen`, `scope`, `deep` 전달.
10. `tool/test_ui_candidates.py` — 변경된 호출 옵션 및 1-Turn `mockup_variants` 계약 반영(기존 불변식 테스트 유지).

---

## 6. 검증 및 수용 기준 (Acceptance Criteria)

1. 원인 1 (추론 강도 및 스코프):
   - `opus · high` 런에서 일반 4단계 `revise`/`variants` 호출 시 `effort="low"`로 하향 전달되고, `deep=True`일 때만 `high`가 유지된다. `agy:` 모델은 `effort=""`, `deepseek-flash`는 허용 목록(`low`/`high`/`max`)을 지킨다.
   - 다중 화면 런에서 `screen="Home", scope="current"`와 텍스트를 함께 보내면 `Home` HTML만 프롬프트에 포함되고 `Other` 스크린샷은 그대로 유지된다.
2. 원인 2 (`ui-patch`, 내성 매칭, 경량 `:repair`):
   - `\r\n`/줄 끝 공백 차이만 있는 `ui-patch`가 `:repair` 턴 없이 1회에 적용된다.
   - 0회 일치 또는 2회 이상 모호한 일치는 여전히 `ValueError`로 거부된다.
   - `:repair` 발생 시 거대한 이전 응답이 통째로 재전송되지 않고 절삭/요약되며 `low` effort로 실행된다.
3. 원인 3 (1-Turn 3-변형 및 병렬 폴백):
   - `mockup_variants()`가 기본 경로에서 `refactor.turn`을 1회만 호출해 3개 서로 다른 변형 HTML을 생성한다.
   - 1-Turn이 부분 결과만 내거나 중단 재개(`len(made) > 0`) 시 남은 변형만 병렬 생성해 3개를 채운다.
4. 원인 4 (Worktree 제거, 경량/워밍 세션):
   - Stage 4 목업 `revise` 및 `variants` 실행 시 `bare_checkout`이 0회 호출된다.
   - 연속 `revise` 턴에서 같은 후보의 워밍 세션이 재사용되며, HTML 해시가 바뀌지 않았으면 전체 HTML 전문을 중복 전송하지 않는다.
   - `restore`/`drop`/`adopt`/`cancel`/`close_all` 시 워밍 세션이 즉시 닫히고, 워밍 세션이 죽었을 때 새 세션+전체 HTML로 1회 투명 폴백한다.
   - `tools=""`일 때 Claude는 `isolated=True`, Codex는 MCP/스킬/셸 도구가 모두 꺼진다.
5. 원인 5 (워밍 Chromium):
   - 연속 `drawn()` + `shoot_mockups()` 호출 시 Chromium이 1회만 기동되고 재사용되며, `ui_browser.close()` 호출 시 정상 종료된다.
6. 저장소 검증 게이트 전체 통과:
   - `python -m ruff check tool laya`
   - `python tool/lint.py --check`
   - `python tool/debt.py check`
   - UI 개선 관련 pytest 스위트(`test_ui_refine_speed.py`, `test_ui_candidates.py`, `test_ui_refine.py`, `test_ui_variants.py`, `test_ui_adopt.py`, `test_ui_improve.py`, `test_workflow_stop.py`) 통과
   - `npm --prefix web run lint`
   - `npm --prefix web run build`
