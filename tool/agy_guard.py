"""The mandatory native guard returns a denial even when its policy is unreadable."""

import json
import os
import sys


def main() -> None:
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1:] == ["--reads"]:
        from agent import antigravity
        antigravity.serve_reads(os.environ, sys.stdin, sys.stdout)
        return
    result = {"decision": "deny", "reason": "Antigravity 필수 세션 정책을 확인하지 못했다"}
    try:
        if os.environ.get("WIKI_AGENT_MANAGED") != "1":
            result = {"decision": "allow"}
        else:
            from agent import antigravity
            event = json.load(sys.stdin)
            result = antigravity.decision(event, antigravity.loaded(os.environ))
            from pathlib import Path
            audit = Path(os.environ[antigravity.POLICY]).with_name("decisions.jsonl")
            with audit.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"tool": (event.get("toolCall") or {}).get("name"),
                                         "decision": result["decision"]}) + "\n")
    except Exception:
        result = {"decision": "deny", "reason": "Antigravity 필수 세션 정책을 확인하지 못했다"}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
