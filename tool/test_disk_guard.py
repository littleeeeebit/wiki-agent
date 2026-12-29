"""Small real files and deterministic counters exercise the disk guard without gigabytes of test writes."""

import asyncio
import json
import os
import socket
import stat
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import disk_guard
import netcap
from common.process import Halt
from main import oneshot_owner_data as watched
from test_main import no_machine_settings  # noqa: F401 -- autouse fixture
from test_oneshot_build import SEND, Turn, built_world, o, spec  # noqa: F401 -- fixture dependencies
from test_oneshot_measure import at_measure, given, KEY  # noqa: F401 -- shared measurement fixture
from test_oneshot_spec import world  # noqa: F401 -- fixture dependency


def watch(root, **kwargs):
    options = dict(disk_usage_fn=lambda _: SimpleNamespace(free=1000), net_bytes_fn=lambda: None,
                   min_free_bytes=20, critical_free_bytes=10, floor_min_drop_bytes=5,
                   large_file_bytes=50, near_copy_min_bytes=100, orphan_tmp_bytes=10)
    return disk_guard.DiskWatch([root], root, **(options | kwargs)).start()


@pytest.mark.parametrize("net,drop,kind", [(0, 150, "amplification"), (150, 150, None), (None, 150, None),
                                         (0, 982, "disk_floor"), (0, 991, "disk_floor"), (0, 2, None)])
def test_poll_subtracts_downloads_and_enforces_headroom(tmp_path, net, drop, kind):
    free, downloaded, trips = [1000], [0 if net is not None else None], []
    guard = disk_guard.DiskWatch([tmp_path], tmp_path, disk_usage_fn=lambda _: SimpleNamespace(free=free[0]),
                                net_bytes_fn=lambda: downloaded[0], min_free_bytes=20, critical_free_bytes=10,
                                floor_min_drop_bytes=5, max_local_amplification_bytes=100,
                                on_trip=lambda *args: trips.append(args)).start()
    try:
        if drop >= 100 and kind != "disk_floor":
            (tmp_path / "local.bin").write_bytes(b"x" * drop)
        downloaded[0], free[0] = net, 1000 - drop
        guard.poll()
        assert (guard.tripped or (None,))[0] == kind
        assert len(trips) == bool(kind)
    finally:
        guard.close()


def test_start_below_floor_requires_a_drop_but_critical_space_does_not(tmp_path):
    free = [19]
    guard = disk_guard.DiskWatch([tmp_path], tmp_path, disk_usage_fn=lambda _: SimpleNamespace(free=free[0]),
                                net_bytes_fn=lambda: None, min_free_bytes=20, critical_free_bytes=10,
                                floor_min_drop_bytes=5).start()
    try:
        guard.poll()
        assert guard.tripped is None
        free[0] = 17
        guard.poll()
        assert guard.tripped is None
        free[0] = 14
        guard.poll()
        assert guard.tripped[0] == "disk_floor"
    finally:
        guard.close()
    free[0] = 9
    with disk_guard.DiskWatch([], tmp_path, disk_usage_fn=lambda _: SimpleNamespace(free=free[0]),
                              net_bytes_fn=lambda: None, critical_free_bytes=10) as critical:
        assert critical.tripped[0] == "disk_floor"


def test_external_drop_ignores_tiny_edits_but_still_catches_64_mib_of_local_growth(tmp_path, monkeypatch):
    mib = 1024**2
    free, trips = [21 * 1024**3], []
    first, second = tmp_path / "first", tmp_path / "second"
    first.write_bytes(b"a" * 80)
    second.write_bytes(b"b" * 50)
    with disk_guard.DiskWatch([tmp_path], tmp_path, disk_usage_fn=lambda _: SimpleNamespace(free=free[0]),
                              net_bytes_fn=lambda: None, on_trip=lambda kind, _: trips.append(kind)) as guard:
        first.write_bytes(b"a" * 187)
        second.write_bytes(b"b" * 133)
        free[0] = 20 * 1024**3 - 10 * mib
        guard.poll()
        assert not trips and not guard.tripped

        # Supply logical sizes for the large writes without allocating tens of MiB.
        sizes = {first: 80 + 40 * mib, second: 50 + 24 * mib - 1}
        scans = []

        def files(roots):
            scans.append(roots)
            return [(p, SimpleNamespace(st_size=n)) for p, n in sizes.items()]

        monkeypatch.setattr(guard, "_watched", files)
        guard.poll()
        assert not scans
        free[0] -= 64 * mib - 1
        guard.poll()
        assert not guard.tripped
        sizes[second] += 1
        free[0] -= 1
        guard.poll()
        assert trips == ["disk_floor"]
        assert guard.tripped[1].index(str(first)) < guard.tripped[1].index(str(second))


def test_floor_counts_only_growth_on_the_affected_volume_and_never_ignores_critical_space(tmp_path):
    tree, cache = tmp_path / "tree", tmp_path / "cache"
    tree.mkdir()
    cache.mkdir()
    (tree / "unchanged").write_bytes(b"a" * 100)
    free = {tree: 1000, cache: 1000}
    with watch(tree, extra_roots=lambda: [cache], drive_key_fn=lambda p: tree if p.is_relative_to(tree) else cache,
               disk_usage_fn=lambda p: SimpleNamespace(free=free[p])) as guard:
        (cache / "other").write_bytes(b"x" * 50)
        free[tree] = 10
        guard.poll()
        assert not guard.tripped
        free[tree] = 9
        guard.poll()
        assert guard.tripped[0] == "disk_floor" and str(cache) not in guard.tripped[1]


def test_partial_space_recovery_does_not_hide_subsequent_local_writes(tmp_path):
    free = [1000]
    file = tmp_path / "local"
    file.write_bytes(b"x")
    with watch(tmp_path, disk_usage_fn=lambda _: SimpleNamespace(free=free[0])) as guard:
        for level in (12, 19):
            free[0] = level
            guard.poll()
            assert not guard.tripped
        file.write_bytes(b"x" * 6)
        free[0] = 14
        guard.poll()
        assert guard.tripped[0] == "disk_floor" and f"{file} (+" in guard.tripped[1] and "(5 bytes)" in guard.tripped[1]


def test_ignoring_an_external_drop_preserves_the_amplification_baseline(tmp_path):
    tree, cache = tmp_path / "tree", tmp_path / "cache"
    tree.mkdir()
    cache.mkdir()
    (tree / "unchanged").touch()
    free = {tree: 1000, cache: 1000}
    with watch(tree, extra_roots=lambda: [cache], drive_key_fn=lambda p: tree if p.is_relative_to(tree) else cache,
               disk_usage_fn=lambda p: SimpleNamespace(free=free[p]), net_bytes_fn=lambda: 0,
               min_free_bytes=950, floor_min_drop_bytes=50, max_local_amplification_bytes=100) as guard:
        free[tree] = 940
        guard.poll()
        assert not guard.tripped
        (cache / "local.bin").write_bytes(b"x" * 100)
        free[cache] = 950
        guard.poll()
        assert guard.tripped[0] == "amplification"


@pytest.mark.parametrize("missing", [False, True])
def test_floor_stays_fail_safe_without_measurable_roots(tmp_path, missing):
    free = [1000]
    with disk_guard.DiskWatch([tmp_path / "missing"] if missing else [], tmp_path,
                              disk_usage_fn=lambda _: SimpleNamespace(free=free[0]), net_bytes_fn=lambda: None,
                              min_free_bytes=20, critical_free_bytes=10, floor_min_drop_bytes=5) as guard:
        free[0] = 18
        guard.poll()
        assert guard.tripped[0] == "disk_floor"


def test_floor_stays_armed_after_amplification_while_the_build_turn_finishes(tmp_path):
    free, trips = [1000], []
    with disk_guard.DiskWatch([tmp_path], tmp_path, disk_usage_fn=lambda _: SimpleNamespace(free=free[0]),
                              net_bytes_fn=lambda: 0, min_free_bytes=20, critical_free_bytes=10,
                              max_local_amplification_bytes=100, on_trip=lambda kind, _: trips.append(kind)) as guard:
        (tmp_path / "dup.safetensors").write_bytes(b"x" * 200)
        free[0] = 800
        guard.poll()
        guard.poll()
        assert trips == ["amplification"]
        free[0] = 1
        guard.poll()
        assert trips == ["amplification", "disk_floor"] and guard.tripped[0] == "disk_floor"


def test_an_initial_trip_callback_failure_can_still_be_closed(tmp_path):
    def unavailable(*_):
        raise OSError("cannot save stop")

    guard = disk_guard.DiskWatch([], tmp_path, disk_usage_fn=lambda _: SimpleNamespace(free=1),
                                net_bytes_fn=lambda: None, on_trip=unavailable)
    with pytest.raises(OSError, match="cannot save stop"):
        guard.start()
    assert guard.close()["tripped"][0] == "disk_floor"


def test_exact_copy_is_detected_but_hardlinks_and_different_contents_are_not(tmp_path):
    original = tmp_path / "original.bin"
    original.write_bytes(b"x" * 60)
    with watch(tmp_path) as guard:
        (tmp_path / "copy.bin").write_bytes(original.read_bytes())
        (tmp_path / "different.bin").write_bytes(b"y" * 60)
        os.link(original, tmp_path / "linked.bin")
        result = guard.audit()
        assert [x["path"] for x in result["duplicates"]] == [str(tmp_path / "copy.bin")]
        assert not result["near_copies"]
        assert "original.bin" in disk_guard.reason(result)
    assert guard.close() == result


def test_sample_match_requires_full_hash_and_grown_files_are_audited(tmp_path):
    size = 3 * 1024**2
    (tmp_path / "source.bin").write_bytes(b"a" * size)
    growing = tmp_path / "growing.bin"
    growing.write_bytes(b"a" * 10)
    with watch(tmp_path) as guard:
        candidate = tmp_path / "candidate.bin"
        candidate.write_bytes(b"a" * size)
        with candidate.open("r+b") as file:
            file.seek(size // 2)
            file.write(b"b")
        growing.write_bytes(b"a" * size)
        assert [x["path"] for x in guard.audit()["duplicates"]] == [str(growing)]


def test_near_copy_allows_shrinking_quantization_and_standard_hf_downloads(tmp_path):
    hf = tmp_path / "hf"
    blobs = hf / "hub" / "models--source" / "blobs"
    blobs.mkdir(parents=True)
    (blobs / "hash-without-suffix").write_bytes(b"a" * 200)
    with watch(tmp_path, hf_roots=[hf]) as guard:
        (tmp_path / "remapped.safetensors").write_bytes(b"b" * 190)
        (tmp_path / "quantized.safetensors").write_bytes(b"c" * 100)
        (blobs / "new.safetensors").write_bytes(b"d" * 200)
        result = guard.audit()
        assert [x["path"] for x in result["near_copies"]] == [str(tmp_path / "remapped.safetensors")]
        assert not result["cache_pollution"]


def test_hf_pollution_distinguishes_existing_user_folders(tmp_path):
    existing = tmp_path / "checkpoints"
    existing.mkdir()
    (existing / "small.txt").write_bytes(b"a")
    with watch(tmp_path, hf_roots=[tmp_path]) as guard:
        assert not guard.audit()["cache_pollution"]
        (existing / "ordinary.bin").write_bytes(b"a" * 60)
        assert not guard.audit()["cache_pollution"]
        (existing / "huge.bin").write_bytes(b"b" * 110)
        new = tmp_path / "converted-weights"
        new.mkdir()
        (new / "weights.bin").write_bytes(b"c" * 60)
        assert {x["path"] for x in guard.audit()["cache_pollution"]} == {
            str(existing / "huge.bin"), str(new / "weights.bin")}


@pytest.mark.parametrize("suffix", [".tmp", ".part", ".incomplete"])
def test_only_new_or_grown_orphan_temps_are_flagged(tmp_path, suffix):
    (tmp_path / ("existing" + suffix)).write_bytes(b"a" * 20)
    with watch(tmp_path) as guard:
        orphan = tmp_path / ("new" + suffix)
        orphan.write_bytes(b"b" * 20)
        (tmp_path / ("small" + suffix)).write_bytes(b"x")
        assert [x["path"] for x in guard.audit()["orphan_temps"]] == [str(orphan)]
        orphan.unlink()
        assert not guard.audit()["orphan_temps"]


def test_poll_thread_trips_once_and_is_joined(tmp_path):
    free, notified = [1000], threading.Event()
    guard = disk_guard.DiskWatch([], tmp_path, disk_usage_fn=lambda _: SimpleNamespace(free=free[0]),
                                net_bytes_fn=lambda: None, critical_free_bytes=10, min_free_bytes=20,
                                poll_interval=0.01, on_trip=lambda *_: notified.set()).start()
    try:
        free[0] = 1
        assert notified.wait(3)
    finally:
        guard.close()
    assert not guard._thread.is_alive()


def test_a_measurement_data_root_created_after_start_is_watched(tmp_path):
    root = tmp_path / "measure-app"
    with watch(root) as guard:
        root.mkdir()
        (root / "leftover.tmp").write_bytes(b"x" * 20)
        assert guard.audit()["orphan_temps"][0]["path"] == str(root / "leftover.tmp")


def test_proxy_counts_only_downstream_and_authenticates_stats(tmp_path):
    async def scenario():
        bucket = netcap.Bucket(0)

        async def echo(reader, writer):
            writer.write(await reader.read())
            writer.close()

        origin = await asyncio.start_server(echo, "127.0.0.1", 0)
        proxy = await asyncio.start_server(lambda r, w: netcap._client(r, w, bucket, "kept"), "127.0.0.1", 0)
        async with origin, proxy:
            port = proxy.sockets[0].getsockname()[1]
            record = tmp_path / "proxy.json"
            record.write_text(json.dumps({"port": port, "token": "kept"}), encoding="utf-8")
            assert await asyncio.to_thread(netcap.downloaded_bytes, tmp_path) == 0
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(f"CONNECT 127.0.0.1:{origin.sockets[0].getsockname()[1]} HTTP/1.1\r\n\r\n".encode())
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"payload")
            writer.write_eof()
            assert await reader.read() == b"payload"
            writer.close()
            assert await asyncio.to_thread(netcap.downloaded_bytes, tmp_path) == 7
            assert bucket.downloaded_bytes == 7
            record.write_text(json.dumps({"port": port, "token": "replaced"}), encoding="utf-8")
            assert await asyncio.to_thread(netcap.downloaded_bytes, tmp_path) is None

    asyncio.run(scenario())


def test_proxy_stats_fail_open_when_absent_unreachable_or_malformed(tmp_path):
    assert netcap.downloaded_bytes(tmp_path) is None
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    record = tmp_path / "proxy.json"
    record.write_text(json.dumps({"port": port, "token": "t"}), encoding="utf-8")
    assert netcap.downloaded_bytes(tmp_path) is None
    record.write_text("[]", encoding="utf-8")
    assert netcap.downloaded_bytes(tmp_path) is None


def test_shared_cache_roots_retains_hf_home_before_it_exists(tmp_path, monkeypatch):
    root = tmp_path / "hf"
    monkeypatch.setenv("HF_HOME", str(root))
    assert disk_guard.shared_cache_roots() == [root]
    root.mkdir()
    assert disk_guard.shared_cache_roots() == [root]


@pytest.fixture
def build_watch(tmp_path, monkeypatch):
    monkeypatch.setenv("ONESHOT_RUNTIME_ROOT", str(tmp_path / "runtime"))
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "uv"))
    clean = {"state": "clean"}
    monkeypatch.setattr(watched.owner_data, "roots", lambda _: [])
    monkeypatch.setattr(watched.owner_data, "Watch", lambda *_: SimpleNamespace(settled=lambda: clean, close=lambda: clean))
    monkeypatch.setattr(disk_guard, "shared_cache_roots", lambda: [])
    constructor = disk_guard.DiskWatch
    guards, stops = [], []

    def small(roots, drive, hf, **kwargs):
        guard = constructor(roots, drive, hf, disk_usage_fn=lambda _: SimpleNamespace(free=1000),
                            net_bytes_fn=lambda: None, min_free_bytes=20, critical_free_bytes=10,
                            large_file_bytes=50, near_copy_min_bytes=100, orphan_tmp_bytes=10, **kwargs)
        guards.append(guard)
        return guard

    monkeypatch.setattr(disk_guard, "DiskWatch", small)
    store = SimpleNamespace(folder=tmp_path, put=lambda **_: None, stop=lambda *args: stops.append(args))
    yield store, guards, stops
    watched.cleared("disk-test")


def test_build_read_and_close_audit_and_mask_the_disk_verdict(tmp_path, build_watch):
    store, guards, _ = build_watch
    chat = SimpleNamespace(hide={"secret-value": "[hidden]"})
    watched.begin("disk-test", tmp_path, store, "turn", "build", None, chat)
    assert tmp_path / "runtime/disk-test" in guards[0].roots
    assert tmp_path / "uv" in guards[0].tmp_only_roots
    (tmp_path / "secret-value.tmp").write_bytes(b"x" * 20)
    why = watched.read("disk-test")
    assert "secret-value" not in why and "[hidden]" in why and "임시" in why
    assert watched.close("disk-test", store, "other") == ""
    assert watched.close("disk-test", store, "turn") == why
    assert not guards[0]._thread.is_alive()


def test_build_floor_trip_halts_turn_and_saves_masked_disk_stop(tmp_path, build_watch):
    store, guards, stops = build_watch
    closed, halted = [], threading.Event()
    chat = SimpleNamespace(hide={"secret-drive": "[drive]"}, close=lambda: closed.append(True))
    run = SimpleNamespace(halt=SimpleNamespace(flag=halted.set))
    watched.begin("disk-test", tmp_path, store, "turn", "build", None, chat, run)
    guards[0].free_before = {"secret-drive": 1000}
    guards[0].disk_usage = lambda _: SimpleNamespace(free=1)
    guards[0].poll()
    assert halted.is_set() and closed == [True]
    assert stops[-1][0] == "disk" and "secret-drive" not in stops[-1][1] and "[drive]" in stops[-1][1]
    watched.close("disk-test", store)
    assert stops[-1][0] == "disk"


def test_build_floor_still_closes_the_session_if_the_stop_cannot_be_saved(tmp_path, build_watch):
    store, guards, _ = build_watch
    closed = []
    chat = SimpleNamespace(close=lambda: closed.append(True))
    watched.begin("disk-test", tmp_path, store, "turn", "build", None, chat)

    def unavailable(*_):
        raise OSError("no space to record the stop")

    store.stop = unavailable
    guards[0].disk_usage = lambda _: SimpleNamespace(free=1)
    with pytest.raises(OSError, match="no space"):
        guards[0].poll()
    assert closed == [True]


def test_replacing_a_watch_closes_its_disk_thread_even_if_the_owner_watch_raises(tmp_path, build_watch):
    store, guards, _ = build_watch
    watched.begin("disk-test", tmp_path, store, "old", "build", None)

    def unavailable():
        raise OSError("owner watch close failed")

    watched._watches["disk-test"][1].close = unavailable
    with pytest.raises(OSError, match="owner watch close failed"):
        watched.begin("disk-test", tmp_path, store, "new", "build", None)
    assert not guards[0]._thread.is_alive()


@pytest.mark.parametrize("kind", ["disk_floor", "amplification", "audit", "sibling_audit", "owner_stop"])
def test_measurement_disk_guard_routes_stops_and_build_failures(at_measure, monkeypatch, kind):  # noqa: F811
    from main import oneshot_measure as measure

    tree, sent = at_measure
    given()
    monkeypatch.setitem(measure.HALTS, "budget", measure.Halted())
    free, guards = [1000], []
    constructor = disk_guard.DiskWatch
    monkeypatch.setattr(disk_guard, "shared_cache_roots", lambda: [])
    prior = measure.oneshot_spec.store("budget").folder / "measure" / "prior.raw"
    prior.mkdir(parents=True)
    (prior / "untouched.tmp").write_bytes(b"x" * 20)

    def small(roots, drive, hf, **kwargs):
        folder = measure.oneshot_spec.store("budget").folder
        assert tree in roots and any(p.suffix == ".raw" for p in roots) and folder / "measure" not in roots
        assert folder / "measure-app" in roots and callable(kwargs["extra_roots"])
        assert watched.oneshot_runtime.shared_runtime_dir("budget") in roots
        guard = constructor(roots, drive, hf, disk_usage_fn=lambda _: SimpleNamespace(free=free[0]),
                            net_bytes_fn=lambda: 0, min_free_bytes=20, critical_free_bytes=10,
                            max_local_amplification_bytes=100, large_file_bytes=50,
                            near_copy_min_bytes=100, orphan_tmp_bytes=10, **kwargs)
        guards.append(guard)
        return guard

    monkeypatch.setattr(disk_guard, "DiskWatch", small)
    real = measure.oneshot_measure_episodes.episodes_run

    def episodes(*args, **kwargs):
        value = real(*args, **kwargs)
        into = args[4].with_name(args[4].stem + "-listen.raw") if kind == "sibling_audit" else args[4]
        into.mkdir(exist_ok=True)
        (into / f"{KEY}.tmp").write_bytes(b"x" * (200 if kind == "amplification" else 20))
        if kind not in {"audit", "sibling_audit"}:
            free[0] = 1 if kind == "disk_floor" else 800
            guards[0].poll()
            if kind == "owner_stop":
                measure.stop("budget")
            raise ValueError("cancelled launch")
        return value

    monkeypatch.setattr(measure.oneshot_measure_episodes, "episodes_run", episodes)
    turns = len(sent)
    measure.measure("budget", "owner")
    assert guards and not guards[0]._thread.is_alive()
    assert KEY not in json.dumps(o(), ensure_ascii=False)
    if kind in {"disk_floor", "owner_stop"}:
        assert o()["stopped"]["reason"] == ("disk" if kind == "disk_floor" else "measure")
        assert o()["stopped"]["detail"]
        if kind == "disk_floor":
            assert o()["stopped"]["detail"].count("디스크 여유 공간이 부족하다") == 1
        assert not o().get("measure_fails") and len(sent) == turns
    else:
        assert o().get("measures"), o()
        assert o()["measures"][-1]["status"] == "failed" and o()["fix"] == "measure"
        assert "임시 파일" in o()["measures"][-1]["error"]
        assert "untouched.tmp" not in o()["measures"][-1]["error"]
        assert len(sent) == turns + 1


@pytest.mark.parametrize("near", [False, True])
def test_mtime_only_changes_keep_the_original_in_the_comparison_pool(tmp_path, near):
    source = tmp_path / "original.safetensors"
    source.write_bytes(b"a" * 200)
    with watch(tmp_path) as guard:
        info = source.stat()
        os.utime(source, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))
        copy = tmp_path / "copy.safetensors"
        copy.write_bytes(b"b" * 190 if near else source.read_bytes())
        result = guard.audit()
        assert result["near_copies" if near else "duplicates"] == [
            {"path": str(copy), "size": copy.stat().st_size, "original": str(source)}]


@pytest.mark.parametrize("hf", [False, True])
@pytest.mark.parametrize("near", [False, True])
def test_same_turn_weights_compare_against_downloads_before_local_copies(tmp_path, hf, near):
    root = tmp_path / "z-hf"
    source = root / "hub" / "models--source" / "blobs" / "hash" if hf else tmp_path / "a-source.bin"
    copy = tmp_path / "b-copy.safetensors"
    with watch(tmp_path, hf_roots=[root]) as guard:
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(b"a" * 200)
        copy.write_bytes(b"b" * 190 if near else source.read_bytes())
        result = guard.audit()
        assert [i["path"] for i in result["near_copies" if near else "duplicates"]] == [str(copy)]
        assert result["near_copies" if near else "duplicates"][0]["original"] == str(source)
        assert not result["duplicates" if near else "near_copies"]


def test_exact_duplicate_wins_over_an_earlier_near_match(tmp_path):
    (tmp_path / "a-near.bin").write_bytes(b"b" * 200)
    source = tmp_path / "z-original.bin"
    source.write_bytes(b"a" * 200)
    with watch(tmp_path) as guard:
        copy = tmp_path / "copy.safetensors"
        copy.write_bytes(source.read_bytes())
        result = guard.audit()
        assert len(result["duplicates"]) == 1 and not result["near_copies"]
        assert disk_guard.reason(result).count(str(copy)) == 1


@pytest.mark.parametrize("initial,after", [(("old", 500), ("new", 650)), (("old", 500), ("new", 150)),
                                         (("same", 500), ("same", 150)), (500, 150)])
def test_proxy_restart_disables_amplification_for_the_window_but_keeps_floors(tmp_path, initial, after):
    free, counter = [1000], [initial]
    with watch(tmp_path, disk_usage_fn=lambda _: SimpleNamespace(free=free[0]),
               net_bytes_fn=lambda: counter[0], max_local_amplification_bytes=100) as guard:
        free[0], counter[0] = 850, after
        guard.poll()
        assert guard.tripped is None
        free[0] = 200
        counter[0] = ("new", 1000) if isinstance(after, tuple) else 1000
        guard.poll()
        assert guard.tripped is None
        free[0] = 1
        guard.poll()
        assert guard.tripped[0] == "disk_floor"


def test_counter_regression_above_its_initial_count_also_disables_amplification(tmp_path):
    free, counter = [1000], [500]
    with watch(tmp_path, disk_usage_fn=lambda _: SimpleNamespace(free=free[0]),
               net_bytes_fn=lambda: counter[0], max_local_amplification_bytes=100) as guard:
        free[0], counter[0] = 850, 650
        guard.poll()
        free[0], counter[0] = 800, 600
        guard.poll()
        free[0], counter[0] = 200, 1000
        guard.poll()
        assert guard.tripped is None


def test_default_counter_subtracts_downloads_and_still_detects_local_amplification(tmp_path, monkeypatch):
    free, downloaded = [1000], [500]
    monkeypatch.setattr(netcap, "download_counter", lambda: ("instance", downloaded[0]))
    with disk_guard.DiskWatch([tmp_path], tmp_path, disk_usage_fn=lambda _: SimpleNamespace(free=free[0]),
                              min_free_bytes=20, critical_free_bytes=10,
                              max_local_amplification_bytes=100) as guard:
        (tmp_path / "dl.bin").write_bytes(b"x" * 150)
        free[0], downloaded[0] = 850, 650
        guard.poll()
        assert guard.tripped is None
        (tmp_path / "local-copy.bin").write_bytes(b"y" * 150)
        free[0] = 700
        guard.poll()
        assert guard.tripped[0] == "amplification"


@pytest.mark.parametrize("kind", ["disk_floor", "amplification"])
def test_all_volumes_and_missing_roots_are_monitored_once(tmp_path, kind):
    tree, hf = tmp_path / "D-tree", tmp_path / "C-hf"
    tree.mkdir()
    hf.mkdir()
    free, downloaded, queried = {"D": 1000, "C": 1000}, [0], []

    def drive(path):
        return "C" if path.is_relative_to(hf) else "D"

    def usage(path):
        queried.append(path)
        return SimpleNamespace(free=free[drive(path)])

    with disk_guard.DiskWatch([tree, hf / "not-created" / "agent", hf], tree,
                              disk_usage_fn=usage, net_bytes_fn=lambda: downloaded[0], drive_key_fn=drive,
                              min_free_bytes=20, critical_free_bytes=10,
                              max_local_amplification_bytes=100) as guard:
        assert set(guard.free_before) == {tree, hf}
        queried.clear()
        if kind == "disk_floor":
            free["C"] = 1
        else:
            (tree / "d.bin").write_bytes(b"a" * 70)
            (hf / "c.bin").write_bytes(b"b" * 80)
            free.update(D=930, C=920)
            downloaded[0] = 20
        guard.poll()
        assert queried == [tree, hf] and guard.tripped[0] == kind
        if kind == "disk_floor":
            assert str(hf) in guard.tripped[1] and "999 bytes" in guard.tripped[1]
        else:
            assert "130 bytes" in guard.tripped[1]


def test_roots_on_the_same_real_volume_do_not_multiply_usage(tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    free = [1000]
    with disk_guard.DiskWatch([tmp_path, other, other / "future"], tmp_path,
                              disk_usage_fn=lambda _: SimpleNamespace(free=free[0]), net_bytes_fn=lambda: 0,
                              min_free_bytes=20, critical_free_bytes=10,
                              max_local_amplification_bytes=100) as guard:
        assert len(guard.free_before) == 1
        free[0] = 940
        guard.poll()
        assert guard.tripped is None


def test_poll_and_audit_before_start_are_safe(tmp_path):
    (tmp_path / "existing.tmp").write_bytes(b"x" * 20)
    guard = disk_guard.DiskWatch([tmp_path], tmp_path, orphan_tmp_bytes=10)
    guard.poll()
    assert not guard._started and guard.net_before is None and guard.free_before == {}
    assert guard.close()["orphan_temps"] == []


def test_file_symlinks_are_never_followed_or_audited_as_copies(tmp_path, monkeypatch):
    root = tmp_path / "hf"
    custom = root / "converted-weights"
    custom.mkdir(parents=True)
    link = custom / "link.safetensors"
    with watch(tmp_path, hf_roots=[root]) as guard:
        link.touch()
        lstat, target_stat = Path.lstat, Path.stat

        def leaf_info(path, *args, **kwargs):
            return SimpleNamespace(st_mode=stat.S_IFLNK) if path == link else lstat(path, *args, **kwargs)

        def no_follow(path, *args, **kwargs):
            assert path != link, "the file link was followed"
            return target_stat(path, *args, **kwargs)

        monkeypatch.setattr(Path, "lstat", leaf_info)
        monkeypatch.setattr(Path, "stat", no_follow)
        result = guard.audit()
        assert not any(result[k] for k in ("duplicates", "near_copies", "cache_pollution", "orphan_temps"))


def test_missing_hf_home_is_audited_when_created_mid_turn(tmp_path, monkeypatch):
    root = tmp_path / "new-hf"
    monkeypatch.setenv("HF_HOME", str(root))
    with watch(tmp_path, hf_roots=disk_guard.shared_cache_roots()) as guard:
        target = root / "converted-weights" / "weights.bin"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"x" * 60)
        assert guard.audit()["cache_pollution"][0]["path"] == str(target)


@pytest.mark.parametrize("kind", ["temp", "copy"])
def test_current_episode_sibling_paths_are_in_amplification_and_exit_audit(tmp_path, kind):
    free = [1000]
    raw = tmp_path / "m2-head.raw"
    raw.mkdir()
    source = raw / "source.safetensors"
    source.write_bytes(b"a" * 200)
    prior = tmp_path / "m1-head" / "listen" / "output.wav"
    prior.parent.mkdir(parents=True)
    prior.write_bytes(b"x" * 60)
    with watch(raw, disk_usage_fn=lambda _: SimpleNamespace(free=free[0]),
               net_bytes_fn=lambda: 0, max_local_amplification_bytes=100,
               extra_roots=lambda: raw.parent.glob(f"{raw.stem}-*.raw")) as guard:
        sibling = tmp_path / "m2-head-listen.raw"
        sibling.mkdir()
        target = sibling / ("weights.incomplete" if kind == "temp" else "copy.safetensors")
        target.write_bytes(b"x" * 120 if kind == "temp" else source.read_bytes())
        free[0] = 800
        guard.poll()
        assert str(target) in guard.tripped[1]
        result = guard.audit()
        assert prior not in guard.baseline
        assert result["orphan_temps" if kind == "temp" else "duplicates"][0]["path"] == str(target)
        if kind == "temp":
            assert not result["duplicates"]


@pytest.fixture
def build_floor_world(built_world, monkeypatch):  # noqa: F811
    from main import oneshot, oneshot_build, oneshot_spec, work

    tree, sent = built_world
    free, guards, events = [1000], [], []
    clean = {"state": "clean"}
    monkeypatch.setattr(watched.owner_data, "roots", lambda _: [])
    monkeypatch.setattr(watched.owner_data, "Watch", lambda *_: SimpleNamespace(settled=lambda: clean, close=lambda: clean))
    monkeypatch.setattr(disk_guard, "shared_cache_roots", lambda: [tree.parent / "future-hf"])
    constructor = disk_guard.DiskWatch

    def small(roots, drive, hf, **kwargs):
        guard = constructor(roots, drive, hf, disk_usage_fn=lambda _: SimpleNamespace(free=free[0]),
                            net_bytes_fn=lambda: None, min_free_bytes=20, critical_free_bytes=10,
                            large_file_bytes=50, near_copy_min_bytes=100, orphan_tmp_bytes=10, **kwargs)
        guards.append(guard)
        return guard

    def stopped(halt):
        assert halt.is_set()
        events.append("stop")

    chat = SimpleNamespace(id="c", parent_id=None, repo=str(tree), hide={str(tree): "[drive]"},
                           stop=stopped, close=lambda: events.append("close"))
    monkeypatch.setattr(disk_guard, "DiskWatch", small)
    monkeypatch.setattr(work, "session", lambda *a: chat)
    monkeypatch.setattr(work, "notice", lambda *a: None)
    monkeypatch.setattr(oneshot, "role_config", lambda *a: {"model": "m", "effort": "e"})
    monkeypatch.setattr(oneshot, "codex_role", lambda *a: False)
    monkeypatch.setattr(oneshot_build, "idle", lambda _: events.append("idle"))
    yield SimpleNamespace(tree=tree, store=oneshot_spec.store("budget"), sent=sent, free=free,
                          guards=guards, events=events, chat=chat)
    watched.cleared("budget")
    assert all(g._thread is None or not g._thread.is_alive() for g in guards)


@pytest.mark.parametrize("stage", ["tests", "build"])
@pytest.mark.parametrize("when", ["background", "read", "check_refused", "check_passed", "joined", "history", "error"])
def test_checked_preserves_masked_disk_stops_without_charging_attempts(build_floor_world, monkeypatch, stage, when):
    from main import oneshot_build, oneshot_escalate, oneshot_repair_diagnostic, oneshot_spec

    env = build_floor_world
    oneshot_spec.saved("budget", oneshot={"stage": stage, "working": stage, "attempts": 2, "turn_head": "before"})
    run = Turn()
    run.halt = Halt()
    run.chat = env.chat
    watched.begin("budget", env.tree, env.store, run.token, "build", None, env.chat, run)
    guard = env.guards[0]

    def check(*_):
        env.free[0] = 1
        if when != "joined":
            guard.poll()
        if when == "history":
            raise oneshot_repair_diagnostic.MissingHistory("history unavailable")
        if when == "error":
            raise RuntimeError("check failed")
        return "stage refused" if when == "check_refused" else ""

    monkeypatch.setitem(oneshot_build.STAGES, stage, (check, "tests" if stage == "tests" else "gate", None, None))
    monkeypatch.setattr(oneshot_escalate, "counted", lambda *a: pytest.fail("the host disk stop charged an attempt"))
    if when in {"background", "read"}:
        env.free[0] = 1
        if when == "background":
            thread = threading.Thread(target=guard.poll)
            thread.start()
            thread.join(3)
            assert not thread.is_alive()
    assert oneshot_build.checked(env.tree, run, spec(), "done") is None
    detail = o()["stopped"]["detail"]
    assert o()["stopped"]["reason"] == "disk" and o()["attempts"] == 2
    assert detail == run.disk_floor and str(env.tree) not in detail and "[drive]" in detail
    assert "999 bytes" in detail and not getattr(run, "passed", False)
    assert env.events[:2] == ["stop", "close"] and not env.sent
    assert o()["owner_watch"] is None


@pytest.mark.parametrize("when", ["initial", "after_watch", "admission"])
def test_send_never_starts_a_critical_disk_turn_or_replaces_its_stop(build_floor_world, monkeypatch, when):
    from main import oneshot_build, work

    env = build_floor_world
    runs, admitted = [], []
    original = watched.begin

    def begin(*args, **kwargs):
        runs.append(args[-1])
        result = original(*args, **kwargs)
        if when == "after_watch":
            raise OSError("No space left on device")
        return result

    def admission(*args):
        admitted.append(True)
        assert when == "admission", "work.begin ran after the initial disk floor trip"
        env.free[0] = 1
        env.guards[0].poll()
        raise OSError("No space left on device")

    monkeypatch.setattr(watched, "begin", begin)
    monkeypatch.setattr(work, "begin", admission)
    env.free[0] = 1000 if when == "admission" else 1
    before = o().get("attempts", 0)
    SEND("budget", "tests", "build")
    assert bool(admitted) is (when == "admission")
    assert o()["stopped"]["reason"] == "disk" and o()["stopped"]["detail"] == runs[0].disk_floor
    assert str(env.tree) not in runs[0].disk_floor and "[drive]" in runs[0].disk_floor
    assert o().get("attempts", 0) == before and o()["owner_watch"] is None and not o().get("inflight")
    assert runs[0].over and runs[0].ended.is_set() and runs[0].token not in oneshot_build.Turn.alive
    assert str(env.tree) not in work._busy and env.events == ["stop", "close", "idle"]


def test_a_late_disk_floor_preserves_the_stop_when_a_follow_up_is_invoked(build_floor_world):
    from main import oneshot_build

    env, sent, run = build_floor_world, [], Turn()
    follow = oneshot_build.unless_stopped(run, "budget", lambda: sent.append(True))
    watched.stop_floor(env.store, run, "masked disk detail")
    follow()
    assert not sent and o()["stopped"]["reason"] == "disk" and o()["stopped"]["detail"] == run.disk_floor
    assert oneshot_build.unless_stopped(run, "budget", lambda: sent.append(True)) is None


def test_a_starting_build_watch_is_not_published_until_ready(tmp_path, build_watch, monkeypatch):
    store, guards, _ = build_watch
    reached, release, errors = threading.Event(), threading.Event(), []
    original = disk_guard.DiskWatch

    def delayed(*args, **kwargs):
        guard = original(*args, **kwargs)
        start = guard.start

        def begin():
            reached.set()
            assert release.wait(3)
            return start()

        guard.start = begin
        return guard

    def begin():
        try:
            watched.begin("disk-test", tmp_path, store, "turn", "build", None)
        except BaseException as exc:
            errors.append(exc)

    monkeypatch.setattr(disk_guard, "DiskWatch", delayed)
    thread = threading.Thread(target=begin)
    thread.start()
    try:
        assert reached.wait(3) and watched.read("disk-test") == ""
        assert not guards[0]._started
    finally:
        release.set()
        thread.join(3)
    assert not errors and not thread.is_alive() and guards[0]._started


@pytest.mark.parametrize("episode", [False, True])
def test_consecutive_measurement_outputs_do_not_compare_with_kept_history(tmp_path, episode):
    tree, folder = tmp_path / "tree", tmp_path / "store"
    tree.mkdir()
    measure = folder / "measure"
    raw = measure / "m2-1234567890ab.raw"
    raw.mkdir(parents=True)
    payload = b"RIFF" + b"x" * 100
    previous = []
    for name in ("m1-1234567890ab", "m1-1234567890ab-ep1-xyz", "m1-1234567890ab-cut1",
                 "m2-1234567890ab-cut1", "m2-1234567890ab-ep1-kept", "m1-1234567890ab-ep1-old.raw"):
        wave = measure / name / "listen" / "output.wav"
        wave.parent.mkdir(parents=True)
        wave.write_bytes(payload)
        previous.append(wave)
    with disk_guard.DiskWatch([tree, folder / "measure-app", raw], tree,
                              extra_roots=lambda: raw.parent.glob(f"{raw.stem}-*.raw"),
                              disk_usage_fn=lambda _: SimpleNamespace(free=1000), net_bytes_fn=lambda: None,
                              min_free_bytes=20, critical_free_bytes=10, large_file_bytes=50,
                              orphan_tmp_bytes=10) as guard:
        assert not any(p in guard.baseline for p in previous)
        target = (measure / "m2-1234567890ab-ep1-xyz.raw" if episode else raw) / "listen" / "output.wav"
        target.parent.mkdir(parents=True)
        target.write_bytes(payload)
        assert target.stat().st_size >= guard.large_file_bytes
        assert target in guard._changed() and not guard.audit()["duplicates"]


@pytest.mark.parametrize("where", ["ancestor", "key", "missing_usage", "unavailable_usage"])
@pytest.mark.parametrize("kind", ["disk_floor", "amplification"])
def test_unavailable_auxiliary_roots_do_not_disable_available_volumes(tmp_path, monkeypatch, where, kind):
    tree, auxiliary = tmp_path / "tree", tmp_path / "unmounted"
    tree.mkdir()
    auxiliary.mkdir()
    free = [1000]
    ancestor = disk_guard._ancestor

    def lookup(path):
        if path == auxiliary and where == "ancestor":
            raise FileNotFoundError("drive unavailable")
        return ancestor(path)

    def drive(path):
        if path == auxiliary and where == "key":
            raise OSError("volume identity unavailable")
        return path.name

    def usage(path):
        if path == auxiliary:
            if where == "missing_usage":
                raise FileNotFoundError("drive unavailable")
            raise OSError("volume unavailable")
        return SimpleNamespace(free=free[0])

    monkeypatch.setattr(disk_guard, "_ancestor", lookup)
    with disk_guard.DiskWatch([tree, auxiliary], tree, [auxiliary], disk_usage_fn=usage,
                              drive_key_fn=drive, net_bytes_fn=lambda: 0, min_free_bytes=20,
                              critical_free_bytes=10, max_local_amplification_bytes=100) as guard:
        assert guard._started and guard.free_before == {tree: 1000}
        if kind == "amplification":
            (tree / "dup.bin").write_bytes(b"x" * 150)
        free[0] = 1 if kind == "disk_floor" else 850
        guard.poll()
        assert guard.tripped[0] == kind and tree in guard.free_before


@pytest.mark.parametrize("during_iteration", [False, True])
def test_extra_root_discovery_errors_leave_fixed_roots_watched(tmp_path, during_iteration):
    raw, sibling = tmp_path / "m2-head.raw", tmp_path / "m2-head-ep1-xyz.raw"
    raw.mkdir()

    def discovery():
        yield sibling
        raise OSError("episode directory changed")

    def roots():
        if during_iteration:
            return discovery()
        raise OSError("episode parent unavailable")

    with watch(raw, extra_roots=roots) as guard:
        target = raw / "current.tmp"
        target.write_bytes(b"x" * 20)
        sibling.mkdir()
        extra = sibling / "episode.tmp"
        extra.write_bytes(b"y" * 20)
        changed = guard._changed()
        assert target in changed and (extra in changed) is during_iteration
        assert {i["path"] for i in guard.audit()["orphan_temps"]} == {
            str(p) for p in (target, extra) if p in changed}


def test_real_auto_then_owner_measurements_accept_identical_large_outputs(at_measure, monkeypatch):  # noqa: F811
    from main import oneshot_measure as measure

    tree, sent = at_measure
    given()
    folder = measure.oneshot_spec.store("budget").folder / "measure"
    head = o()["built_head"][:12]
    payload = b"RIFF" + b"x" * 8188
    previous, guards = [], []
    constructor = disk_guard.DiskWatch
    monkeypatch.setattr(disk_guard, "shared_cache_roots", lambda: [])

    def small(roots, drive, hf, **kwargs):
        assert folder not in roots and any(p.suffix == ".raw" for p in roots)
        assert callable(kwargs["extra_roots"])
        guards.append(constructor(roots, drive, hf, disk_usage_fn=lambda _: SimpleNamespace(free=1000),
                                  net_bytes_fn=lambda: None, min_free_bytes=20, critical_free_bytes=10,
                                  large_file_bytes=4096, orphan_tmp_bytes=1024, **kwargs))
        return guards[-1]

    monkeypatch.setattr(disk_guard, "DiskWatch", small)
    real = measure.oneshot_measure_episodes.episodes_run

    def episodes(*args, **kwargs):
        value = real(*args, **kwargs)
        wave = args[4] / "listen" / "output.wav"
        wave.parent.mkdir()
        wave.write_bytes(payload)
        assert not any(p in guards[-1].baseline for p in previous)
        assert not guards[-1].audit()["duplicates"]
        return value

    monkeypatch.setattr(measure.oneshot_measure_episodes, "episodes_run", episodes)
    turns = len(sent)
    for mode, expected in (("auto", "passed"), ("owner", "owner")):
        monkeypatch.setitem(measure.HALTS, "budget", measure.Halted())
        measure.measure("budget", mode)
        assert o()["measures"][-1]["status"] == expected, o().get("stopped") or o()["measures"][-1]
        if mode == "auto":
            for name in (f"m1-{head}", f"m1-{head}-ep1-kept", f"m1-{head}-cut1"):
                kept = folder / name / "listen" / "output.wav"
                kept.parent.mkdir(parents=True, exist_ok=True)
                kept.write_bytes(payload)
                previous.append(kept)
    assert len(guards) == 2 and not any(g._thread.is_alive() for g in guards)
    assert len(sent) == turns and not o().get("fix")


def test_unwatched_drive_drop_does_not_trip_amplification_but_keeps_floor(tmp_path):
    """Unproxied downloads outside watched roots (e.g. Node https.get to runtime dir) or other host writes never
    falsely trip amplification, while the host disk floor remains enforced."""
    free, trips = [1000], []
    with disk_guard.DiskWatch([tmp_path], tmp_path, disk_usage_fn=lambda _: SimpleNamespace(free=free[0]),
                              net_bytes_fn=lambda: 0, min_free_bytes=20, critical_free_bytes=10,
                              max_local_amplification_bytes=100, on_trip=lambda *a: trips.append(a)) as guard:
        free[0] = 500
        guard.poll()
        assert guard.tripped is None and not trips
        free[0] = 5
        guard.poll()
        assert guard.tripped[0] == "disk_floor" and len(trips) == 1


def test_unproxied_standard_hf_downloads_do_not_trip_amplification(tmp_path):
    hf = tmp_path / "hf"
    blobs = hf / "hub" / "models--demo" / "blobs"
    xet = hf / "xet" / "chunks"
    blobs.mkdir(parents=True)
    xet.mkdir(parents=True)
    free = [1000]
    with disk_guard.DiskWatch([tmp_path], tmp_path, hf_roots=[hf],
                              disk_usage_fn=lambda _: SimpleNamespace(free=free[0]),
                              net_bytes_fn=lambda: 0, min_free_bytes=20, critical_free_bytes=10,
                              max_local_amplification_bytes=100, orphan_tmp_bytes=10) as guard:
        (blobs / "sha256-model").write_bytes(b"a" * 200)
        (xet / "chunk-0").write_bytes(b"b" * 200)
        free[0] = 600
        guard.poll()
        assert guard.tripped is None
        bad = hf / "converted-weights" / "copy.safetensors"
        bad.parent.mkdir(parents=True)
        bad.write_bytes(b"c" * 150)
        free[0] = 450
        guard.poll()
        assert guard.tripped[0] == "amplification" and str(bad) in guard.tripped[1]


def test_cross_volume_hdd_to_ssd_staging_is_not_flagged_as_duplicate(tmp_path):
    hdd, ssd = tmp_path / "D-hdd", tmp_path / "C-ssd"
    hdd.mkdir()
    ssd.mkdir()
    payload = b"w" * 200
    (hdd / "qwen3vl_32b.safetensors").write_bytes(payload)

    def drive(path):
        return "D" if path.is_relative_to(hdd) else "C"

    with disk_guard.DiskWatch([hdd, ssd], ssd, disk_usage_fn=lambda _: SimpleNamespace(free=1000),
                              net_bytes_fn=lambda: None, drive_key_fn=drive, min_free_bytes=20,
                              critical_free_bytes=10, large_file_bytes=50, near_copy_min_bytes=100,
                              orphan_tmp_bytes=10) as guard:
        staged = ssd / "qwen3vl_32b.safetensors"
        staged.write_bytes(payload)
        first = guard.audit()
        assert not first["duplicates"] and not first["near_copies"]
        same_vol_copy = ssd / "qwen3vl_32b_dup.safetensors"
        same_vol_copy.write_bytes(payload)
        second = guard.audit()
        assert [x["path"] for x in second["duplicates"]] == [str(same_vol_copy)]
        assert second["duplicates"][0]["original"] == str(staged)

def test_temporary_only_root_reports_orphans_without_weight_growth(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    old = cache / "old.tmp"
    old.write_bytes(b"a" * 100)
    free = [1000]
    with watch(tmp_path, tmp_only_roots=[tmp_path / "unused/../cache"], disk_usage_fn=lambda _: SimpleNamespace(free=free[0]),
               net_bytes_fn=lambda: 0, max_local_amplification_bytes=100) as guard:
        assert guard.tmp_only_roots == (cache,)
        for name in ("download.part", "copy.incomplete", "other.tmp", "weights.bin"):
            (cache / name).write_bytes(b"b" * 150)
        (cache / "small.tmp").write_bytes(b"a")
        free[0] -= 600
        guard.poll()
        audit = guard.audit()
        assert not guard.tripped and not audit["duplicates"] and not audit["near_copies"]
        assert {Path(item["path"]).name for item in audit["orphan_temps"]} == {
            "download.part", "copy.incomplete", "other.tmp"}
    assert old.exists() and (cache / "weights.bin").exists()


def test_floor_reports_three_largest_deltas_on_affected_drive(tmp_path):
    free = [1000]
    (tmp_path / "unchanged").write_bytes(b"u" * 800)
    small = tmp_path / "existing"
    small.write_bytes(b"a" * 9)
    with watch(tmp_path, disk_usage_fn=lambda _: SimpleNamespace(free=free[0])) as guard:
        small.write_bytes(b"a" * 15)
        for name, size in (("big", 52), ("medium", 24), ("third", 10)):
            (tmp_path / name).write_bytes(b"x" * size)
        free[0] = 1
        guard.poll()
        kind, why = guard.tripped
        assert kind == "disk_floor" and "999 bytes" in why
        assert why.index("big") < why.index("medium") < why.index("third")
        assert "unchanged" not in why and "existing" not in why
