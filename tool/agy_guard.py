"""The mandatory native guard returns a denial even when its policy is unreadable."""

import json
import os
from pathlib import Path
import subprocess
import sys


def _bypass_verdict(event: dict) -> dict:
    call = event.get("toolCall") if isinstance(event, dict) else None
    if not isinstance(call, dict) or call.get("name") != "run_command":
        return {"decision": "allow"}
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    cmd = args.get("CommandLine")
    if not isinstance(cmd, str) or not cmd.strip():
        return {"decision": "allow"}
    payload = {"tool_name": "PowerShell", "cwd": event.get("cwd") or os.getcwd(), "tool_input": {"command": cmd}}
    script = Path(__file__).with_name("gpu_job.py")
    done = subprocess.run([sys.executable, str(script), "--host", "agy"], input=json.dumps(payload),
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10)
    verdict = json.loads(done.stdout or "{}") if done.returncode == 0 else {}
    out = (verdict or {}).get("hookSpecificOutput") or {}
    if out.get("permissionDecision") == "deny":
        return {"decision": "deny", "reason": out.get("permissionDecisionReason") or "GPU 작업이 차단되었습니다"}
    updated = (out.get("updatedInput") or {}).get("command")
    if isinstance(updated, str) and updated and updated != cmd:
        return {"decision": "allow", "overwrite": {"CommandLine": updated}}
    return {"decision": "allow"}


def main() -> None:
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    denied = {"decision": "deny", "reason": "Antigravity 관리 세션 정책 검증 실패"}
    result = denied
    try:
        managed = os.environ.get("WIKI_AGENT_MANAGED") == "1"
        has_policy = any(key in os.environ for key in ("WIKI_AGY_POLICY", "WIKI_AGY_POLICY_SHA256"))
        if not managed and not has_policy:
            if os.environ.get("WIKI_AGY_BYPASS_GUARD") == "1":
                result = _bypass_verdict(json.load(sys.stdin))
            else:
                result = {"decision": "allow"}
        elif managed:
            from agent import antigravity
            event = json.load(sys.stdin)
            result = antigravity.decision(event, antigravity.loaded(os.environ))
            from pathlib import Path
            audit = Path(os.environ[antigravity.POLICY]).with_name("decisions.jsonl")
            with audit.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"tool": (event.get("toolCall") or {}).get("name"),
                                         "decision": result["decision"]}) + "\n")
    except Exception:
        result = denied
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
