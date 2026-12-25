"""DeepSeek Harness (DSH) ACP lifecycle and turn streaming for ChatSession."""

from __future__ import annotations

import os
from pathlib import Path
import queue
import sys
import tempfile
import threading
import time
import uuid

from common.process import SUSPENDED, contained, resumed
from . import chat_busy, deepseek, deepseek_dsh, deepseek_relay
from .chat_events import Event
from .session_names import JOB_PREFIX
from .turn_activity import JobActivityMonitor, PromptTimeout


def _extract_tool_text(items: list) -> str:
    parts: list[str] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        inner = entry.get("content") if entry.get("type") == "content" else entry
        if isinstance(inner, dict) and inner.get("type") == "text" and inner.get("text"):
            parts.append(str(inner["text"]))
    return "\n".join(parts)


def _dsh_update_events(
    update: dict,
    current: str,
    results: list[str] | None,
) -> tuple[str, list[Event]]:
    kind = update.get("sessionUpdate")
    out: list[Event] = []
    if kind == "agent_message_chunk":
        content = update.get("content") or {}
        if content.get("type") == "text" and content.get("text"):
            chunk = str(content["text"])
            current += chunk
            out.append(Event("delta", chunk))
    elif kind == "tool_call":
        if current.strip():
            out.append(Event("progress", current))
            current = ""
        title = str(update.get("title") or update.get("kind") or "tool")
        meta = {"tool": title, **({"id": str(update["toolCallId"])} if update.get("toolCallId") else {})}
        out.append(Event("tool", title[:120], meta))
    elif kind == "tool_call_update":
        if results is not None and isinstance(update.get("content"), list):
            if text := _extract_tool_text(update["content"]):
                results.append(text)
        if web := update.get("web_tool"):
            ok = update["status"] == "completed"
            out.append(Event("tool", web, {"tool": web, "web_success": ok, "error": not ok}))
        elif update.get("status") == "failed":
            detail = str(update.get("title") or "도구 실행 실패")
            out.append(Event("tool", detail[:200], {"tool": str(update.get("kind") or "tool"), "error": True}))
    # ACP usage_update measures whole-session occupancy, not billable turn usage.
    return current, out


def _track_call(calls: dict, update: dict) -> dict:
    key = update.get("toolCallId")
    kind = update.get("sessionUpdate")
    if not isinstance(key, str) or not key:
        return update
    if kind == "tool_call":
        calls[key] = update if key not in calls else {}
    elif kind == "tool_call_update" and update.get("status") in ("completed", "failed"):
        call = calls.pop(key, {})
        if call.get("title") in ("web_search", "web_fetch"):
            return {**update, "web_tool": call["title"]}
    return update


class DshFollowups:
    """One logical turn, shared by all capacity retries."""

    def __init__(self):
        self.queued = []
        self.active = []

    def __bool__(self):
        return bool(self.queued or self.active)

    def enqueue(self, text):
        if text in self.active or text in self.queued:
            return False
        self.queued.append(text)
        return True

    def advance(self):
        # DSH persists prompts before the first ACP update. Only CONTINUE may resume an active batch.
        self.active, self.queued = self.queued, []
        return "\n\n".join(self.active)

    def report(self, event):
        event.kind = "error"
        if self.active:
            event.meta["completion_unknown"] = self.active
            event.text += "\n보낸 추가 지시의 완료 여부가 불확실합니다. 작업 결과를 먼저 확인하세요."
            self.active = []
        if self.queued:
            event.meta["undelivered"] = self.queued
            event.text += "\n아직 보내지 못한 추가 지시가 있습니다."
            self.queued = []


class DeepSeekSession:
    """Mixin giving ChatSession a native DSH ACP + dsh-purge-community backend for DeepSeek."""

    def _dsh_permission_mode(self) -> str:
        if self.bypass:
            return "danger-full-access"
        if self.verification is not None:
            return "workspace-write"
        return "read-only"

    def _spawn_dsh(self, timeout: float) -> None:
        held = deepseek.relay()
        mod = sys.modules.get("agent.chat_session")
        cli_cmd = mod.cli_command if mod is not None else __import__("agent.chat_local", fromlist=["cli_command"]).cli_command
        popen = mod.subprocess.Popen if mod is not None else __import__("subprocess").Popen

        dsh_cmd = cli_cmd("dsh")
        self.job_uuid = uuid.uuid4().hex
        named = {**self._env, "WIKI_AGENT_JOB": JOB_PREFIX + self.job_uuid}
        self._dsh_token = uuid.uuid4().hex
        run_env = deepseek_dsh.dsh_environment(named, held.url, self._dsh_token, self._dsh_permission_mode())
        deepseek_dsh.ensure_purge_profile(dsh_cmd, run_env)
        run_env["WIKI_DSH_IDLE_MS"] = str(timeout * 1000)
        run_env["WIKI_DSH_PYTHON"] = sys.executable
        run_env["WIKI_DSH_GPU_JOB"] = str(Path(__file__).resolve().parents[1] / "gpu_job.py")

        private = tempfile.TemporaryDirectory(prefix="wiki-dsh-")
        self._dsh_private = private
        # Windows ACL confinement only grants the workspace, and requires temp outside it.
        workspace = self.verification or self.repo
        system = self.system + self.asking
        if self.verification:
            system += f"\nReview source at {self.repo.resolve()}. Write verification artifacts under {workspace}."
            for name in ("TEMP", "TMP", "TMPDIR"):
                run_env[name] = private.name
        patch_path = deepseek_dsh.write_overlay(
            Path(private.name), run_env, workspace,
            self.model,
            system,
            tools=self.tools,
            write=self.write,
            isolated=self.isolated,
            verification=self.verification,
        )
        cmd = [*dsh_cmd, "--profile", deepseek_dsh.DSH_PROFILE, "--patch", patch_path]
        proc = None
        job = None
        try:
            proc = popen(
                cmd,
                cwd=str(workspace),
                env=run_env,
                stdin=-1,
                stdout=-1,
                stderr=-1,
                bufsize=0,
                creationflags=SUSPENDED,
                start_new_session=os.name != "nt",
            )
            job = contained(proc, JOB_PREFIX + self.job_uuid)
            with self._halting:
                self._proc, self._job = proc, job
                self._dsh_stop = threading.Event()
            if not self._register_live():
                self.close()
                raise OSError("서버가 꺼지는 중이라 새 세션을 시작하지 않는다")
            resumed(proc)
            if self._turn_stopped(self._halt):
                self._kill()
                return
            client = deepseek_dsh.DshAcpClient(proc.stdin, proc.stdout, proc.stderr)
            with self._halting:
                self._dsh_client = client
            want_effort = deepseek.effort(self.model, self.effort)
            resume_id = self._resume
            try:
                client.open(workspace, self.model, want_effort, resume=resume_id)
            except (deepseek_dsh.PreviousSessionUnavailable, RuntimeError, TimeoutError) as exc:
                if not resume_id or (not isinstance(exc, deepseek_dsh.PreviousSessionUnavailable)
                                     and not getattr(self, "_recovering_stall", False)):
                    raise
                self._lost = resume_id
                self._resume = None
                client.open(workspace, self.model, want_effort, resume=None)
            marker = Path(private.name) / "ready"
            if not marker.is_file() or marker.read_text(encoding="utf-8") != client.id:
                raise RuntimeError(f"DSH 가드 세션 확인 실패 ({client.id}): {client._stderr_tail()}")
            self._dsh_monitor = JobActivityMonitor(job)
            self.session_id = client.id
            self.model_name = client.model or self.model
            self.connection_ms = round((time.monotonic() - self._boot_at) * 1000)
            if self._turn_stopped(self._halt):
                self._kill()
        except BaseException:
            self.close()
            raise

    def _dsh_answer(self, approval_id: str, allow: bool) -> bool:
        with self._halting:
            entry = self._dsh_approvals.pop(approval_id, None)
        if entry is None:
            return False
        client, rid = entry
        return client.reply_permission(rid, "allow-once" if allow else "reject-once")

    def _dsh_in_scope(self, tool: str, args: dict) -> bool:
        if not self.write or args.get("sandbox_permissions") != "workspace-write":
            return False
        if tool not in deepseek_dsh.allowed_tools(self.tools, True):
            return False
        if tool in ("edit", "write"):
            target = args.get("file_path")
        elif tool in ("bash", "pwsh") and isinstance(args.get("command"), str):
            target = args.get("workdir", ".")
        else:
            return False
        try:
            return isinstance(target, str) and bool(target.strip()) and not self._outside(target)
        except (OSError, ValueError, RuntimeError):
            return False

    def _dsh_permission_event(self, client, rid, params: dict, calls: dict) -> Event:
        request = params.get("toolCall")
        key = request.get("toolCallId") if isinstance(request, dict) else None
        call = calls.get(key, {}) if isinstance(key, str) and params.get("sessionId") == client.id else {}
        tool = str(call.get("title") or "unknown")
        args = call.get("rawInput")
        args = args if isinstance(args, dict) else {}
        title = f"{tool} {args.get('file_path') or args.get('command') or ''}".strip()
        meta = {"id": key, "tool": tool, "input": args}
        if self.bypass or not self._dsh_in_scope(tool, args):
            client.reply_permission(rid, "allow-once" if self.bypass else "reject-once")
            return Event("approval", title, {**meta, "answer": "allow" if self.bypass else "deny", "by": "session"})
        approval = uuid.uuid4().hex
        with self._halting:
            self._dsh_approvals[approval] = (client, rid)
        return Event("approval", title, {**meta, "id": approval, "request": key, "session": False})

    def _dsh_pre_hooks(self, text: str) -> tuple[list[Event], str]:
        if self.isolated or not (self.repo / ".git").exists():
            return [], text
        hook_events: list[Event] = []
        prefixes: list[str] = []
        if not self._dsh_started:
            self._dsh_started = True
            ev, ctx = self._agy_hook("SessionStart", "session_state.py", ["--project", str(self.repo)], timeout=25)
            if ev:
                hook_events.append(ev)
            if ctx.strip():
                prefixes.append(ctx.strip())
        ev, ctx = self._agy_hook("UserPromptSubmit", "inject.py", ["--project", str(self.repo)],
                                 {"prompt": text, "cwd": str(self.repo)}, timeout=15)
        if ev:
            hook_events.append(ev)
        if ctx.strip():
            prefixes.append(ctx.strip())
        _, load_ctx = self._agy_hook("UserPromptSubmit", "gpu_job.py", ["--load-line"], timeout=5)
        if load_ctx.strip():
            prefixes.append(load_ctx.strip())
        return hook_events, "\n\n".join([*prefixes, text]) if prefixes else text

    def _dsh_usage(self, tokens):
        self.usage = {}
        if tokens and type(tokens.get("in")) is int and type(tokens.get("out")) is int:
            self.usage = {field: tokens.get(name) for field, name in deepseek_relay.TOKEN_FIELDS.items()}
            self.usage.update(scope="turn", cost_usd=None)

    def _dsh_finish_events(self, result: dict, current: str, started: float, halt, tokens=None) -> tuple[bool, list[Event]]:
        stop_reason = str(result.get("stopReason") or "end_turn")
        if stop_reason == "cancelled" or (halt is not None and halt.is_set()):
            return False, [Event("error", "멈췄다.")]
        refused = stop_reason == "refusal"
        completed = not refused and bool(current.strip())
        out: list[Event] = []
        if completed and self.write and not self.isolated and (self.repo / ".git").exists():
            ev, _ = self._agy_hook("Stop", "sync.py", ["--project", str(self.repo), "--quiet"], timeout=30)
            if ev:
                out.append(ev)
        out.append(Event("done", current, {
            "ms": round((time.monotonic() - started) * 1000),
            "session_id": self.session_id,
            "model": self.model_name or self.model,
            "cost_usd": None,
            **({"tokens": tokens} if tokens else {}),
            "error": not completed,
            "refused": refused,
            **({"cut": True} if stop_reason == "max_tokens" else {}),
        }))
        return completed, out

    def _dsh_last_activity(self, requests, monitor) -> float:
        rel = getattr(requests, "last_activity", 0.0)
        mon = monitor.poll() if monitor is not None else 0.0
        return rel if rel >= mon else mon

    def _say_dsh(self, text: str, halt: threading.Event | None = None, again: bool = False,
                 images: tuple = (), *, timeout: float, followups=None):
        completed = False
        try:
            if again and self._lost:
                yield Event("context", f"DeepSeek 이어가기 실패 — 새 대화로 시작했다 ({self._lost})")
                self._lost = None
                yield Event("error", "용량 초과로 끊긴 턴의 대화를 이어갈 수 없어 멈췄다 — 이미 한 변경을 확인하고 다시 보내라.")
                return
            client = self._dsh_client
            if client is None or client.failed.is_set() or self._proc is None or self._proc.poll() is not None:
                self.close()
                yield Event("error", "프로세스가 죽었다. 다시 보내면 새로 띄운다.")
                return
            if self._lost:
                yield Event("context", f"DeepSeek 이어가기 실패 — 새 대화로 시작했다 ({self._lost})")
                self._lost = None
                fallback = getattr(self, "_stall_fallback", "")
                if fallback:
                    text = text + "\n\nOriginal request:\n" + fallback
            hook_events, prompt_text = self._dsh_pre_hooks(chat_busy.CONTINUE if again else text)
            yield from hook_events

            started = time.monotonic()
            self.usage = {}
            with self._steering:
                self._dsh_followups = followups if followups is not None else DshFollowups()
                self._open = True
            with deepseek.relay().measure(self._dsh_token) as requests:
                result, current = yield from self._dsh_stream(client, prompt_text, images, halt, timeout, requests)
            tokens = deepseek_relay.turn_tokens(requests)
            self._dsh_usage(tokens)
            if result is not None:
                completed, out = self._dsh_finish_events(result, current, started, halt, tokens)
                yield from out
        finally:
            with self._steering:
                self._open = False
            if not completed or self.isolated:
                self.close()

    def _dsh_stream(self, client, text, images, halt, timeout, requests):
        batches = self._dsh_followups
        while True:
            result, current = yield from self._dsh_prompt(client, text, images, halt, timeout, requests)
            with self._steering:
                if not result or result.get("stopReason") not in ("end_turn", "max_tokens"):
                    self._open = False
                    return result, current
                text = batches.advance()
                if not batches.active:
                    self._open = False
                    return result, current
            images = ()
            if current:
                yield Event("progress", current)

    def _dsh_prompt(self, client, text, images, halt, timeout, requests):
        events = queue.Queue()
        calls = {}
        batches = self._dsh_followups
        monitor = getattr(self, "_dsh_monitor", None)
        if monitor is not None:
            monitor.begin_turn()

        def on_update(update):
            events.put(("update", _track_call(calls, update)))

        def on_permission(rid, params):
            events.put(("permission", self._dsh_permission_event(client, rid, params, calls)))

        def worker():
            try:
                result = client.prompt(
                    text, images, on_update=on_update, on_permission=on_permission,
                    cancel_event=self._dsh_stop,
                    last_activity=lambda: self._dsh_last_activity(requests, monitor),
                    timeout=timeout,
                )
                events.put(("done", result))
            except Exception as exc:
                is_stall = isinstance(exc, PromptTimeout)
                detail = getattr(exc, "detail", "") if is_stall else ""
                if is_stall and not detail and monitor is not None:
                    detail = monitor.diagnose()
                events.put(("error", (str(exc) or type(exc).__name__, is_stall, detail)))

        threading.Thread(target=worker, name="dsh-acp-prompt", daemon=True).start()
        current = ""
        while not self._turn_stopped(halt) and self._dsh_client is client:
            try:
                kind, value = events.get(timeout=0.2)
            except queue.Empty:
                continue
            if kind == "permission":
                yield value
            elif kind == "update":
                current, out = _dsh_update_events(value, current, self.results)
                yield from out
            elif kind == "error":
                with self._steering:
                    self._open = False
                message, is_stall, detail = value
                tokens = deepseek_relay.turn_tokens(requests)
                meta = {"tokens": tokens} if tokens else {"usage_unknown": bool(requests)}
                meta["followup_started"] = bool(batches.active)
                if is_stall:
                    meta["acp_prompt_timeout"] = True
                if detail:
                    meta["stall_detail"] = detail
                yield Event("error", message, meta)
                return None, ""
            else:
                return value, current
        yield Event("error", "멈췄다.")
        return None, ""
