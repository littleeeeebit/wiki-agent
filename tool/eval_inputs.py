"""Restore the inventory from local Git objects without contacting a remote."""

import argparse
import hashlib
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
REF = "refs/tags/eval-inputs-model-overlay-opt-01-v1"
GROUPS = {"installer": {"installer"}, "runtime": {"installer", "shadow"}}


def local_git(root, *args, data=None):
    # Older Git versions can try a promisor fetch even for a read-only object lookup.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0")
    return subprocess.run(["git", *args], cwd=root, input=data, capture_output=True, env=env,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=90, check=True).stdout


def inventory(root):
    with (root / "tool/eval-inputs.toml").open("rb") as stream:
        spec = tomllib.load(stream)
    commit, entries = spec["snapshot"], spec["inputs"]
    if spec["ref"] != REF or not re.fullmatch("[a-f0-9]{40}", commit) or not entries:
        raise ValueError("Invalid evaluation snapshot")
    for name, entry in entries.items():
        group = {"policy.json": "installer", "relation-policy.json": "installer",
                 "subagent-policy.json": "shadow"}.get(Path(name).name)
        if (not re.fullmatch(r"eval/(?:\w[\w.-]*/)+\w[\w.-]*\.json", name)
                or entry["source"] != commit or not re.fullmatch("[a-f0-9]{40}", entry["blob"])
                or not re.fullmatch("[a-f0-9]{64}", entry["sha256"]) or type(entry["bytes"]) is not int
                or entry["bytes"] < 0 or entry["group"] != (group or name.split("/")[1])):
            raise ValueError(f"Invalid inventory entry for {name}")
    return commit, entries


def blobs(root, group):
    commit, entries = inventory(root)
    selected = {p: e for p, e in entries.items() if group == "all" or e["group"] in GROUPS[group]}
    required = f"{REF} at {commit}"
    try:
        tree = local_git(root, "ls-tree", "-r", commit, "--", "eval").decode("utf-8")
        paths = {path: oid for _, kind, oid, path in (line.split(maxsplit=3) for line in tree.splitlines())
                 if kind == "blob" and path.endswith(".json") and not path.startswith("eval/model-overlays/")}
        if paths.keys() != entries.keys():
            raise ValueError(f"Inventory differs from {required} for {sorted(paths.keys() ^ entries.keys())}")
        request = "".join(f"{e['blob']}\n" for e in selected.values()).encode()
        batch = io.BytesIO(local_git(root, "cat-file", "--batch", data=request))
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"Need local snapshot {required} for {', '.join(selected)}") from exc
    result = {}
    for name, entry in selected.items():
        header = f"{entry['blob']} blob {entry['bytes']}\n".encode()
        if paths[name] != entry["blob"] or batch.readline() != header:
            raise ValueError(f"Need {required} for {name} (blob {entry['blob']})")
        content = batch.read(entry["bytes"])
        if batch.read(1) != b"\n" or hashlib.sha256(content).hexdigest() != entry["sha256"]:
            raise ValueError(f"Input mismatch for {name} in {required}")
        result[name] = content
    return result


def publish(root, files):
    """Preflight every destination, then atomically create only missing files."""
    root = root.resolve()
    pending = {}
    for name, data in files.items():
        path = root / name
        if not path.is_relative_to(root / "eval") or path.resolve() != path or path.is_symlink():
            raise ValueError(f"Unsafe input path {name}")
        if not path.exists():
            pending[path] = data
        elif not path.is_file() or path.read_bytes() != data:
            raise ValueError(f"Refusing to overwrite divergent input {name}")
    for path, data in pending.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = tempfile.NamedTemporaryFile(dir=path.parent, suffix=".json", delete=False)
        temporary = Path(stream.name)
        try:
            with stream:
                stream.write(data)
            # Publish without clobbering another worker's concurrent restoration.
            os.link(temporary, path)
        except FileExistsError:
            if path.is_symlink() or path.read_bytes() != data:
                raise ValueError(f"Concurrent change to {path}") from None
        finally:
            temporary.unlink(missing_ok=True)


def restore(root=ROOT, group="all"):
    files = blobs(root, group)
    publish(root, files)
    return len(files)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--group", choices=("all", *GROUPS), default="all")
    try:
        print(f"{restore(group=parser.parse_args().group)} evaluation inputs verified")
    except (ValueError, OSError, KeyError) as error:
        parser.error(str(error))
