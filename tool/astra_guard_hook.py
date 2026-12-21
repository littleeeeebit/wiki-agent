"""Codex UserPromptSubmit and the standalone recovery watcher."""

import json
import os
from pathlib import Path
import sys
import tomllib
import traceback

BLOCK = {
    "decision": "block",
    "reason": "GPT-6.3 Astra가 현재 5.6 Luna로 우회(또는 검증 실패) 중이어서 쿼터 보호를 위해 전송을 차단했습니다. "
              "3분마다 자동 오디오 재검사 중이며, 정상 복구되면 자동으로 해제됩니다.",
}


def verdict(payload):
    if os.environ.get("WIKI_ASTRA_PROBE") == "1":
        return {}
    from agent import guard
    if not guard.settings()["enabled"]:
        return {}
    # ChatSession checks again after app-server startup and owns waiting or switching.
    managed = os.environ.get("WIKI_AGENT_MODEL", "")
    if os.environ.get("WIKI_AGENT_MANAGED") != "1" or not managed.startswith("codex:"):
        managed = ""
    model = payload.get("model") or managed
    if not model:
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        try:
            model = tomllib.loads((home / "config.toml").read_text(encoding="utf-8")).get("model")
        except (OSError, ValueError):
            return {}
    if model not in ("gpt-6.3-astra", guard.model) or managed == guard.model:
        return {}
    try:
        return {} if guard.ensure_ready()["status"] == "healthy" else BLOCK
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return {"decision": "block", "reason": "GPT-6.3 Astra 보호 검사에 실패해 전송을 차단했습니다."}


if __name__ == "__main__":
    try:
        if "--watch" in sys.argv:
            from agent import guard
            guard.watch()
        else:
            sys.stdin.reconfigure(encoding="utf-8")
            sys.stdout.reconfigure(encoding="utf-8")
            print(json.dumps(verdict(json.load(sys.stdin)), ensure_ascii=False))
    except Exception:
        traceback.print_exc(file=sys.stderr)
        if "--watch" not in sys.argv:
            print("{}")
