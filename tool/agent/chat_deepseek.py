"""DeepSeek Harness (DSH) ACP lifecycle and turn streaming for ChatSession."""

from __future__ import annotations

import os
from pathlib import Path
import queue
import sys
import threading
import time
import uuid

from common.process import SUSPENDED, contained, resumed
from . import chat_busy, deepseek, deepseek_dsh
from .chat_events import Event, merged

JOB_PREFIX = "wiki-agent-dsh-"


def _extract_tool_text(items: list) -> str:
    parts: list[str] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        inner = entry.get("content") if entry.get("type") == "content" else entry
        if isinstance(inner, dict) and inner.get("type") == "text" and inner.get("text"):
            parts.append(str(inner["text"]))
    return "\n".join(parts)


def _dsh_apply_usage(update: dict, used: dict[str, int]) -> bool:
    changed = False
    if type(update.get("used")) is int:
        used["in"] = update["used"]
        changed = True
    nested = update.get("usage")
    if isinstance(nested, dict):
        for dest, src in (("in", "inputTokens"), ("out", "outputTokens"),
                          ("cache_read", "cachedReadTokens"), ("reasoning", "thoughtTokens")):
            if type(nested.get(src)) is int:
                used[dest] = nested[src]
                changed = True
    return changed


def _dsh_update_events(
    update: dict,
    current: str,
    used: dict[str, int],
    has_usage: bool,
    results: list[str] | None,
) -> tuple[str, bool, list[Event]]:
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
        if update.get("status") == "failed":
            detail = str(update.get("title") or "도구 실행 실패")
            out.append(Event("tool", detail[:200], {"tool": str(update.get("kind") or "tool"), "error": True}))
    elif kind == "usage_update":
        has_usage = _dsh_apply_usage(update, used) or has_usage
    return current, has_usage, out


class DeepSeekSession:
    """Mixin giving ChatSession a native DSH ACP + dsh-purge-community backend for DeepSeek."""

    def _dsh_permission_mode(self) -> str:
        if self.bypass:
            return "danger-full-access"
        if self.write or self.verification is not None:
            return "workspace-write"
        return "read-only"

    def _spawn_dsh(self) -> None:
        if not deepseek.settings.entries(deepseek.settings.HUB / ".env").get("DEEPSEEK_API_KEY"):
            raise RuntimeError("DeepSeek 키가 없다: 허브의 .env 에 DEEPSEEK_API_KEY 를 넣어라")
        held = deepseek.relay()
        mod = sys.modules.get("agent.chat_session")
        cli_cmd = mod.cli_command if mod is not None else __import__("agent.chat_local", fromlist=["cli_command"]).cli_command
        popen = mod.subprocess.Popen if mod is not None else __import__("subprocess").Popen

        dsh_cmd = cli_cmd("dsh")
        self.job_uuid = uuid.uuid4().hex
        named = {**self._env, "WIKI_AGENT_JOB": JOB_PREFIX + self.job_uuid}
        run_env = deepseek_dsh.dsh_environment(named, held.url, held.token, self._dsh_permission_mode())
        deepseek_dsh.ensure_purge_profile(dsh_cmd, run_env)

        patch_path = deepseek_dsh.write_overlay(
            self.model,
            self.system + self.asking,
            tools=self.tools,
            write=self.write,
            isolated=self.isolated,
            verification=self.verification is not None,
        )
        cmd = [*dsh_cmd, "--profile", deepseek_dsh.DSH_PROFILE, "--patch", patch_path]
        proc = None
        job = None
        try:
            proc = popen(
                cmd,
                cwd=str(self.repo),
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
                self._proc, self._job, self._dsh_patch = proc, job, patch_path
                self._dsh_stop = threading.Event()
                patch_path = ""
            if not self._register_live():
                self.close()
                raise OSError("서버가 꺼지는 중이라 새 세션을 시작하지 않는다")
            resumed(proc)
            if self._halt is not None and self._halt.is_set():
                self._kill()
                return
            client = deepseek_dsh.DshAcpClient(proc.stdin, proc.stdout, proc.stderr)
            with self._halting:
                self._dsh_client = client
            want_effort = deepseek.effort(self.model, self.effort)
            resume_id = self._resume
            try:
                client.open(self.repo, self.model, want_effort, resume=resume_id)
            except deepseek_dsh.PreviousSessionUnavailable:
                if not resume_id:
                    raise
                self._lost = resume_id
                self._resume = None
                client.open(self.repo, self.model, want_effort, resume=None)
            self.session_id = client.id
            self.model_name = client.model or self.model
            self.connection_ms = round((time.monotonic() - self._boot_at) * 1000)
            if self._halt is not None and self._halt.is_set():
                self._kill()
        except BaseException:
            if patch_path:
                Path(patch_path).unlink(missing_ok=True)
            self.close()
            raise

    def _dsh_answer(self, approval_id: str, allow: bool) -> bool:
        with self._halting:
            entry = self._dsh_approvals.pop(approval_id, None)
        if entry is None:
            return False
        client, rid = entry
        return client.reply_permission(rid, "allow-once" if allow else "reject-once")

    def _dsh_permission_event(self, client: deepseek_dsh.DshAcpClient, rid, params: dict) -> Event:
        tool_call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
        call_id = str(tool_call.get("toolCallId") or rid)
        title = str(tool_call.get("title") or f"DSH 도구 승인 ({call_id})")
        if self.bypass or self.verification is not None:
            client.reply_permission(rid, "allow-once")
            who = "verification" if self.verification is not None else "session"
            return Event("approval", title, {"id": call_id, "tool": "dsh", "input": tool_call,
                                             "answer": "allow", "by": who})
        if not self.write:
            client.reply_permission(rid, "reject-once")
            return Event("approval", title, {"id": call_id, "tool": "dsh", "input": tool_call,
                                             "answer": "deny", "by": "read"})
        key = uuid.uuid4().hex
        with self._halting:
            self._dsh_approvals[key] = (client, rid)
        return Event("approval", title, {"id": key, "request": call_id, "tool": "dsh",
                                         "input": tool_call, "session": False})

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
        return hook_events, "\n\n".join([*prefixes, text]) if prefixes else text

    def _dsh_finish_events(self, result: dict, current: str, used: dict[str, int],
                           has_usage: bool, started: float, halt: threading.Event | None) -> tuple[bool, list[Event]]:
        stop_reason = str(result.get("stopReason") or "end_turn")
        if has_usage:
            self.usage = {"input_tokens": used["in"], "output_tokens": used["out"],
                          "cost_usd": None, "scope": "turn"}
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
            "error": not completed,
            "refused": refused,
            **({"cut": True} if stop_reason == "max_tokens" else {}),
            **({"tokens": used} if has_usage else {}),
        }))
        return completed, out

    def _say_dsh(self, text: str, halt: threading.Event | None = None, again: bool = False,
                 images: tuple = (), *, timeout: float):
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
            hook_events, prompt_text = self._dsh_pre_hooks(chat_busy.CONTINUE if again else text)
            yield from hook_events

            started = time.monotonic()
            turn_cancel = threading.Event()
            events = self._events

            def on_update(update: dict) -> None:
                events.put({"type": "__dsh_update__", "update": update})

            def on_permission(rid, params: dict) -> None:
                events.put({"type": "__dsh_perm__", "event": self._dsh_permission_event(client, rid, params)})

            def worker() -> None:
                try:
                    result = client.prompt(
                        prompt_text, images, on_update=on_update, on_permission=on_permission,
                        cancel_event=turn_cancel, timeout=timeout,
                    )
                    events.put({"type": "__dsh_done__", "result": result})
                except Exception as exc:
                    events.put({"type": "__dsh_error__", "message": str(exc) or type(exc).__name__})

            runner = threading.Thread(target=worker, name="dsh-acp-prompt", daemon=True)
            runner.start()

            def drain_dsh():
                nonlocal completed
                current = ""
                used = {"in": 0, "out": 0, "cache_read": 0, "reasoning": 0}
                has_usage = False
                while True:
                    if self._turn_stopped(halt):
                        turn_cancel.set()
                        client.cancel()
                    try:
                        ev = events.get(timeout=0.25)
                    except queue.Empty:
                        if not runner.is_alive():
                            yield Event("error", "DeepSeek DSH ACP 응답 스레드가 예기치 않게 종료됐다.")
                            return
                        continue
                    kind = ev.get("type")
                    if kind == "__dsh_perm__":
                        yield ev["event"]
                    elif kind == "__dsh_update__":
                        current, has_usage, out = _dsh_update_events(
                            ev.get("update") or {}, current, used, has_usage, self.results,
                        )
                        yield from out
                    elif kind == "__dsh_error__":
                        msg = "멈췄다." if self._turn_stopped(halt) else str(ev.get("message") or "DeepSeek DSH 요청 실패")
                        yield Event("error", msg)
                        return
                    elif kind == "__dsh_done__":
                        completed, out = self._dsh_finish_events(
                            ev.get("result") or {}, current, used, has_usage, started, halt,
                        )
                        yield from out
                        return

            try:
                for event in merged(drain_dsh()):
                    yield event
            finally:
                turn_cancel.set()
                runner.join(timeout=5)
        finally:
            if not completed or self.isolated:
                self.close()
