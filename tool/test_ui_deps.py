"""Isolation and teardown with the same directory links pnpm uses."""

import os

import pytest

from main import refactor, ui_deps, ui_improve as ui

if os.name == "nt":
    import _winapi


def directory_link(link, target):
    if os.name == "nt":
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(os.path.relpath(target, link.parent), target_is_directory=True)


def packages(src):
    package = src / ".pnpm/pkg/node_modules/pkg"
    package.mkdir(parents=True)
    (package / "index.js").write_bytes(b"original")
    directory_link(src / "pkg", package)
    (src / ".bin").mkdir()
    for name in ("pkg.cmd", "pkg.ps1", "pkg"):
        (src / ".bin" / name).write_text(f"NODE_PATH={str(src).upper()};{src.as_posix()}/.pnpm", encoding="utf-8")
    (src / ".vite").mkdir()
    return package


def test_copy_maps_links_and_shims_without_sharing_caches(tmp_path):
    src = tmp_path / "repo/node_modules"
    dst = tmp_path / "tree/node_modules"
    dst.parent.mkdir()
    package = packages(src)
    outside = tmp_path / "outside"
    outside.mkdir()
    workspace = src.parent / "workspace"
    workspace.mkdir()
    (workspace / "file").write_bytes(b"inside")
    directory_link(workspace / "external", outside)
    directory_link(src / "local", workspace)
    directory_link(src / "outside", outside)
    ui_deps.copy_node_modules(src, dst)
    assert ui_deps.internal_target(dst / "pkg", dst) == package.relative_to(src)
    assert not (dst / ".vite").exists() and not (dst / "outside").exists()
    assert (dst / "local/file").read_bytes() == b"inside" and not (dst / "local/external").exists()
    (dst / "pkg/index.js").write_bytes(b"changed")
    assert (package / "index.js").read_bytes() == b"original"
    for shim in (dst / ".bin").iterdir():
        assert shim.read_text(encoding="utf-8") == f"NODE_PATH={dst};{dst.as_posix()}/.pnpm"
    ui_deps.remove_tree_safe(dst)
    assert not dst.exists() and package.is_dir()


def test_pnpm_worktree_returns_cargo(tmp_path, monkeypatch):
    repo, tree = tmp_path / "repo", tmp_path / "checkout"
    monkeypatch.setattr(ui, "CARGO", tmp_path / "cargo")
    repo.mkdir()
    refactor.git(repo, "init", "-q")
    (repo / "Cargo.lock").touch()
    (repo / "package.json").write_bytes(b"{}")
    refactor.git(repo, "add", ".")
    refactor.git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    original = packages(repo / "node_modules")
    refactor.git(repo, "worktree", "add", "--detach", str(tree), "HEAD")
    ui.installed(repo, tree)
    assert (tree / "node_modules/pkg").resolve() == tree / original.relative_to(repo)
    target, kept = ui.targets(repo, tree)[0]
    target.mkdir()
    (target / "binary").touch()
    ui.dropped(repo, tree)
    assert (kept / "binary").is_file() and not tree.exists() and original.exists()


@pytest.mark.parametrize("nested", [True, False])
def test_external_links_block_teardown(tmp_path, nested):
    tree, outside = tmp_path / "tree", tmp_path / "other"
    outside.mkdir()
    kept = outside / "keep"
    kept.touch()
    link = tree / "node_modules" / ("bad" if nested else "")
    link.parent.mkdir(parents=True)
    directory_link(link, outside)
    assert not refactor._remnants(tree, files=True)
    ui_deps.remove_tree_safe(tree)
    assert kept.exists()


def test_partial_copy_is_removed(tmp_path, monkeypatch):
    src, dst = tmp_path / "node_modules", tmp_path / "copy"
    packages(src)
    def fail(*args):
        raise PermissionError("locked")
    monkeypatch.setattr(ui_deps, "_relink", fail)
    with pytest.raises(PermissionError):
        ui_deps.copy_node_modules(src, dst)
    assert not dst.exists()
