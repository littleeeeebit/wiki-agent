"""Compact, staleness-aware `.omm/` structural headers for agent entry points.

This module intentionally imports nothing from `tool/main/` so entry points
inside the `tool/main/` cycle can import it without new cycle edges or
deferred imports. `main.architecture.summary_header` delegates here.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Iterable
from pathlib import Path

from common.process import background_options

MAX_HEADER_CHARS = 2000
MAX_PIPELINE_CHARS = 550
_DESC_CAP = 320
_DIAGRAM_CAP = 520
_INDEX_CAP = 380
_STALE_CAP = 260
_SUBTREE_CAP = 460
_EXCERPT_CAP = 130


def _clip(text: str, limit: int) -> str:
    clean = " ".join(text.split())
    if len(clean) <= limit:
        return clean
    if limit <= 1:
        return "…"
    cut = clean[: limit - 1]
    space = cut.rfind(" ")
    if space > limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:-") + "…"


def _clip_lines(text: str, limit: int) -> str:
    stripped = "\n".join(line.rstrip() for line in text.strip().splitlines() if line.strip())
    if len(stripped) <= limit:
        return stripped
    lines, used = [], 0
    for line in stripped.splitlines():
        cost = len(line) + (1 if lines else 0)
        if used + cost > limit - 2:
            if not lines:
                lines.append(_clip(line, limit))
            else:
                lines.append("…")
            break
        lines.append(line)
        used += cost
    return "\n".join(lines)


def _safe_omm_dir(root: Path) -> Path | None:
    """Return `root / '.omm'` only when it is a real local directory (never a symlink)."""
    directory = root / ".omm"
    if directory.is_symlink() or not directory.is_dir():
        return None
    if directory.resolve() != root.resolve() / ".omm":
        return None
    return directory


def _read_safe(root: Path, directory: Path, target: Path) -> str:
    """Read a text file strictly inside `directory` without following symlinks."""
    if not target.is_file():
        return ""
    try:
        resolved_dir = directory.resolve()
        if not target.resolve().is_relative_to(resolved_dir):
            return ""
        for part in (target, *target.parents):
            if part == root:
                break
            if part.is_symlink():
                return ""
        return target.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _read_manifest(root: Path, directory: Path) -> list[str]:
    raw = _read_safe(root, directory, directory / "analysis.json")
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    return sorted(p for p in data if isinstance(p, str) and re.fullmatch(
        r"[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*", p))


def _format_index(nodes: list[str], limit: int = _INDEX_CAP) -> str:
    if not nodes:
        return ""
    if len(nodes) <= 15:
        joined = ", ".join(nodes)
        if len(joined) <= limit - 12:
            return f"Nodes ({len(nodes)}): {joined}"
    groups: dict[str, dict[str, int]] = {}
    for path in nodes:
        parts = path.split("/")
        top = parts[0]
        sub = groups.setdefault(top, {})
        if len(parts) >= 2:
            sub[parts[1]] = sub.get(parts[1], 0) + 1
    entries = []
    for top, children in sorted(groups.items()):
        if len(children) > 2:
            kids = ",".join(f"{name}(+{cnt - 1})" if cnt > 1 else name for name, cnt in sorted(children.items()))
            entries.append(f"{top}/{{{kids}}}")
        elif children:
            total = sum(children.values())
            entries.append(f"{top}(+{total})")
        else:
            entries.append(top)
    return _clip(f"Nodes ({len(nodes)}): {', '.join(entries)}", limit)


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=5, **background_options(),
        )
    except (OSError, subprocess.SubprocessError):
        return None


_HEADER_MARK = re.compile(
    r"(?m)^(?:## \.omm architecture map \(verify against code; open subtree nodes on demand\)"
    r"|\[.omm\] Absent: no \.omm/ directory in this repository\.)"
)


def _resolve_target(root: Path, base: str | None) -> str:
    """Return `base` only when it resolves to a commit in `root`; else `HEAD`."""
    if not base:
        return "HEAD"
    probe = _git(root, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
    return base if probe is not None and probe.returncode == 0 else "HEAD"


def _staleness(root: Path, base: str | None = None, limit: int = _STALE_CAP) -> str:
    target = _resolve_target(root, base)
    last_proc = _git(root, "log", "-1", "--format=%H", target, "--", ".omm")
    if last_proc is None or last_proc.returncode:
        return "Staleness: git history unavailable."
    last = last_proc.stdout.strip()
    if not last:
        return "Staleness: .omm/ is uncommitted; verify directly against code."
    diff_proc = _git(root, "diff", "--no-renames", "--name-only", last, target, "--", ".", ":(exclude).omm")
    if diff_proc is None or diff_proc.returncode:
        return f"Staleness: .omm commit {last[:8]}; diff against {target} unavailable."
    changed = [line.strip() for line in diff_proc.stdout.splitlines() if line.strip()]
    if not changed:
        return f"Staleness: up to date with .omm ({last[:8]})."
    shown, used, prefix = [], 0, f"Staleness: {len(changed)} file(s) changed since .omm ({last[:8]}): "
    for idx, name in enumerate(changed):
        left = len(changed) - idx
        suffix = f", (+{left} more)" if shown else f"(+{left} more)"
        cost = len(name) + (2 if shown else 0)
        if used + cost + len(suffix) + len(prefix) > limit:
            if shown:
                shown.append(f"(+{left} more)")
            else:
                return _clip(prefix + name, limit)
            break
        shown.append(name)
        used += cost
    return prefix + ", ".join(shown)


def has_header(text: str) -> bool:
    """True when `text` already contains a rendered `.omm/` header block."""
    return bool(_HEADER_MARK.search(text))


def _touched_pattern(files: list[str]) -> re.Pattern[str] | None:
    cleaned = [f.replace("\\", "/").lstrip("./") for f in files if f and f.strip()]
    if not cleaned:
        return None
    start = r"(?:(?<![\w/.-])|(?<=\\n)|(?<=(?<![\w/.])\./))"
    end = r"(?![\w/-]|\.[\w-])"
    parts = [f"{start}{re.escape(f)}{end}" for f in cleaned]
    dirs = sorted({f.rsplit("/", 1)[0] for f in cleaned if "/" in f})
    parts.extend(rf"{start}{re.escape(d)}/(?![\w-]|\.[\w-])" for d in dirs)
    return re.compile("|".join(parts))


def _matched_subtrees(root: Path, directory: Path, nodes: list[str], touched: list[str],
                      limit: int = _SUBTREE_CAP) -> list[str]:
    pattern = _touched_pattern(touched)
    if pattern is None:
        return []
    candidates = nodes or sorted(
        p.parent.relative_to(directory).as_posix() for p in directory.rglob("description.md")
    )
    hits: list[tuple[int, str, str, str]] = []
    for node_path in candidates:
        if node_path == "overall-architecture":
            continue
        folder = directory / node_path
        desc = _read_safe(root, directory, folder / "description.md")
        constraint = _read_safe(root, directory, folder / "constraint.md")
        diagram = _read_safe(root, directory, folder / "diagram.mmd")
        if not any(pattern.search(text) for text in (desc, constraint, diagram) if text):
            continue
        hits.append((node_path.count("/"), node_path, desc, constraint))
    # Prefer deeper, more specific nodes; cap at 2.
    hits.sort(key=lambda item: (-item[0], item[1]))
    out, used = [], 0
    for _, node_path, desc, constraint in hits[:2]:
        bits = []
        if desc:
            bits.append(_clip(desc, _EXCERPT_CAP))
        if constraint:
            bits.append("Constraint: " + _clip(constraint, 75))
        if not bits:
            continue
        line = f"- {node_path}: " + " ".join(bits)
        if out and used + len(line) + 1 > limit:
            break
        out.append(_clip(line, limit - used) if used + len(line) > limit else line)
        used += len(out[-1]) + 1
    return out


def _pipeline_section(root: Path, directory: Path, limit: int = MAX_PIPELINE_CHARS) -> str:
    pipe = directory / "pipeline"
    if pipe.is_symlink() or not pipe.is_dir():
        return ""
    desc = _read_safe(root, directory, pipe / "description.md")
    diag = _read_safe(root, directory, pipe / "diagram.mmd")
    lines = ["### .omm/pipeline/"]
    if desc:
        lines.append(_clip(desc, 220))
    if diag:
        lines.append("```mermaid\n" + _clip_lines(diag, max(120, limit - len("\n".join(lines)) - 30)) + "\n```")
    if len(lines) == 1:
        return ""
    return _clip_lines("\n".join(lines), limit)


def _compose(root: Path, base: str | None = None, touched: Iterable[str] | None = None,
             *, include_pipeline: bool = False) -> str:
    root = Path(root)
    directory = _safe_omm_dir(root)
    if directory is None:
        return "[.omm] Absent: no .omm/ directory in this repository. Verify structure directly from code."

    overall = directory / "overall-architecture"
    desc = _read_safe(root, directory, overall / "description.md")
    diagram = _read_safe(root, directory, overall / "diagram.mmd")
    nodes = _read_manifest(root, directory)
    stale = _staleness(root, base=base)
    touched_list = [p for p in (touched or ()) if isinstance(p, str) and p.strip()]
    subtrees = _matched_subtrees(root, directory, nodes, touched_list) if touched_list else []
    pipe = _pipeline_section(root, directory) if include_pipeline else ""

    header = "## .omm architecture map (verify against code; open subtree nodes on demand)"
    diag_budget = _DIAGRAM_CAP - (220 if pipe else 0) - (160 if subtrees else 0)
    sections = [header]
    if desc:
        sections.append(_clip(desc, _DESC_CAP - (80 if pipe else 0)))
    if diagram:
        sections.append("```mermaid\n" + _clip_lines(diagram, max(180, diag_budget)) + "\n```")
    index_line = _format_index(nodes, limit=_INDEX_CAP - (100 if pipe else 0))
    if index_line:
        sections.append(index_line)
    sections.append(stale)
    if subtrees:
        sections.append("Matched subtrees:\n" + "\n".join(subtrees))
    if pipe:
        sections.append(pipe)

    result = "\n".join(sections)
    if len(result) > MAX_HEADER_CHARS:
        result = result[: MAX_HEADER_CHARS - 1].rstrip() + "…"
    return result


def summary_header(root: Path, base: str | None = None, touched: Iterable[str] | None = None) -> str:
    """Return a bounded (~300-500 token), staleness-aware `.omm/` structural header."""
    return _compose(root, base=base, touched=touched, include_pipeline=False)


def pipeline_header(root: Path, base: str | None = None, touched: Iterable[str] | None = None) -> str:
    """Return a bounded header combining `.omm/overall-architecture/` and `.omm/pipeline/`."""
    return _compose(root, base=base, touched=touched, include_pipeline=True)


def mark_due(chat) -> None:
    """Flag a session to emit the `.omm/` header once on its next turn."""
    if chat is not None:
        chat._omm_due = True


def take_due(chat, root: Path, *, base: str | None = None, touched: Iterable[str] | None = None,
             turn_one: bool = False, pipeline: bool = False) -> str:
    """Return the `.omm/` header once when structurally due, then clear the flag."""
    due = turn_one or bool(getattr(chat, "_omm_due", False))
    if not due:
        return ""
    if chat is not None:
        chat._omm_due = False
    return pipeline_header(root, base=base, touched=touched) if pipeline else summary_header(
        root, base=base, touched=touched)


def prepend_due(chat, root: Path, text: str, *, base: str | None = None, touched: Iterable[str] | None = None,
                turn_one: bool = False, pipeline: bool = False) -> str:
    """Prepend the `.omm/` header when structurally due and not already present."""
    if has_header(text):
        if chat is not None:
            chat._omm_due = False
        return text
    header = take_due(chat, root, base=base, touched=touched, turn_one=turn_one, pipeline=pipeline)
    return f"{header}\n\n{text}" if header else text


def steer_due(chat, root: Path, *, base: str | None = None,
              prefix: str = "The context was just compacted.\n\n") -> bool:
    """Steer the `.omm/` header after compaction; keep due if steering is refused."""
    header = take_due(chat, root, base=base)
    if not header:
        return False
    if chat.steer(prefix + header):
        return True
    mark_due(chat)
    return False


def prepend_present(root: Path, text: str, *, base: str | None = None,
                    touched: Iterable[str] | None = None, pipeline: bool = True) -> str:
    """Prepend `.omm/` header only when `root/.omm` exists and `text` lacks one."""
    if not root or _safe_omm_dir(Path(root)) is None or has_header(text):
        return text
    header = pipeline_header(root, base=base, touched=touched) if pipeline else summary_header(
        root, base=base, touched=touched)
    return f"{header}\n\n{text}"


def clear_if_present(chat, *texts: str) -> None:
    """Clear `_omm_due` when an outgoing prompt already carries a rendered `.omm/` header."""
    if chat is not None and any(has_header(t) for t in texts):
        chat._omm_due = False


def append_doc(lines: list[str], spec: dict | None, *, include_omm: bool = True) -> None:
    """Append a `.omm/` header to a handoff document when `spec` has a worktree directory."""
    if include_omm and spec and spec.get("worktree") and Path(spec["worktree"]).is_dir():
        lines.extend(["", pipeline_header(Path(spec["worktree"]))])
