# 화면 개선 1단계 촬영 실패 근본 해결 및 2슬롯 모델 역할 분리 명세

## 1. 배경과 실측 진단 요약

2026-12-26 `realtime-screen-translator` 동일 커밋(`6a4bb4c806c53f6de9c51d99004f2403ce99b835`)에서 `[화면 개선]`을 실행했을 때, `agy:gemini-4-neon-xhigh`(`f8f6b1f2`)는 7개 화면을 모두 촬영했지만 `codex:gpt-6.3-astra`(`481d1fb6`)는 15개 화면을 발굴하고도 모든 화면이 `촬영 실패`로 끝났다. 실제 런 레코드, Codex 세션 로그, 워크트리 파일시스템 타임스탬프를 대조해 확인한 5가지 결함은 다음과 같다.

| 번호 | 결함 | 실제 코드 위치 | 실측 근거 |
| --- | --- | --- | --- |
| 1 | `installed()`가 `shutil.copytree(src, dst, symlinks=False)`로 복사해 pnpm의 Windows Directory Junction(108개)을 역참조 파괴 | `tool/main/ui_improve.py` (`installed`) | 워크트리에서 `npm run dev` 실행 시 ESM Vite 8이 `.pnpm` 바깥에서 `import 'rolldown'`을 해석하다 즉시 종료 코드 1 (`ERR_MODULE_NOT_FOUND`). Neon 런은 `scripts/live.mjs`의 `corepack pnpm build`가 깨진 `node_modules`를 자동 재링크해 우연히 통과 |
| 2 | `PROFILE_PROMPT`의 `"binds to 127.0.0.1"` 문구가 `0.0.0.0` 리슨 통합 런처를 배제하도록 오해를 유발 | `tool/main/ui_profile.py` (`PROFILE_PROMPT`) | Astra가 `src-tauri/src/bin/web-host.rs`의 `0.0.0.0` 바인딩을 읽고 공식 `node scripts/live.mjs` + `e2e/seed.json`을 스스로 탈락시킨 뒤 `npm run dev` + 목업으로 우회 |
| 3 | `preview:repair`가 워크트리 밖 원본 체크아웃을 상대경로(`../../realtime-screen-translator/...`)로 호출해 전 화면 HTTP 500 발생 | `tool/main/ui_profile.py` (`profile_shape`), `tool/main/ui_steps.py` | 원본 Vite와 워크트리 루트가 충돌해 `GET /`는 200이지만 `/node_modules/.vite/deps/*.js`가 전부 HTTP 500을 반환 |
| 4 | 프리뷰 하네스에 전역 스크립트 5xx 부트 실패 조기중단과 앱 런타임 stderr 전달이 없음 | `tool/main/ui_capture.py` (`readied`), `tool/main/ui_steps.py` (`_preview`), `tool/main/oneshot_look.py` (`served`) | 15개 화면 x 2개 폭마다 15초 타임아웃을 끝까지 대기해 11/15 화면 `촬영 실패`까지 820초·111만 토큰 낭비, Vite 500 원인 스택트레이스 미수집 |
| 5 | `refactor._remnants()`가 `node_modules` 내부의 정상 pnpm Junction까지 외부 링크와 동일하게 거부 | `tool/main/refactor.py` (`_remnants`, `_remove_tree`), `tool/main/ui_improve.py` (`dropped`) | 성공 완료된 `ui-survey-f8f6b1f2` 워크트리와 Rust `target/` 폴더가 `dropped()`에서 조용히 건너뛰어져 영구 누수 |

추가로 과거 실제 런(`ai-generation/596ca89f` 24화면 111턴 5,984만 토큰, `wiki-agent/209adb25` 12화면 29턴 2,536만 토큰, `realtime-screen-translator/f8f6b1f2` 7화면 19턴)을 측정한 결과, 전체 지연과 토큰의 70% 이상이 이미 확정된 계약을 전개하거나 국소 패치·형식 보정을 수행하는 반복 턴(`studio:fanout`, `studio:gate-repair`, `revise`, `variants`, `compose`, `:repair`)에 집중되어 있다.

---

## 2. 목표와 비목표

### 목표

1. 트랙 1(1단계 촬영 실패 및 워크트리 누수 근본 해결):
   - pnpm을 포함한 `node_modules` 내부 링크·정션을 워크트리 내부 경로로 안전하게 격리 복제하고, 원본 체크아웃을 절대 오염시키지 않으며, 종료·취소·재개 시 워크트리와 Cargo `target/`을 누수 없이 회수한다.
   - `PROFILE_PROMPT`와 `profile_shape()`의 바인딩·경로 계약을 정정해 저장소 통합 런처를 정당하게 우선 사용하고 워크트리 밖 상대경로 탈출 명령을 차단한다.
   - 전역 JS 번들 5xx 부트 실패를 조기 감지해 15개 화면 연속 타임아웃을 차단하고, 마스킹된 런타임 앱 stderr를 `preview:repair`에 전달한다.
2. 트랙 2 안 A(2슬롯 모델 역할 분리, 하드코딩 없음):
   - `[화면 개선]` 시작 카드에 메인 모델(진단·설계, 필수)과 보조 모델(전개·보정·빠른 수정, 선택 — 비우면 메인 상속) 2슬롯을 둔다. 기존 4·5단계 구현 워커 모델(PR #597)은 유지한다.
   - 모든 LLM 호출 지점, `ui_sessions` 워밍 세션 풀, `effort`/`isolated` 계산, `Worker.live()` 실시간 표시, `spent.by_role` 비용 기록, 멈춤 상태 모델 교체 API가 2슬롯 역할과 100% 일관되게 동작한다.
   - 레거시 런 JSON(`role`만 존재)과 `oneshot_ui.py`(PR #626)의 재사용 경로를 깨뜨리지 않는다.

### 비목표

- 특정 모델 ID나 이름(`astra`, `neon`, `helium` 등)을 코드에 하드코딩해 역할을 자동 분기하지 않는다.
- 특정 저장소(`realtime-screen-translator`)나 특정 번들러(`vite`) 전용 분기를 추가하지 않는다.
- 단계별 개별 오버라이드 매트릭스(안 B)는 이번 범위에 넣지 않는다.
- 기존 `test_refactor_worktree.py`의 외부 링크 보호 보안 불변식을 약화시키지 않는다.

---

## 3. 구조 제약과 모듈 배치 (Debt / Ratchet 준수)

`tool/main/ui_improve.py`는 현재 807줄이며 `.wiki/ratchet.json`은 파일 줄 수, 함수 순환 복잡도(`cc`), 중첩 깊이(`nesting`), 신규 순환 의존성(`cycles`), 신규 함수 내부 지연 import(`deferred_imports`)를 검사한다. 구현은 아래 모듈 경계를 지킨다.

| 파일 | 구분 | 책임 |
| --- | --- | --- |
| `tool/main/ui_deps.py` | 신규 | `node_modules` 격리 복제(내부 링크·정션 재매핑, `.bin` shim 경로 보정, `.vite` 등 휘발 캐시 제외), 내부 링크 검증 헬퍼, 안전한 링크 비추적 트리 삭제 헬퍼 |
| `tool/main/ui_roles.py` | 신규 | `main`/`fast` 2슬롯 스키마, 단계별 슬롯 매핑 테이블, 레거시/`oneshot_ui` 호환 해석(`resolve`), 시작·교체 시 사전 검증(`validate_roles`), `spent.by_role` 집계 헬퍼 |
| `tool/main/ui_improve.py` | 수정 | `installed()`를 `ui_deps`로 위임, `asked()`/`start()`/`live()`/`resume()`에 2슬롯 연동, `POST /api/ui/runs/{rid}/models` 라우트 추가(얇은 연결만 추가해 복잡도와 줄 수 증가 억제) |
| `tool/main/refactor.py` | 수정 | `_remnants()`/`_remove_tree()`가 `ui_deps` 기준으로 `node_modules` 내부 자기참조 링크만 허용·안전 삭제하도록 정합; `turn()`/`_turn()`에 명시적 `role` 인자 지원 및 `Worker.live()`에 활성 `role`/`slot` 노출 |
| `tool/main/ui_profile.py` | 수정 | `PROFILE_PROMPT`의 `127.0.0.1`/`0.0.0.0` 통합 런처 계약 명확화 및 워크트리 탈출 금지 안내; `profile_shape()`에 `command`/`backend.command`의 워크트리 상향 탈출 경로 토큰 검사 추가 |
| `tool/main/oneshot_look.py` | 수정 | `served()`가 기존 `yield url` 시그니처를 유지한 채 런타임 앱 로그를 안전하게 tail 읽기할 수 있는 선택적 메커니즘 제공(부모 `seek(0)`으로 자식 파일 오프셋이 망가지지 않도록 독립 읽기 핸들 사용) |
| `tool/main/ui_scan.py` | 수정 | `_servers()`가 프런트·백엔드 런타임 로그 tail reader를 `ContextVar` 또는 콜백으로 노출해 `_preview()`가 치명 오류 시 마스킹된 stderr를 읽을 수 있게 연결 |
| `tool/main/ui_capture.py` | 수정 | `_watch()`에서 `DRAWN["script"]` 5xx/연결 실패 추적, `readied()`에서 메인 스크립트 5xx + 빈 DOM 부트 실패 조기 종료 및 구조화된 `fatal_scripts` 메타데이터 전달 |
| `tool/main/ui_steps.py` | 수정 | `_preview()` 전역 스크립트 5xx 서킷브레이커 + 런타임 stderr 첨부, `_preview_failure()` 진전 판정 정합, `preview:repair`의 역할 선택(앱 기동/번들 실패는 `main`, 개별 화면 `ready`/`sparse` 보정은 1차 `fast` 후 재실패 시 `main` 에스컬레이션) |
| `tool/main/ui_critic.py`, `ui_candidates.py`, `ui_references.py`, `ui_mockup_studio.py`, `ui_mockups.py`, `ui_compose.py`, `ui_variants.py`, `ui_worker.py` | 수정 | 모든 `asked()`/`turn()`/`refine_effort()`/`isolated_for()` 호출이 `run["role"]` 직참조 대신 `ui_roles.resolve(run, stage)`를 사용하도록 일괄 정렬; `ui_worker.py`가 자식 워커의 역할별 비용(`by_role`)과 활성 `live.role`을 집계 |
| `tool/main/ui_sessions.py` | 수정 | `refine_effort()`/`isolated_for()`가 항상 해당 턴의 실제 `effective_role`을 받도록 유지·보강 |
| `tool/main/oneshot_ui.py` | 수정 | `prepare_run()`이 생성한 레코드가 `ui_roles`와 호환되도록 확인(기존 `role` 유지, 선택적으로 `roles` 정규화) |
| `web/src/components/UiRoles.tsx` | 신규 | 시작 카드 2슬롯 모델 선택기, `RunBar` 모델 메타 포맷터, 멈춤 상태 `[모델 바꾸기]` 패널 |
| `web/src/components/UiImprove.tsx` | 수정 | 시작 카드에 `UiRoles` 배치, `Run` 타입에 `roles`/`live.role`/`spent.by_role` 반영, `RunBar`에 실시간 실행 모델 표시 및 멈춤 시 모델 변경 연결 |

신규 모듈 `ui_deps.py`와 `ui_roles.py`는 `ui_improve.py`를 import하지 않는 하위 계층으로 두어 순환 의존성(`cycles`)과 지연 import(`deferred_imports`)가 늘어나지 않게 한다.

---

## 4. 트랙 1 상세 명세: 1단계 촬영 실패 및 워크트리 누수 근본 해결

### 4.1 `tool/main/ui_deps.py`: `node_modules` 격리 복제와 내부 링크 판별

#### A. 원본 격리 복제 (`copy_node_modules(src: Path, dst: Path) -> None`)

1. 진입 가드:
   - `src` 자체가 존재하지 않거나, `src.is_symlink()`이거나 `common.is_junction(src)`이면 아무것도 복사하지 않거나 거부한다(원본 자체가 외부 링크인 경우 따라가지 않음).
   - `dst`가 이미 존재하면 기존 `installed()`와 같이 건너뛴다.
2. 정규화 헬퍼 (`read_link_target(link: Path) -> Path | None`):
   - `os.readlink(link)`로 대상 경로를 읽는다.
   - Windows에서 `os.readlink()`가 Junction에 대해 `\\?\C:\...` 또는 `\\?\UNC\server\share\...` 접두사를 붙이는 점을 반드시 처리한다. `\\?\UNC\`는 `\\`로, `\\?\`는 제거한 뒤 `Path`로 변환한다.
   - 상대 링크라면 `link.parent / raw_target`으로 결합한다.
   - `os.path.normpath` + `Path.resolve(strict=False)` 수준으로 정규화해 비교 가능한 절대 경로를 반환한다.
3. 내부 링크 판별 (`internal_target(link: Path, modules_root: Path) -> Path | None`):
   - `modules_root_real = Path(os.path.realpath(modules_root))`
   - `target = read_link_target(link)`가 존재하고, `os.path.normcase(target)`가 `os.path.normcase(modules_root_real)` 내부(`relative_to` 성립, 자기 자신 제외)에 있으면 `relative = target.relative_to(modules_root_real)`를 반환한다.
   - 그 외(외부 폴더 가리킴, 다른 드라이브, `..`로 `modules_root` 탈출)는 `None`을 반환한다.
4. 2-Pass 격리 복제:
   - Pass 1 (실제 디렉터리 및 일반 파일 복사):
     - `src`를 `os.walk(..., followlinks=False)` 또는 `os.scandir()` 재귀로 순회한다.
     - 최상위 휘발 캐시 디렉터리(`.vite`, `.vite-temp`, `.vitest-cache`, `.cache`)는 복사하지 않는다(stale 번들 캐시 500 예방 및 복사 시간 단축).
     - 각 엔트리가 symlink 또는 Windows Junction(`entry.is_symlink() or is_junction(entry)`)이면 안으로 재귀하지 않고 `links` 목록에 `(rel_entry, entry)`로 기록한다.
     - 일반 파일은 `shutil.copy2`로 복사한다.
     - `.bin` 디렉터리 아래 텍스트 shim 파일(`.cmd`, `.ps1`, 확장자 없는 셸 스크립트 중 64 KiB 이하이고 NUL 바이트가 없는 파일)은 원본 `src_root` 절대경로(Windows 백슬래시, 슬래시, 소문자/대소문자 변형)가 들어 있으면 `dst_root` 경로로 치환해 쓴다. 이로써 pnpm이 생성한 `vite.cmd` 등의 `NODE_PATH`가 원본 체크아웃을 참조하지 않고 워크트리 내부 `.pnpm`을 가리키도록 격리한다.
   - Pass 2 (링크·정션 재매핑 생성):
     - `links` 목록의 각 `(rel_entry, src_entry)`에 대해 `rel_target = internal_target(src_entry, src)`를 계산한다.
     - `rel_target`이 `None`이 아닌 경우(원본 `node_modules` 내부 자기참조 링크):
       - `dst_entry = dst / rel_entry`, `dst_target = (dst / rel_target).resolve(strict=False)`.
       - 대상이 디렉터리이고 Windows라면 `_winapi.CreateJunction(str(dst_target), str(dst_entry))`로 관리자 권한 없이 Junction을 생성한다.
       - POSIX이거나 파일 symlink라면 `os.symlink(os.path.relpath(dst_target, dst_entry.parent), dst_entry)`를 생성한다. Windows에서 파일 symlink가 `OSError`(예: `WinError 1314`)로 실패하면 `dst_target`이 파일일 때 `shutil.copy2(dst_target, dst_entry)`로 폴백한다.
     - `rel_target`이 `None`인 경우(원본 `node_modules` 밖을 가리키는 링크):
       - 원본 `repo_root` 내부의 워크스페이스 패키지 디렉터리(`repo_root` 내부이고 `src` 밖)를 가리키는 링크는 워크트리 격리를 위해 일반 복사를 수행하되, `dst` 안에 외부 타깃 링크를 절대 만들지 않는다.
       - `repo_root` 밖을 가리키는 링크는 보안상 건너뛴다.
   - 실패 원자성: 복제 도중 예외가 나면 반쯤 복사된 `dst`를 `remove_tree_safe(dst)`로 정리한 뒤 예외를 전파한다.

#### B. 안전한 링크 판별과 트리 삭제 (`refactor.py` 정합)

1. `refactor._remnants(path: Path, files: bool = False, *, modules_root: Path | None = None) -> bool`:
   - `path` 바로 아래 `node_modules` 엔트리 자체가 symlink/junction이면 `modules_root`가 아직 `None`이므로 즉시 `False`를 반환한다. 이로써 `test_refactor_worktree.py`의 `test_checkout_and_teardown_do_not_follow_links`(`path/node_modules -> external_target`) 불변식이 100% 유지된다.
   - 실제 디렉터리 `child.name == "node_modules"` 안으로 진입할 때만 `modules_root = child`를 넘긴다.
   - `modules_root is not None`인 하위에서 `child.is_symlink() or is_junction(child)`를 만나면:
     - `ui_deps.safe_internal_link(child, modules_root)`가 참(대상이 `modules_root` 내부에 존재하고 `child`와 그 조상 경로에 탈출이 없음)일 때만 허용하고 안으로 재귀하지 않는다.
     - 대상이 `modules_root` 밖을 가리키거나 깨진 외부 링크이면 즉시 `False`를 반환한다.
   - `modules_root is None`인 영역에서는 기존과 동일하게 어떤 symlink/junction도 즉시 `False`다.
2. `refactor._remove_tree(path: Path) -> None` (위임: `ui_deps.remove_tree_safe`):
   - 트리를 삭제할 때 symlink와 Windows Junction은 절대로 내부로 재귀하거나 타깃에 `chmod`를 걸지 않고, 링크 엔트리 자체만 제거한다(Windows Junction은 `os.rmdir(p)` 또는 `os.unlink(p)`, symlink는 `os.unlink(p)`).
   - 읽기 전용 일반 파일/디렉터리만 기존 `_writable` 방식으로 권한을 풀어 삭제한다(`_writable`의 링크 거부 가드는 유지).
   - 결과적으로 `ui_improve.dropped()`가 pnpm 워크트리의 Cargo `target/`을 `CARGO`로 정상 회수하고 워크트리를 완전히 삭제한다.

### 4.2 `tool/main/ui_profile.py`: 바인딩 계약 명확화와 워크트리 탈출 명령 차단

1. `PROFILE_PROMPT` 개정:
   - 호스트 바인딩 지침을 두 경우로 명확히 분리한다:
     - 저장소가 이미 제공하는 통합 실행 스크립트나 서버(예: `node scripts/live.mjs`, 백엔드+프런트 통합 앱 등)가 `PORT`와 `APP_DATA_DIR`을 받고 `0.0.0.0` 또는 `127.0.0.1`로 리슨해 `http://127.0.0.1:$env:PORT/`에 200으로 응답한다면, `0.0.0.0` 바인딩을 이유로 거부하고 mock 전용 dev 서버로 우회하지 말고 실제 통합 실행 명령과 `seed`를 우선 사용한다.
     - 호스트 인자를 직접 지정하는 프런트엔드 dev 서버(Vite 등)를 실행할 때는 IPv6 `[::1]` 전용 바인딩을 막기 위해 `--host 127.0.0.1 --port $env:PORT --strictPort`를 지정한다.
   - 워크트리 격리 지침 추가:
     - 실행 명령과 설정 경로는 반드시 현재 워크트리(`.`) 내부만 참조한다. 상위 경로(`../../<repo>/...`)로 원본 체크아웃의 `node_modules`나 설정 파일을 호출하지 않는다.
2. `profile_shape()` 워크트리 탈출 경로 검증 (`_escapes_worktree(command: str) -> str | None`):
   - `command`와 `backend.command`의 PowerShell/셸 명령을 `shell.invocations()` 또는 따옴표 인식 토크나이저로 분해한다.
   - `;`로 구분된 명령 시퀀스에서 `Set-Location` / `cd` / `Push-Location` / `--prefix <dir>` 등으로 내려간 상대 하위 깊이를 추적한다.
   - 어떤 토큰(또는 `--config=...` 같은 `key=value` 인자의 값)이 `..` 세그먼트를 포함해 현재 상대 깊이를 초과해 워크트리 루트 바깥으로 벗어나면(예: 루트 깊이 0에서 `../...` 또는 `../../...`, 깊이 1 `frontend`에서 `../../...`) 검증 오류를 수집한다:
     - 에러 메시지: `"{prefix}`command` 는 워크트리 밖 경로(`{token}`)를 참조할 수 없다. 현재 워크트리 안의 파일과 패키지를 사용하라."`
   - 반면 깊이 1(`Set-Location frontend; ... ../shared/config.js`)처럼 워크트리 내부에 머무는 상대 경로는 허용한다(모노레포 오탐 방지).

### 4.3 런타임 앱 로그 tail 전달 + 전역 스크립트 5xx 조기중단 서킷브레이커

#### A. `tool/main/oneshot_look.py` (`served`)

1. 기존 `served(tree, cmd, data, stopped=never, base=None, *, port=None, ready_path="/")` 시그니처와 `yield url` 반환값은 그대로 유지한다.
2. 선택적 키워드 인자 `on_log: Callable[[Callable[[], str]], None] | None = None`을 추가한다.
3. 로그 파일은 `tempfile.TemporaryFile` 대신 `tempfile.NamedTemporaryFile(mode="w+", encoding="utf-8", errors="replace", delete=False)`를 사용한다(또는 `data`가 임시 디렉터리면 `data` 밖 시스템 임시 파일).
   - 이유: Windows에서 자식 프로세스와 파일 디스크립터를 공유하는 `TemporaryFile`에 부모가 `seek(0)`을 호출하면 공유 파일 오프셋이 0으로 되돌아가 자식 출력이 앞부분을 덮어쓰는 결함이 생긴다.
   - `read_log()` 클로저는 해당 임시 파일 경로를 별도의 읽기 전용 핸들로 `open(log_path, encoding="utf-8", errors="replace")`해 읽어 `excerpt(..., LOG_LIMIT)`를 반환한다.
   - `finally`에서 `apps.reap()` 완료 후 로그 핸들을 닫고 `Path(log_path).unlink(missing_ok=True)`로 확실히 정리한다.
4. `ui_scan.py`의 `_servers()`는 프런트와 백엔드(존재 시)의 `read_log` 클로저를 `ContextVar` (`_current_logs`)에 바인딩하고, `ui_scan.app_log() -> str` 헬퍼를 제공한다. `ui_scan.app_log()`는 각 로그 tail을 `ui_capture.diagnostic()`과 `oneshot_look.excerpt(..., 2000)`로 마스킹·절삭해 반환한다.

#### B. `tool/main/ui_capture.py` (`_watch`, `readied`, `captured`)

1. `_watch()`에 `script_5xx: list[str]` 추적을 추가한다:
   - `response` 이벤트에서 `r.request.resource_type == "script"`이고 `r.status >= 500`이면 정규화된 경로(`urlsplit(r.url).path[:160]`, 쿼리 제거)와 상태 코드를 `script_5xx`에 기록한다.
   - `requestfailed`에서 `r.request.resource_type == "script"`이고 `r.failure`가 `net::ERR_CONNECTION_REFUSED` 등 연결 실패(단순 `net::ERR_ABORTED` 제외)인 경우도 기록한다.
2. `readied()` 조기 실패 조건(오탐 방지 가드 포함):
   - 최초 `script_5xx`가 기록된 시점(`first_script_5xx`)부터 2.5초 유예 후에도:
     - `window.__uiReady === null`이고,
     - 진행 중인 same-origin API 요청(`pending`)이 없으며,
     - 페이지 본문 텍스트가 사실상 비어 있음(`(document.body?.innerText || '').trim().length < 5`)이 확인되면,
     - 15초 타임아웃을 기다리지 않고 즉시 `refactor.Stop("ready", ...)`를 발생시킨다.
   - 이 예외(및 일반 15초 타임아웃에서 `script_5xx`가 비어 있지 않은 경우)에 구조화된 속성 `exc.fatal_scripts = list(dict.fromkeys(script_5xx))[:5]`를 부착한다(또는 `Stop`에 선택 필드 `meta: dict | None = None` 추가).
   - 페이지가 정상 텍스트를 렌더링했거나 `window.__uiReady === true`가 되면 `script_5xx`가 있었더라도 조기 종료하지 않는다.

#### C. `tool/main/ui_steps.py` (`_preview`, `_preview_failure`, `previewed`)

1. 전역 스크립트 5xx 서킷브레이커 (`_preview`):
   - 루프 진행 중 `succeeded_pictures` (전체 성공 사진 수)와 `fatal_bundle_screens` (성공 사진 0장이면서 `fatal_scripts`가 보고된 화면 수 및 공통 경로 목록)를 추적한다.
   - 서로 다른 2개 화면 연속으로 성공 사진 0장 + `fatal_scripts` 발생(단, `succeeded_pictures == 0`)이 확인되면:
     - 남은 3..N번 화면을 순회하지 않고 즉시 프리뷰 루프를 중단한다.
     - `server_log = ui_scan.app_log()`를 읽어 `previews["fault"]`에 명확한 요약과 마스킹된 서버 로그를 기록하고 `previews["kind"] = "bundle"`로 설정한다.
     - 예: `"앱이 스크립트 500 오류로 화면을 띄우지 못했다 — {공통 스크립트 경로}\n\n{server_log}"`
   - 이미 1개 이상 화면의 사진 촬영에 성공(`succeeded_pictures > 0`)했거나, `fatal_scripts`가 없는 일반 `ready` 스크립트 오타/특정 라우트 오류는 서킷브레이커가 발동하지 않고 기존처럼 나머지 화면을 계속 촬영한다(`wiki-agent/5d0fbff2` 같은 부분 성공 케이스 보존).
2. `_preview_failure()` 진전 판정 정합성:
   - 서킷브레이커 발동 시 `previews["fault"]`가 비어 있지 않은 전역 문자열(`kind="bundle"`)로 기록되므로, 화면별 부분 실패 튜플 `(fault_count, len(failed))`와 섞이지 않는다.
   - 1차 실패가 `kind="exited"`(예: `rolldown`)였고 2차 실패가 `kind="bundle"`(Vite 500 + 서버 stderr)이면 정규화된 `failure` 문자열이 다르므로 즉시 2차 `preview:repair`로 진입하고, 모델은 실제 서버 stderr를 보고 근본 원인을 고친다.
   - `diagnostics`에 `server_log` 필드를 data-only로 포함하되 2,000자 이내 마스킹 텍스트로 제한한다.

---

## 5. 트랙 2 안 A 상세 명세: `[화면 개선]` 2슬롯 모델 역할 분리

### 5.1 데이터 스키마와 하위 호환성 (`tool/main/ui_roles.py`)

#### A. 런 레코드 저장 형식

새 런의 JSON은 다음 필드를 갖는다:

```json
{
  "role": { "model": "<main-model>", "effort": "<main-effort>" },
  "roles": {
    "main": { "model": "<main-model>", "effort": "<main-effort>" },
    "fast": { "model": "<fast-model>", "effort": "<fast-effort>" }
  }
}
```

- `roles.fast`는 선택 사항이다. 사용자가 보조 모델을 지정하지 않으면 `roles.fast`는 저장하지 않거나 `{"model": "", "effort": ""}`로 정규화하고, 실행 시 `roles.main`을 상속한다.
- `run["role"]`은 항상 `roles["main"]`과 동일한 값으로 동기화한다. 기존 UI, 테스트, 원샷 연동, 레거시 코드 어디서 `run["role"]`을 읽어도 깨지지 않는다.
- 레거시 런(`roles` 키 없음)과 `oneshot_ui.py` 런(`role`만 있음)은 `ui_roles.roles_of(run)`가 `{"main": run["role"], "fast": None}`으로 읽는다.

#### B. 단계별 슬롯 매핑 (단일 진실 공급원: `ui_roles.slot_for(...)`)

모델 이름 하드코딩 없이 단계(테마)만으로 슬롯을 결정한다.

| 슬롯 | 담당 단계 및 호출 위치 | 결정 기준 |
| --- | --- | --- |
| `main` | `profile` (`ui_improve.profiled`) | 레포 구조·라우터·상태·진입경로 심층 발굴 |
| `main` | `critique`, `critique:consistency` (`ui_critic.critiqued`) | 구성 판정, 액션 추출, 교차 화면 비평 |
| `main` | `identity` (`ui_candidates.identified`) | 목적·보존·창발적 컨셉 2종 + 웹 검색 |
| `main` | `identity:review` (`ui_references._review(..., verify=False)`) | 웹 검색(`WebSearch,WebFetch`)과 대체 레퍼런스 탐색 포함 |
| `main` | `studio:keystone`, `studio:polish` (`ui_mockup_studio.Studio.lock`) | 대표 화면과 디자인 시스템·토큰·셸 최초 확립 및 마감 |
| `main` | `revise` 중 `deep=True` 또는 `take` 포함 또는 다중 화면 (`len(targets) > 1`) (`ui_mockups.generated`) | 구조적 재편·타 후보 이식·다화면 정합 |
| `main` | `preview:repair` 중 앱 전역 실패(`previews["fault"]` 존재) 또는 2회차 재보정(`attempts >= 1`) (`ui_steps.previewed`) | 기동 명령·빌드·프록시 등 근본 원인 해결 및 1차 `fast` 보정 실패 시 자동 에스컬레이션 |
| `main` | `legacy_built` (`ui_candidates.legacy_built`) | 구 커밋 기반 런 호환 |
| `fast` | `studio:fanout` (`ui_mockup_studio.Studio.spread(..., failing=None)`) | 확정된 Keystone 계약·토큰·셸을 나머지 화면에 전개 |
| `fast` | `studio:gate-repair` (`ui_mockup_studio.Studio.spread(..., failing=...)`) | 감사 결함 국소 수정 |
| `fast` | `compose`, `compose:consistency-repair`, `sync_system` (`ui_compose._render`) | 선택 화면 조합·셸 동기화 |
| `fast` | `revise` 중 단일 화면 국소 수정(`not deep`, `not take`, `len(targets) == 1`) (`ui_mockups.generated`) | 핀·우클릭·짧은 텍스트 `ui-patch` 수정 |
| `fast` | `variants` (`ui_variants.mockup_variants`) | 요소 3변형 생성(단일 턴 + 폴백) |
| `fast` | `identity:verify` (`ui_references._review(..., verify=True)`) | 재촬영 레퍼런스 keep/drop 단순 시각 판정(도구 없음) |
| `fast` | `preview:repair` 1차(`attempts == 0`) 중 앱 정상 기동 + 개별 화면 `ready`/`sparse` 보정 (`ui_steps.previewed`) | 셀렉터·`empty_mocks` 보정 |
| `fast` | `asked():repair` (모든 단계의 JSON/펜스/글자수 스키마 형식 수리, `ui_improve.asked`) | 이미 생성된 응답의 형식·길이 위반만 빠르게 수정 |

#### C. 역할 해석과 `effort` / `isolated` / 워밍 세션 정합성 (치명 결함 방지 규칙)

1. `ui_roles.resolve(run: dict, slot: str) -> tuple[str, dict]`:
   - `slot == "fast"`이고 `roles.get("fast", {}).get("model")`이 비어 있지 않으면 `("fast", roles["fast"])`를 반환한다.
   - 그 외에는 `("main", main_role)`을 반환한다. (실제 사용된 슬롯 이름 `"main"` 또는 `"fast"`를 함께 반환해 `live`와 `spent.by_role`에 정확히 기록한다.)
2. 절대 금지 규칙 — 프로바이더 간 `effort` 혼용 금지:
   - `asked()`에서 1차 턴이 `slot="main"`이고 `:repair` 턴이 `slot="fast"`로 전환될 때, `:repair` 턴의 `effort`는 반드시 **`repair_role` 자체에 대해** `ui_sessions.refine_effort(repair_role)`를 계산한다.
   - 호출자가 명시적 `effort`를 넘기지 않았을 때는 `effective_role["effort"]`를 그대로 쓰며, `agy:` 모델의 `effort`는 언제나 `""`이다.
   - `isolated` 역시 `ui_sessions.isolated_for(effective_role)`로 계산한다.
   - `ui_mockups.generated()`와 `ui_variants.mockup_variants()`에서 `refine_effort(...)`를 호출할 때도 반드시 `run["role"]`이 아니라 `effective_role`을 넘긴다.
   - 단, `fast` 슬롯에 별도 보조 모델이 지정되어 실행될 때 사용자가 그 보조 모델에 명시적 `effort`를 골랐다면 `refine_effort(effective_role, ...)` 규칙이 허용된 effort 범위 안에서 안전하게 동작해야 한다(특히 보조 모델이 `agy:`면 `""`, Codex/Claude/DeepSeek이면 `channels.efforts_of(model)` 범위 내 유효값 보장).
3. `refactor.turn()` / `_turn()` / `ui_sessions`:
   - `refactor.turn(..., role: dict | None = None, role_slot: str = "")` 선택 인자를 추가한다.
   - `role`이 `None`이면 기존과 동일하게 `run["role"]`을 사용한다(리팩터링 서베이 및 기존 호출처 100% 호환).
   - `session_key`가 있을 때 풀 키는 `(*session_key, active_role["model"], resolved_effort, system_hash)`로 구성한다. 따라서 `revise(deep=False)`(`fast`)와 `revise(deep=True)`(`main`)는 서로 다른 워밍 세션 슬롯을 쓰며, HTML 생략 치환이 절대 꼬이지 않는다.
   - `Worker`에 `self.active_role: dict | None = None`을 기록하고, `Worker.live()`가 `{"phase": ..., "since": ..., "tools": ..., "last": ..., "slot": ..., "model": ..., "effort": ...}`를 반환하게 한다(`ui_worker.Worker.live()`에서 자식 병렬 워커의 `live()`도 그대로 위임).

### 5.2 사전 검증과 에러 처리 (Fail-Fast)

1. `ui_roles.validate_roles(main: Role, fast: Role | None, *, check_login: bool = True) -> dict`:
   - `main`은 필수이며 `channels.runnable("메인", main)` 통과해야 한다.
   - `fast`가 주어지고 `fast.model.strip()`이 비어 있지 않으면 `channels.runnable("보조", fast)` 통과해야 한다. (`fast.model`이 비어 있고 `fast.effort`만 있으면 400 거부 또는 무시 대신 명확히 400 `"보조 모델을 고르지 않고 추론 강도만 지정할 수 없다"`).
   - `check_login=True`일 때 `main`과(지정 시) `fast` 각각의 프로바이더 로그인 상태를 `oneshot_switch.provider_ready(model)`로 점검해, 미로그인 프로바이더를 넣은 채 10분 뒤 3단계에서 멈추는 사고를 시작 시점에 409로 차단한다.
   - 단위 테스트에서 기존 `test_ui_improve.py` 등 `POST /api/ui/runs`가 실제 CLI 로그인 없이 mock으로 도는 경우를 깨뜨리지 않도록 주의: `provider_ready` 점검은 테스트가 쉽게 제어할 수 있는 단일 함수(`ui_roles.check_provider_ready`)로 두고, 기존 `channels.runnable` + `efforts_of` 검증이 깨지지 않게 설계한다. (특히 기존 테스트는 `{"model": "opus", "effort": "high"}` 같은 역할로 `POST /api/ui/runs`를 호출하므로, `check_provider_ready`가 오프라인/미로그인 테스트 환경에서 기존 테스트들을 대량 실패시키지 않도록 실제 로그인 확인 정책을 점검한다: `POST /api/ui/runs`는 `channels.runnable` + `efforts_of` 정합 검증을 강제하고, `oneshot_switch.provider_ready`는 명시적 모델 교체 `POST /api/ui/runs/{rid}/models`와 실제 선택 가능한 프로바이더 경고/검증에 일관되게 연결하거나 테스트 픽스처 호환성을 확인한다.)
   - 비전 지원 검증: 모델 이름 하드코딩 금지. 현재 앱이 지원하는 `claude`, `codex`, `agy`, `deepseek` 프로바이더 중 명시적으로 이미지 첨부를 거부하는 조건(예: 카탈로그 메타에 `supports_images: False`가 있거나 향후 비전 미지원 플래그)이 있으면 `fast` 슬롯 선택 시 거부한다.

### 5.3 API 계약

#### A. `POST /api/ui/runs` (하위 호환 확장)

```json
{
  "request_id": "<uuid>",
  "rediscover": false,
  "role": { "model": "...", "effort": "..." },
  "roles": {
    "main": { "model": "...", "effort": "..." },
    "fast": { "model": "...", "effort": "..." }
  }
}
```

- `roles`가 주어지면 `roles.main`을 메인 모델로, `roles.fast`(비어 있으면 미지정)를 보조 모델로 사용한다.
- `roles`가 없고 `role`만 주어지면(구 클라이언트·기존 테스트) `main = role`, `fast = None`으로 정규화한다.
- 둘 다 없으면 400(`"진단 모델을 먼저 선택하세요"`).
- `run["role"] = roles["main"]`, `run["roles"] = roles` 둘 다 저장한다.

#### B. `POST /api/ui/runs/{rid}/models` (신규 — 멈춤·대기 상태 역할별 모델 변경)

```json
{
  "main": { "model": "...", "effort": "..." },
  "fast": { "model": "...", "effort": "..." }
}
```

- 허용 상태:
  - `run.get("oneshot")`이 참이면 409(`"원샷 화면 설계의 모델은 원샷 화면에서 바꾸세요"`).
  - 활성 워커(`(repo.name, rid) in ui_improve._workers`)가 있거나 `run["state"] == "running"`이면 409(`"실행 중인 진단의 모델은 바꿀 수 없다 — 먼저 멈춘 뒤 바꿔라"`).
  - `run["state"] in ("stopped", "waiting", "done")`이고 활성 워커가 없을 때 허용(단, 이미 `candidates.adopted`가 있으면 409).
- 동작:
  - `_files` 락 아래에서 `ui_roles.validate_roles`로 검증.
  - 실제 변경이 없으면 400(`"바뀐 모델이 없다"`).
  - `ui_sessions.invalidate(repo.name, rid)` 호출해 구 모델의 워밍 세션 즉시 종료.
  - `run["role"] = roles["main"]`, `run["roles"] = roles` 갱신 및 `run["role_changes"]`에 `{"ts", "from", "to"}` 감사 이력 추가.
  - 실행을 자동 재개하지 않는다(상태 유지).

#### C. 비용·호출 집계 (`spent.by_role`)

- 기존 `spent = {"seconds", "calls", "tokens", "unknown"}` 필드는 그대로 유지한다.
- 선택적 `spent["by_role"] = {"main": {"calls": int, "tokens": int}, "fast": {"calls": int, "tokens": int}}`를 병행 기록한다.
- `ui_worker.Worker.absorb(child)`가 자식 병렬 워커(예: `studio:fanout` 3병렬)의 `by_role` 증분도 중복 없이 정확히 부모에 합산한다.

### 5.4 프론트엔드 명세 (`web/src/components/UiRoles.tsx`, `UiImprove.tsx`)

1. 시작 카드(`UiImprove.tsx`):
   - 기존 단일 `진단 모델` 블록을 2슬롯 구성으로 교체한다:
     - `메인 모델` — 설명: `화면 목록 발굴 · 비평 · 컨셉 · 대표 화면 설계` (필수, `Toolbar` 재사용). 초기값: 직전 런의 `roles?.main ?? role ?? EMPTY`.
     - `보조 모델` — 설명: `나머지 화면 전개 · 자동 보정 · 빠른 수정` (선택, 첫 항목에 `{ id: '', label: '메인 모델 사용', note: '메인 모델과 같은 모델로 실행' }`을 둔 `Toolbar` 재사용). 초기값: 직전 런의 `roles?.fast ?? EMPTY`.
   - `화면 진단 시작` 클릭 시 `{ request_id, role: main, roles: { main, ...(fast.model ? { fast } : {}) }, rediscover }` 전송.
   - 보조 모델이 비어 있으면 메인 모델만으로 즉시 시작 가능하다(강제 선택 부담 없음).
   - 기존 테스트(`web/tests/ui_repair_browser.py`, `web/tests/workspace_browser.py`)의 버튼 라벨(`화면 진단 시작`)과 접근성 구조가 깨지지 않도록 유지한다.
2. `RunBar` 실시간 가시성(`UiImprove.tsx`):
   - 실행 중(`run.state === 'running'`): `run.live?.model`이 있으면 현재 실제 실행 중인 슬롯과 모델(`메인 · <model>` 또는 `보조 · <model>`)을 표시한다.
   - 비실행 상태: `메인 <main.model>` (+ 보조 모델이 다를 때 ` · 보조 <fast.model>`)을 표시한다.
   - `AstraGuard` 폴백(PR #653)과의 혼동 방지: `live` 메타는 요청된 슬롯/모델을 보여주고, 실제 설정된 `roles`를 덮어쓰지 않는다.
3. 멈춤·대기 상태 `[모델 바꾸기]` (`UiRoles.tsx`):
   - `oneshot` 런이 아니고, `!adopted`이며, `run.state === 'stopped'` 또는 `run.state === 'waiting'`(실행 중이 아닐 때) `RunBar`에 `[모델 바꾸기]` 버튼을 제공한다.
   - 클릭 시 인라인 카드가 열려 `메인 모델` / `보조 모델`을 편집하고 `[바꾸기]` → `POST /api/ui/runs/{rid}/models` 호출, 완료 시 닫힌다(자동 재개 없음).

---

## 6. 일괄 구현 시 반드시 막아야 할 함정 체크리스트

워커는 구현 전과 구현 직후 아래 10개 항목을 모두 직접 검증한다.

1. Windows `os.readlink()`의 `\\?\` 접두사를 처리하지 않아 내부 pnpm Junction이 외부 링크로 오판되는 실수.
2. `shutil.copytree(..., symlinks=True)`를 그대로 써서 Junction 타깃이 원본 체크아웃 절대경로를 가리키게 두어 원본 `node_modules`를 오염시키는 실수.
3. `node_modules/.bin/*.cmd` / `*.ps1`의 `NODE_PATH`에 원본 체크아웃 절대경로가 그대로 남는 실수.
4. `refactor._remnants()`에서 최상위 `path/node_modules` 자체가 외부 링크인 경우까지 허용해 `test_checkout_and_teardown_do_not_follow_links` 보안 테스트를 깨뜨리는 실수.
5. `oneshot_look.served()`에서 자식 프로세스가 쓰는 중인 `TemporaryFile`에 `seek(0)`을 호출해 자식 로그 오프셋을 덮어쓰는 실수.
6. `ui_steps._preview()`의 서킷브레이커가 `previews["fault"]` 대신 화면 2건만 `failed`로 남겨 `_preview_failure()` 진전 비교를 망가뜨리거나, 1개 화면만 깨진 부분 성공 런을 오탐 중단하는 실수.
7. `ui_improve.asked()`의 `:repair` 턴이 `fast` 슬롯으로 전환되면서도 `refine_effort(run["role"])`를 써서 `agy:` 보조 모델에 `"low"`를 넘겨 크래시하는 실수.
8. `ui_mockups.generated()` / `ui_variants.mockup_variants()` / `refactor.turn()` 중 한 곳이라도 `run["role"]`을 그대로 남겨 역할 분리나 워밍 세션 키가 어긋나는 실수.
9. `oneshot_ui.py`가 만든 런이나 과거 `roles` 없는 레거시 런 JSON을 읽을 때 `KeyError`가 나는 실수.
10. `ui_improve.py` 줄 수나 함수 복잡도, 순환 의존성, 지연 import를 늘려 `python tool/debt.py check` 래칫에 걸리는 실수.

---

## 7. 검증 및 수용 기준

### 신규 및 보강 테스트

1. `tool/test_ui_deps.py` (신규):
   - Windows Junction(또는 POSIX symlink)을 포함한 pnpm 형태 `node_modules/.pnpm` 트리 복제 시, 대상 링크가 모두 목적지 워크트리 내부(`dst/node_modules/.pnpm/...`)를 가리키며 원본 `.vite` 오염이 없고 `.bin/*.cmd`의 `NODE_PATH`가 `dst`로 치환됨을 검증.
   - 실제 `ui_improve.installed()` → `ui_improve.dropped()` 왕복 시 pnpm 내부 Junction이 있어도 Cargo `target/`이 회수되고 워크트리가 완전히 삭제됨을 검증.
   - `path/node_modules` 자체가 외부를 가리키는 Junction/symlink이거나 `node_modules` 안에 외부를 가리키는 링크가 섞여 있을 때 `_remnants()`가 `False`를 반환하고 외부 타깃 파일이 절대 삭제되지 않음을 검증.
2. `tool/test_ui_profile.py` / `tool/test_ui_preview.py` 보강:
   - `profile_shape()`가 `node ../../other-repo/node_modules/vite/bin/vite.js ...` 같은 워크트리 탈출 `command`는 거부하고, `Set-Location frontend; node ../shared/tool.js` 같은 워크트리 내부 상대경로는 허용함을 검증.
   - `PROFILE_PROMPT`에 통합 런처(`0.0.0.0` 포함) 우선 및 워크트리 외부 참조 금지 계약이 포함됨을 검증.
   - 실제 로컬 HTTP 서버(또는 테스트 하네스)에서 `/assets/app.js`가 HTTP 500을 반환하고 본문이 비어 있는 5개 화면을 돌릴 때: (a) 15초 타임아웃을 다 기다리지 않고 조기 실패하고, (b) 2개 화면에서 서킷브레이커가 발동해 나머지 3개 화면을 헛돌지 않으며, (c) `previews["fault"]`에 `kind="bundle"`과 마스킹된 서버 stderr가 들어가 `preview:repair`로 전달되고, (d) 1개 화면만 실패하고 다른 화면은 성공하는 경우 서킷브레이커가 발동하지 않음을 검증.
3. `tool/test_ui_roles.py` (신규):
   - 모든 단계(`profile`, `critique`, `identity`, `identity:review`, `identity:verify`, `studio:keystone`, `studio:polish`, `studio:fanout`, `studio:gate-repair`, `compose`, `sync_system`, `revise` 단화면/deep/take/다화면, `variants`, `preview:repair` 앱실패/화면실패/에스컬레이션, `asked():repair`)의 슬롯 매핑 검증.
   - `main = codex:...(high)` + `fast = agy:...("")` 조합에서 `asked():repair`, `revise`, `variants`, `fanout` 모두 `agy:`에 `effort=""`가 전달되고 세션 키가 분리됨을 검증.
   - 레거시 런(`roles` 없음)과 `oneshot_ui.py` 런의 무손실 폴백 검증.
   - `POST /api/ui/runs`의 구 `role`·신 `roles` 입력 검증, `POST /api/ui/runs/{rid}/models`의 상태별 허용/거부(실행 중 409, 원샷 409, 무변경 400, 성공 시 세션 무효화 및 `role_changes` 기록) 검증.
   - `Worker.live()`의 `slot`/`model` 노출과 `spent.by_role` 부모·자식 병렬 합산 검증.
4. `web/tests/ui_repair_browser.py` 보강:
   - 시작 카드에서 메인 모델만 지정(보조 비움) 및 메인+보조 동시 지정 후 `POST /api/ui/runs` 페이로드 검증.
   - 멈춤 상태에서 `[모델 바꾸기]`로 보조 모델 변경 후 `POST /api/ui/runs/{rid}/models` 반영 및 `RunBar` 표시 검증.

### 저장소 전체 검증 게이트

구현 완료 후 아래 명령을 모두 실행해 통과 결과를 근거로 보고한다:

```powershell
python -m ruff check tool
python tool/debt.py check
python tool/lint.py --check
python -m pytest tool/test_ui_deps.py tool/test_ui_roles.py tool/test_ui_profile.py tool/test_ui_preview.py tool/test_ui_improve.py tool/test_ui_candidates.py tool/test_ui_mockup_studio.py tool/test_ui_refine_speed.py tool/test_ui_refine.py tool/test_ui_variants.py tool/test_ui_compose.py tool/test_ui_adopt.py tool/test_ui_scan.py tool/test_oneshot_ui_reuse.py tool/test_oneshot_look.py tool/test_refactor_worktree.py -n auto
npm --prefix web run lint
npm --prefix web run build
python web/tests/ui_repair_browser.py
```
