"""The mandatory native guard returns a denial even when its policy is unreadable."""

import json
import os
import sys


def main() -> None:
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    denied = {"decision": "deny", "reason": "Antigravity 관리 세션 정책 검증 실패"}
    result = denied
    try:
        managed = os.environ.get("WIKI_AGENT_MANAGED") == "1"
        if not managed and not any(key in os.environ for key in ("WIKI_AGY_POLICY", "WIKI_AGY_POLICY_SHA256")):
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
