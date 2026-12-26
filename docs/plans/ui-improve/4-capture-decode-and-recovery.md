# 화면 개선 이미지 디코드 레이스 해결 및 진단 복구 명세

## 1. 배경과 실측 원인

2026-12-26 `realtime-screen-translator`(`6a4bb4c8`, 런 `753d678d`)에서 `preview`(2폭) 14/14 통과 뒤 `shoot`(8폭) 단계의 `Library` `1440px` 촬영이 네트워크·콘솔 오류 0건 상태로 즉시 실패했다(`화면 \`Library\` 의 준비 단계가 실패했다 — The source image cannot be decoded.`). 실브라우저(`Chromium 149.0.7827.55`)와 실제 `web-host.exe` 재현으로 확인한 3중 원인은 다음과 같다.

1. `tool/main/ui_mocks.py`의 `install()`이 `mocks`가 없는 페이지에도 `page.route(origin + "/__ui_fixture__/**", respond)`를 무조건 등록한다. Playwright는 `page.route()`가 하나라도 붙으면 내부 CDP 세션에서 `Network.setCacheDisabled(true)`를 활성화한다(별도 CDP 세션으로 `cacheDisabled: false`를 보내도 OR 합산되어 해제 불가).
2. `cacheDisabled: true` 상태에서 동적으로 마운트된 `<img loading="lazy">`에 2 rAF(또는 `load` 완료) 전에 `img.decode()`를 호출하면 Chromium이 `complete === false, naturalWidth === 0` 상태에서 즉시 `EncodingError: The source image cannot be decoded.`로 거부한다(150ms 뒤 같은 요소는 HTTP 200으로 정상 로드됨). 실제 `Library` 40회 반복 결과 `no_route`는 40/40 통과, `fixture_route`는 33/40(실패 17.5%), `global_route`는 35/40(실패 12.5%)이었다.
3. `tool/main/ui_scan.py`의 `settled()`도 `Promise.allSettled([document.fonts.ready, ...images.map(i => i.decode())])`를 호출하므로 `page.route` 활성 시 `lazy` 이미지가 `25ms` 만에 거부·무시되어 로딩 완료 전 빈 이미지 상태로 스크린샷이 찍힌다.

추가로 연계 점검에서 4가지 구조 공백이 확인됐다.

- `ready` 스크립트는 `preview`, `shoot`, `ui_verification`, `ui_adoption_verify`(`walk`에서 화면당 최대 10회 `load()` 반복), `ui_live`(`result_picker`) 5곳에서 재사용된다.
- `readied()` 실패 시 미완료/깨진 `<img>` 상태 요약이 첨부되지 않아 원인 판별과 `preview:repair`가 막힌다.
- `ui_improve.profiled()`가 `previews`만 보고 프로필을 재사용해 `shoot`에서 `ready`로 터진 런의 프로필이 다음 `[새 진단]`으로 전염된다.
- `shoot`/`critique`에서 `stopped` 상태가 되면 `back()`과 UI에 `confirm` 복귀 및 `ready` 스크립트 수정 경로가 없어 재개 루프에 갇힌다.

## 2. 목표와 비목표

### 목표

1. `mocks`도 `$ui.fixture`도 쓰지 않는 페이지에서는 `page.route()`를 등록하지 않아 불필요한 `cacheDisabled` 부작용을 원천 제거한다.
2. `mocks`나 `$ui.fixture`로 `page.route()`가 활성화된 페이지에서도 `ui_scan.settled()`와 `ready` 실행 경로(`preview`, `shoot`, `ui_verification`, `ui_adoption_verify`, `ui_live`)가 `loading="lazy"` 이미지에서 조기 거부되거나 빈 이미지로 촬영되지 않게 한다.
3. 진짜 깨진 이미지(404/500/손상 바이트/잘못된 MIME)는 기존과 동일하게 실패로 감지한다.
4. `readied()` 실패 시 미완료·깨진 `<img>` 진단을 마스킹해 첨부하고, `shoot` 실패 프로필의 자동 재사용을 차단하며, `shoot`/`critique` 중단 상태에서 `confirm`으로 돌아가 `ready` 스크립트 포함 설정을 수정·재촬영할 수 있게 한다.

### 비목표

- 특정 저장소(`realtime-screen-translator`), 프레임워크(`svelte`), 모델명 하드코딩 금지.
- `HTMLImageElement.prototype.decode`에서 `EncodingError`를 무조건 삼키거나, DOM의 `loading="lazy"` 속성을 전역 삭제하는 우회 금지.
- `captured()`/`taken()`에 부작용 위험이 있는 맹목적 `load()` 재시도 추가 금지.

## 3. 모듈 경계와 Ratchet 제약

`.wiki/ratchet.json` 기준 `max_cc=20`, `max_nesting=5`, 신규 순환 의존성 및 신규 지연 import 금지. 특히 `tool/main/ui_improve.py::taken`(`cc=21`)과 `detected`(`cc=26`)는 이미 상한이므로 복잡도를 늘리지 말고 작은 순수 헬퍼로 분리한다.

| 파일 | 역할과 변경 요약 |
| --- | --- |
| `tool/main/ui_mocks.py` | 리프 모듈 유지. `uses_fixture(script)` 추가, `install(..., fixture: bool = True)`로 불필요한 `page.route` 생략 |
| `tool/main/ui_scan.py` | `settled(page)`를 `load`/`error` 대기 후 `decode()` 방식으로 교체(숨김·뷰포트 밖 `lazy` 무한 대기 방지) |
| `tool/main/ui_capture.py` | `HELPERS`에 `$ui.imagesReady` 추가, `ready` 실행 구간 한정 비파괴적 `lazy` `decode()` 가드(종료 시 복원), `setup_app`/`captured`에 `fixture=` 전달, `readied()` 실패 시 미완료 `<img>` 진단 첨부 |
| `tool/main/ui_live.py` | `result_picker()`에서 `ready` 실행 구간에도 `ui_capture`와 동일한 비파괴적 `lazy` `decode()` 가드 공유 |
| `tool/main/ui_profile.py` | `PROFILE_PROMPT`에 하네스 이미지 대기 계약 및 `$ui.imagesReady` / 생 `img.decode()` 회피 원칙 2문장 추가 |
| `tool/main/ui_improve.py` | `_reusable_profile()` 헬퍼로 분리해 `diagnosis` 결함 및 `ready`/`app` 중단 런의 프로필 자동 재사용 차단 |
| `tool/main/ui_steps.py` | `back()`에 `stopped` 상태 `shoot`/`critique` → `confirm` 복귀 허용(워커 락 검증, `state="waiting"`·`stopped=None`·`diagnosis=None`·`diagnosis_base=None` 초기화) |
| `web/src/components/UiImprove.tsx` | `RunBar`에 `shoot`/`critique` 중단 시 `← 화면·설정으로 돌아가기` 버튼 추가, `Pick`의 `준비 N` 블록을 편집 가능한 `<textarea>`로 전환 |

## 4. 상세 계약

### 4.1 조건부 `page.route` (`tool/main/ui_mocks.py`, `tool/main/ui_capture.py`)

1. `uses_fixture(script: str | None) -> bool`: `script`가 비어 있지 않고 `"$ui.fixture"` 또는 `FIXTURE`(`"/__ui_fixture__/"`)를 포함할 때만 `True`.
2. `install(page, origin, route_mocks=(), *, trace=None, fixture: bool = True)`:
   - 기본값 `fixture=True`로 두어 기존 직접 호출자 및 테스트(`test_ui_preview.py`)의 호환성을 유지한다.
   - `ws` 목업은 기존처럼 `page.route_web_socket(...)`으로 등록한다.
   - `http`가 비어 있고 `fixture`가 `False`면 `page.route(...)`를 호출하지 않고 `api_url`만 반환한다.
   - `http`가 있으면 기존과 동일하게 루프백 정규식 route를 등록한다(목업과 `/__ui_fixture__/**` 모두 처리).
   - `http`가 비어 있고 `fixture`가 `True`면 `origin + FIXTURE + "**"`만 등록한다.
3. 호출처 정렬:
   - `ui_capture.setup_app()`: `ui_mocks.install(page, url, fixture=ui_mocks.uses_fixture(script))`
   - `ui_capture.captured()`: `ui_mocks.install(page, url, route.get("mocks", ()), trace=trace, fixture=ui_mocks.uses_fixture(route.get("ready")))`

### 4.2 `ui_scan.settled(page)`의 `lazy` 안전 대기 (`tool/main/ui_scan.py`)

`settled(page)`는 아래 순서로 이미지를 대기한 뒤 2프레임 레이아웃 안정화(`stable >= 2`)를 확인한다.

1. 대기 대상 필터:
   - 소스가 없는 이미지(`!i.currentSrc && !i.getAttribute('src') && !i.getAttribute('srcset')`)는 제외한다.
   - `i.loading === 'lazy'`인 이미지는 레이아웃 박스가 있고 뷰포트와 교차할 때만 포함한다(`i.getClientRects().length > 0 && (r.top >= 0 ? r.top < innerHeight : r.bottom > 0) && (r.left >= 0 ? r.left < innerWidth : r.right > 0)`). `display:none`이나 뷰포트 밖 `lazy` 이미지를 기다려 `PAGE_MS` 타임아웃이 나는 사고를 막는다.
   - `i.loading !== 'lazy'`(eager)는 소스가 있으면 기존처럼 포함한다.
2. 개별 이미지 대기 `waitImage(i)`:
   - `load`·`error` 리스너를 먼저 등록한 뒤 `if (i.complete) finish()`로 확인해 리스너 등록 직전 완료 레이스를 없앤다.
   - 로드 중 DOM에서 분리(`!i.isConnected`)되거나 개별 상한(예: 10초)에 도달하면 무한 대기하지 않고 종료한다.
   - 완료 후 `i.naturalWidth > 0`이면 `i.decode().catch(() => {})`까지 기다린다. `naturalWidth === 0`(404/손상)은 즉시 종료한다(`_watch()`가 이미 오류를 기록함).

### 4.3 `$ui.imagesReady`, 비파괴적 `decode()` 가드, `PROFILE_PROMPT` (`ui_capture.py`, `ui_live.py`, `ui_profile.py`)

1. <code>$ui.imagesReady(selector = 'img', ms = 15000)</code> (`ui_capture.HELPERS`):
   - `selector`에 매칭된 이미지 중 소스가 없는 요소는 제외한다. eager 이미지와 4.2절의 `inViewport(i)` 조건을 만족하는 lazy 이미지가 `complete`가 될 때까지(`load`/`error` + `isConnected` 감시, 전체 `ms` 데드라인 적용) 기다린다.
   - 완료 후 `naturalWidth === 0`이면 `new Error('Image failed to load: ' + (img.getAttribute('src') || img.currentSrc || selector))`로 명시적 실패를 던진다(깨진 이미지 은폐 금지).
   - `naturalWidth > 0`인 이미지마다 `await img.decode()`를 실행한다.
2. `ready` 실행 구간 한정 비파괴적 `HTMLImageElement.prototype.decode` 가드 (`ui_capture.py` 공유 JS 헬퍼, `ui_capture.readied()`와 `ui_live.result_picker()` 양쪽에서 사용):
   - 첫 호출이 `HTMLImageElement.prototype.decode`를 감싸고 마지막 호출의 `finally`가 원본을 복원한다. 각 호출은 종료 시 자신의 대기 타이머와 리스너를 정리한다.
   - `ui_live.result_picker()`는 `ui_improve.READY_MS` 안에 준비가 끝나지 않으면 가드를 정리한 뒤 부모에 `ui-ready-failed`를 보낸다.
   - 동작 조건:
     - `this.loading !== 'lazy' || this.complete || !this.isConnected || (!this.currentSrc && !this.getAttribute('src') && !this.getAttribute('srcset'))`이면 **즉시 `orig.call(this)`로 위임**한다.
     - 오직 `loading="lazy"`이면서 아직 로드 미완료(`!this.complete`)이고 DOM에 연결된 소스 보유 이미지일 때만, `load` 또는 `error` 이벤트(또는 `this.complete || !this.isConnected` 폴링 안전망)까지 기다린 뒤 **반드시 `orig.call(this)`를 호출해 반환**한다.
   - 검증 불변식:
     - 정상 `200 OK` `lazy` 이미지(`page.route` 활성 포함): `load` 완료 후 `orig.call(this)` 성공.
     - `404` / `500` / 빈 200 / 깨진 WebP `lazy` 이미지: `error`/`load` 후 `orig.call(this)`가 원래대로 `EncodingError: The source image cannot be decoded.`로 거부.
     - eager 이미지: 가드 미개입, 네이티브와 100% 동일.
     - DOM `loading` 속성, `KEPT`, `audit_page`, `impeccable detect`, `ui_adoption_verify.walk()` 구간: `finally` 원복 후 영향 0.
3. `PROFILE_PROMPT` (`tool/main/ui_profile.py`):
   - 비동기 `ready` 안내 문단 바로 뒤에 2문장만 추가: 하네스가 `ready` 이후 웹폰트와 뷰포트 내 이미지 디코드를 자동 대기하므로, `ready`에서 `loading="lazy"`나 오프스크린 이미지에 직접 `img.decode()`를 호출하지 말고 콘텐츠 마운트 확인 또는 <code>$ui.imagesReady(selector)</code>를 사용하라고 명시한다.

### 4.4 실패 시 이미지 진단 첨부 (`tool/main/ui_capture.py`)

- `readied()`의 `failed()`에서 예외가 발생했을 때(타임아웃 포함) 페이지가 살아 있으면 최대 3개의 미완료·깨진 `<img>`(`!i.complete || i.naturalWidth === 0`이면서 소스가 있는 요소)를 읽기 전용으로 조회한다(`try/except Exception`으로 네비게이션 파괴 방어).
- 뷰포트 안에서 깨진 이미지, 뷰포트 안에서 로딩 중인 이미지, 그 밖의 깨진 이미지, 나머지 순서로 상위 3개를 고른다.
- 형식: `f"이미지 미완료 · {diagnostic(src)[:160]} (loading={loading}, complete={complete}, {nw}x{nh}, {pos})"` (`pos`는 `in-view` / `offscreen` / `hidden`).
- 기존 `details` 목록 뒤에 중복 제거 후 합쳐 `context`에 붙인다. 미완료 이미지가 없는 일반 실패에는 아무 문구도 추가하지 않아 기존 테스트·로그 계약을 유지한다.

### 4.5 결함 프로필 자동 재사용 차단 (`tool/main/ui_improve.py`)

- `profiled()`의 재사용 판별을 순수 헬퍼 `_reusable_profile(old: dict, rid: str, origin: str, base: str) -> dict | None`으로 분리한다.
- 기존 조건(`id`, `origin`, `preview_base`, `previews.fault`, `cards`, `pictures`, `sparse_content`, `profile_shape`)에 더해 아래 중 하나라도 해당하면 재사용하지 않는다:
  1. `(old.get("stopped") or {}).get("reason") in ("ready", "app")`
  2. `old.get("diagnosis")` 안의 어떤 화면·폭 `part`라도 `isinstance(part, dict) and part.get("fault")`가 참인 경우.
  3. `diagnosis_failed`가 참인 경우. 촬영 실패 시 이 값을 기록하고 이전 버전의 실패 기록도 재개 전에 보존한다. 취소하거나 설정으로 돌아가도 유지하고, 프로필을 수정해 다시 미리 보거나 촬영에 성공하면 해제한다.
- 최신 런이 `shoot`에서 멈췄더라도 같은 `base`의 이전 정상 완료 런이 있으면 그 런으로 폴백하고, 모두 불합격이면 새로 `profile`을 탐색한다.

### 4.6 `shoot` / `critique` 중단 시 `confirm` 복귀 및 `ready` 수정 UX (`tool/main/ui_steps.py`, `web/src/components/UiImprove.tsx`)

1. 백엔드 `POST /api/ui/runs/{rid}/back` ([ui_steps.py](file:///C:/Users/dasdk/orca/workspaces/wiki-agent/dab/tool/main/ui_steps.py#L266)):
   - `with ui_improve._files, ui_improve._lock:` 안에서 워커 실행 여부 `(repo.name, rid) in ui_improve._workers`를 확인해 실행 중이면 409 거부한다.
   - 허용 전이:
     - `body.to == "confirm"`: `not run.get("oneshot")`이고 `not c.get("items")`이며, `(run["state"] == "waiting" and run["phase"] == "depth")` 또는 `(run["state"] == "stopped" and run["phase"] in ("shoot", "critique") and bool(run.get("proposed") or run.get("profile")))`.
     - `body.to == "depth"`: 기존과 동일(`run["state"] == "waiting" and run["phase"] == "presets" and not c.get("items")`).
   - `body.to == "confirm"` 업데이트 필드:
     - `phase="confirm"`, `state="waiting"`, `stopped=None`, `screens=None`, `candidates=None`, `diagnosis=None`, `diagnosis_base=None`.
     - `proposed`가 비어 있고 `profile`이 있으면 `proposed=run["profile"]`로 보정하고, `previews`는 그대로 보존한다.
2. 프런트엔드 ([UiImprove.tsx](file:///C:/Users/dasdk/orca/workspaces/wiki-agent/dab/web/src/components/UiImprove.tsx)):
   - `RunBar`: `!oneshot && !run.oneshot && run.state === 'stopped' && ['shoot', 'critique'].includes(run.phase) && !items.length && !!(run.proposed ?? run.profile)`일 때 `[재개]` 옆에 `← 화면·설정으로 돌아가기` 버튼을 표시하고 `POST /api/ui/runs/${run.id}/back` (`{ to: 'confirm' }`)를 호출한다.
   - `Pick`: 기존 읽기 전용 `<pre>{s}</pre>`였던 `준비 N` 목록을 상태 배열(`scriptEdits`, `key={i}`) 기반 `<textarea>`로 전환한다.
     - `준비 N` 편집 시 `parsed`의 해당 라우트 `ready`에 반영되고(공백만 남기면 `ready` 제거), `changed`가 `true`가 되어 `이 설정으로 다시 찍기`로 `repreview`를 거쳐 검증·저장된다.
     - `proposed`가 바뀌면 `Pick`의 기존 `key={JSON.stringify(run.proposed)}`로 상태가 깨끗이 초기화된다.
     - 여러 라우트가 같은 `ready` 문자열을 쓰지는 않으나(`profile_shape`가 `(path, ready)` 유일성 강제, 단 다른 `path`에 같은 `ready` 문자열은 가능!), `scripts` 인덱스 매핑 시 `indexOf` 대신 중복 없는 인덱스 또는 라우트별 고유 슬롯 매핑이 꼬이지 않도록 `const scripts = [...new Set(proposed.routes.flatMap((r) => r.ready ? [r.ready] : []))]`로 일관되게 매핑한다.

## 5. 일괄 구현 시 주의할 함정 가이드

1. `ui_mocks.install()` 기본값 유지: `fixture: bool = True` 기본값을 생략하면 `test_ui_preview.py`의 직접 호출 테스트가 깨진다. `setup_app()`과 `captured()`에서만 명시적으로 `fixture=ui_mocks.uses_fixture(...)`를 넘긴다.
2. `settled()`의 `display:none` `lazy` 이미지 교착 방지: `getBoundingClientRect().top < innerHeight`만 검사하면 `display:none` 요소(`top === 0`)가 통과해 `load` 이벤트를 영원히 기다린다. 4.2절의 두 축 교차 검사를 사용한다. 아직 크기가 0인 이미지도 뷰포트 상단이나 왼쪽 경계에 있으면 기다린다.
3. `decode()` 가드와 깨진 이미지 회귀 방지: 가드는 반드시 `load`/`error` 후 `orig.call(this)`를 호출해야 하며 에러를 절대 `catch`해 삼키지 않는다. 404/손상 바이트/빈 200 이미지에 대한 실브라우저 회귀 테스트로 이를 증명한다.
4. `decode()` 가드 원복 및 동시 호출: 마지막 `ready` 종료 시 `finally`에서 반드시 `HTMLImageElement.prototype.decode = orig`로 복원한다. 가드 함수 내부는 `this` 기준으로 동작해 `Promise.all(imgs.map(i => i.decode()))` 병렬 호출에도 안전해야 한다.
5. `back()` 상태 정합성: `shoot`/`critique`(`stopped`) → `confirm` 복귀 시 `state="waiting"`, `stopped=None`, `diagnosis_base=None` 중 하나라도 빠지면 `Pick` 버튼이 비활성화되거나 `repreview`/`confirm`이 409를 반환하거나 낡은 체크포인트가 오재사용된다.
6. `ui_improve.py` 복잡도 및 순환 import: `taken()`을 건드리지 않고, `profiled()`는 `_reusable_profile()`로 추출한다. `ui_mocks.py`는 하위 리프 모듈을 유지한다.
7. `web` 빌드·브라우저 테스트 동기화: `UiImprove.tsx` 수정 후 `npm --prefix web run lint`, `npm --prefix web run build`를 실행한 뒤 `web/tests/ui_repair_browser.py`를 돌린다(빌드 전에는 브라우저 테스트가 구 `dist`를 본다).

## 6. 검증 기준

### 필수 자동 테스트 (신규 회귀 테스트 포함)

1. `tool/test_ui_preview.py` / `tool/test_ui_scan.py`:
   - `ui_mocks.install(..., fixture=False)`일 때 `http` mock이 없으면 `page.route` 미등록, `uses_fixture()` 참일 때만 `fixture` route 등록 검증.
   - 실브라우저(`page.route` 활성 + 동적 `<img loading="lazy">` + 100~200ms 서버 지연):
     - `settled()`가 조기 종료하지 않고 `complete === true && naturalWidth > 0`까지 대기함을 검증.
     - `readied()`가 `loading="lazy"` 이미지의 `await img.decode()`를 성공시키고, `finally` 후 `HTMLImageElement.prototype.decode`가 원복됨을 검증.
     - `readied()`가 404 및 손상 바이트 `loading="lazy"` 이미지에서는 여전히 `Stop("ready")`로 실패하고 미완료 `<img>` 진단을 포함함을 검증.
     - <code>$ui.imagesReady()</code>가 정상 `lazy`/eager 이미지를 통과시키고, 오프스크린 `lazy`에서 교착하지 않으며, 깨진 이미지에서는 실패함을 검증.
   - `ui_live.result_picker()`에 `lazy` `decode()` 가드가 포함되고, `page.route` 활성 상태의 동적 `lazy` 이미지에서도 `ui-ready-failed` 없이 완료됨을 검증.
2. `tool/test_ui_scan.py` / `tool/test_ui_improve.py`:
   - `profiled()`가 `diagnosis`에 `fault`가 있거나 `stopped.reason in ("ready", "app")`인 런을 재사용하지 않고 이전 정상 런 또는 새 탐색으로 진행함을 검증.
   - `POST /api/ui/runs/{rid}/back`이 `stopped` 상태 `shoot`/`critique`에서 `confirm`(`state="waiting"`, `stopped=None`, `diagnosis=None`, `diagnosis_base=None`)으로 복귀시키고, 워커 실행 중·후보 생성 후·`oneshot` 런은 409로 거부함을 검증.
3. `web/tests/ui_repair_browser.py`:
   - `shoot` `stopped` 상태에서 `← 화면·설정으로 돌아가기` 버튼 노출 및 클릭 시 `/back` `{to: "confirm"}` 전송, `confirm` 복귀 후 `준비 N` `<textarea>` 편집 → `이 설정으로 다시 찍기` 시 수정된 `ready` 문자열이 `/preview` payload로 전송됨을 실브라우저 검증.

### 최종 게이트

```text
python -m ruff check tool
python tool/debt.py check
python tool/lint.py --check --no-wiring --wiki .
python -m pytest tool/test_ui_preview.py tool/test_ui_scan.py tool/test_ui_improve.py tool/test_ui_profile.py tool/test_ui_adoption_review.py -n auto
npm --prefix web run lint
npm --prefix web run build
python web/tests/ui_repair_browser.py
```
