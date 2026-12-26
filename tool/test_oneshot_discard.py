"""Permanent discard removes caches only for the discarded repository."""

from main import oneshot_discard as discard, oneshot_storage


def test_repo_pool_is_retired(tmp_path, monkeypatch):
    monkeypatch.setenv("ONESHOT_RUNTIME_ROOT", str(tmp_path / "shared"))
    monkeypatch.setattr(discard.credential_store, "names", lambda *a, **k: [])
    monkeypatch.setattr(oneshot_storage, "CARGO", tmp_path / "pool")
    monkeypatch.setattr(discard, "clean_stage", lambda key: None)
    seen = []
    monkeypatch.setattr(discard, "remove", seen.append)
    discard.spec_state({"deleting": {"lanes": []}}, "demo", tmp_path)
    assert tmp_path / "shared/demo" in seen and tmp_path / "shared" not in seen
    assert tmp_path / "pool/demo" in seen
    assert tmp_path / "pool" not in seen
