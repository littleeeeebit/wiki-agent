"""Materialize installed Python distributions for the isolated coding toolchain, without running package code."""

import importlib.metadata as metadata
from pathlib import Path
import re
import shutil
import tomllib


def requested(tree, command):
    specs = []
    for file in tree.glob("*requirements*.txt"):
        specs.extend(file.read_text(encoding="utf-8-sig", errors="replace").splitlines())
    project = tree / "pyproject.toml"
    if project.is_file():
        try:
            config = tomllib.loads(project.read_text(encoding="utf-8-sig"))
        except (ValueError, UnicodeError):
            config = {}
        declared = config.get("project")
        declared = declared if isinstance(declared, dict) else {}
        groups = [declared.get("dependencies")]
        for table in (declared.get("optional-dependencies"), config.get("dependency-groups")):
            if isinstance(table, dict):
                groups.extend(table.values())
        for group in groups:
            if isinstance(group, list):
                specs.extend(group)
    specs.extend(re.findall(r"(?:^|[;&|]\s*|\s-m\s+|\bfrom\s+|\bimport\s+)([A-Za-z][\w-]*)", command))
    names = set()
    for spec in specs:
        if isinstance(spec, str) and (name := re.match(r"\s*([A-Za-z0-9][\w.-]*)", spec)):
            names.add(name[1].lower().replace("_", "-"))
    return names


def installed(source, names):
    site = source / "Lib/site-packages"
    found = {}
    pending = list(names)
    while pending:
        name = pending.pop()
        if name in found:
            continue
        dist = next(iter(metadata.Distribution.discover(name=name, path=[str(site)])), None)
        found[name] = dist
        for req in dist.requires or [] if dist else []:
            dependency, _, marker = req.partition(";")
            if not re.search(r"\bextra\b", marker) and (m := re.match(r"[\w.-]+", dependency.strip())):
                pending.append(m[0].lower().replace("_", "-"))
    return [dist for dist in found.values() if dist]


def copy(source, runtime, distributions):
    source = source.resolve()
    for dist in distributions:
        for entry in dist.files or ():
            file = Path(dist.locate_file(entry)).resolve()
            if not file.is_relative_to(source) or file.suffix == ".pyc" or not file.is_file():
                continue
            rel = file.relative_to(source)
            if not (rel.is_relative_to("Lib/site-packages") or rel.is_relative_to("Scripts")):
                continue
            dest = runtime / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, dest)
