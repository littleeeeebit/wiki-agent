"""Small real files and deterministic counters exercise the disk guard without gigabytes of test writes."""

import asyncio
import json
import os
import socket
import threading
from types import SimpleNamespace

import pytest

import disk_guard
import netcap
from main import oneshot_owner_data as watched
from test_main import no_machine_settings  # noqa: F401 -- autouse fixture
from test_oneshot_build import built_world, o  # noqa: F401 -- fixture dependencies
from test_oneshot_measure import at_measure, given, KEY  # noqa: F401 -- shared measurement fixture
from test_oneshot_spec import world  # noqa: F401 -- fixture dependency


def watch(root, **kwargs):
    return disk_guard.DiskWatch([root], root, disk_usage_fn=lambda _: SimpleNamespace(free=1000),
                               net_bytes_fn=lambda: None, min_free_bytes=20, critical_free_bytes=10,
                               floor_min_drop_bytes=5, large_file_bytes=50, near_copy_min_bytes=100,
                               orphan_tmp_bytes=10, **kwargs).start()


@pytest.mark.parametrize("net,drop,kind", [(0, 150, "amplification"), (150, 150, None), (None, 150, None),
                                         (0, 982, "disk_floor"), (0, 991, "disk_floor"), (0, 2, None)])
def test_poll_subtracts_downloads_and_enforces_headroom(tmp_path, net, drop, kind):
    free, downloaded, trips = [1000], [0 if net is not None else None], []
    guard = disk_guard.DiskWatch([tmp_path], tmp_path, disk_usage_fn=lambda _: SimpleNamespace(free=free[0]),
                                net_bytes_fn=lambda: downloaded[0], min_free_bytes=20, critical_free_bytes=10,
                                floor_min_drop_bytes=5, max_local_amplification_bytes=100,
                                on_trip=lambda *args: trips.append(args)).start()
    try:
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


def test_floor_stays_armed_after_amplification_while_the_build_turn_finishes(tmp_path):
    free, trips = [1000], []
    with disk_guard.DiskWatch([], tmp_path, disk_usage_fn=lambda _: SimpleNamespace(free=free[0]),
                              net_bytes_fn=lambda: 0, min_free_bytes=20, critical_free_bytes=10,
                              max_local_amplification_bytes=100, on_trip=lambda kind, _: trips.append(kind)) as guard:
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


def test_shared_cache_roots_uses_hf_home_only_when_it_exists(tmp_path, monkeypatch):
    root = tmp_path / "hf"
    monkeypatch.setenv("HF_HOME", str(root))
    assert disk_guard.shared_cache_roots() == []
    root.mkdir()
    assert disk_guard.shared_cache_roots() == [root]


@pytest.fixture
def build_watch(tmp_path, monkeypatch):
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
    guards[0].drive_path = "secret-drive"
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


@pytest.mark.parametrize("kind", ["disk_floor", "amplification", "audit", "owner_stop"])
def test_measurement_disk_guard_routes_stops_and_build_failures(at_measure, monkeypatch, kind):  # noqa: F811
    from main import oneshot_measure as measure

    tree, sent = at_measure
    given()
    monkeypatch.setitem(measure.HALTS, "budget", measure.Halted())
    free, guards = [1000], []
    constructor = disk_guard.DiskWatch
    monkeypatch.setattr(disk_guard, "shared_cache_roots", lambda: [])

    def small(roots, drive, hf, **kwargs):
        assert tree in roots and any(p.name.endswith(".raw") for p in roots)
        assert measure.oneshot_spec.store("budget").folder / "measure-app" in roots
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
        (args[4] / f"{KEY}.tmp").write_bytes(b"x" * 20)
        if kind != "audit":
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
        assert not o().get("measure_fails") and len(sent) == turns
    else:
        assert o().get("measures"), o()
        assert o()["measures"][-1]["status"] == "failed" and o()["fix"] == "measure"
        assert "임시 파일" in o()["measures"][-1]["error"]
        assert len(sent) == turns + 1
