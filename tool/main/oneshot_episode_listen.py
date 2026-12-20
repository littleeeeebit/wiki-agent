"""Host services for a version-two listening episode; acquisition brackets the product invocation."""

import hashlib
import json
import math
from pathlib import Path
import shutil
import stat
import tempfile

from . import oneshot_ear as ear, oneshot_listening, oneshot_live_source as live, oneshot_spec
from .oneshot_kept import kept_from, needs_ai, plain, strict, written
from . import oneshot_watch as watch


def history(spec):
    agent = (oneshot_spec.existing_folder(spec["repo"]) / "measure-app/agent").resolve()
    path = agent / "smoke/input/input.json"
    if not plain(path) or not plain(agent / "smoke/dub13.log") or path.stat().st_size > 65536:
        raise ValueError("dub13의 기존 입력 기록과 실행 로그가 필요합니다")
    data = path.read_bytes()
    document = strict(data.decode("utf-8"))
    url = document.get("url") if isinstance(document, dict) else None
    if not isinstance(url, str) or not url.startswith("https://"):
        raise ValueError("dub13 기록에서 원본 주소를 확인할 수 없습니다")
    return {"input_id": "M8", "url": url, "agent_dir": str(agent), "history_sha256": hashlib.sha256(data).hexdigest()}


def listen_episode(repo, output, plan, declared, episode, env, halt, hide, record, tree, run_product, run_checks):
    binding = declared["listen"]
    source = binding["source"]
    input_env = next(x["env"] for x in plan["inputs"] if x["id"] == source["input"])
    spec = oneshot_spec.spec_of(repo)
    store = oneshot_spec.store(repo)
    cache = store.folder / "listen-cache"
    head = record["head"]
    revision = hashlib.sha256(head.encode()).hexdigest()
    consumer_files = ("oneshot_listening.py", "oneshot_listening.mjs", "oneshot_episode_listen.py",
                      "oneshot_live_source.py", "oneshot_ear.py", "oneshot_media.py")
    consumer = hashlib.sha256("".join(live.digest(Path(__file__).with_name(name))
                                      for name in consumer_files).encode()).hexdigest()
    candidate = {"revision": revision, "build_id": (record.get("build") or {}).get("identity") or revision,
                 "plan_sha256": live.digest(tree / ".wiki/measure.json"), "producer_sha256": revision,
                 "consumer_sha256": consumer}
    inputs = {x["id"]: env[x["env"]] for x in plan["inputs"] if x["kind"] == "text" and
              any(e["listen"]["source"]["input"] == x["id"] for e in plan["episodes"])}
    history_binding = {}
    if any(x.get("resolve") for x in plan["inputs"]):
        # This producer's documented identity is the ordered manifest exported by listen-run.mjs.
        files = ["scripts/" + f for f in ("measure.mjs", "dub13.mjs", "listen-output.mjs", "listen-mapping.mjs",
                                         "listen-media.py", "listen-run.mjs")]
        files = [[f, live.digest(tree / f)] for f in files]
        candidate["producer_sha256"] = hashlib.sha256(json.dumps(files, separators=(",", ":")).encode()).hexdigest()
        if source["input"] == "M8":
            historical = history(spec)
            if inputs["M8"] != historical["url"]:
                raise ValueError("dub13 입력이 기존 원본과 달라졌습니다")
            history_binding = {"history_binding": historical}
            env["ONESHOT_AGENT_DIR"] = historical["agent_dir"]
    ctx = {"run_id": output.name, "episode_id": declared["id"], "candidate": candidate, "git_head": head,
           "input_id": source["input"], "input_value": env[input_env], "out": str(output.resolve()),
           "inputs": inputs, **history_binding}
    selection = {**binding, "source": {"input": source["input"], "start_s": source["start"]}}
    request = {"context": ctx, "supported_versions": [2], "plan": {"listen": {"version": 2},
               "inputs": plan["inputs"], "episodes": [{"id": declared["id"], "listen": selection}]}}
    kept = output.with_suffix("")
    owned = kept.with_name(kept.name + "-reference")
    owned.mkdir()
    recorder = original = given = None
    env["ONESHOT_LISTEN_CONTEXT"] = json.dumps(ctx, ensure_ascii=False)
    env.update(oneshot_listening.adapter_env())
    captured = isinstance(source["start"], dict)
    host_error = None

    def service(action, args):
        nonlocal recorder, original, given
        if action == "acquireOriginal":
            if captured:
                recorder = live.Recording(ctx["input_value"], owned, halt)
                original = recorder.path
            else:
                original = ear.fetched(ctx["input_value"], cache, halt)
            if not original:
                raise ValueError("독립 원본을 가져오지 못했습니다")
            return {"media_id": recorder.broadcast if recorder else source["input"]}
        if action == "runProduct":
            if not run_product():
                return {"state": "product-stopped"}
            given = ear.listened(output, {"listen": binding}, hide)
            if not given or "output" not in given:
                raise ValueError((given or {}).get("error") or ear.NO_OUTPUT)
            audio = {"path": binding["output"], "sha256": live.digest(output / binding["output"])}
            manifest = output / "listen-output.json"
            if captured or any(x.get("resolve") for x in plan["inputs"]) or manifest.exists():
                if not plain(manifest) or manifest.stat().st_size > 4 * 1024 * 1024:
                    raise ValueError("이번 실행의 출력 조각 목록이 없습니다")
                made = strict(manifest.read_text(encoding="utf-8"))
                if not isinstance(made, dict) or made.get("state") != "ready" or any(made.get(k) != ctx[k] for k in
                        ("run_id", "episode_id", "candidate", "input_id", "input_value")) or not isinstance(
                        made.get("output"), dict) or any(made["output"].get(k) != v for k, v in audio.items()):
                    raise ValueError("제품 출력의 실행·입력·후보·출력 해시가 일치하지 않습니다")
                if made.get("session_id") is not None:
                    report = strict((output / "report.json").read_text(encoding="utf-8"))
                    if (report.get("listening") or {}).get("session_id") != made["session_id"]:
                        raise ValueError("제품 출력과 실측 보고서의 세션이 다릅니다")
                return made
            return {**ctx, "state": "ready", "output": audio}
        if action == "alignSource":
            made = args["product"]
            if recorder:
                recorder.close()
                if made.get("broadcast_id", recorder.broadcast) != recorder.broadcast:
                    raise ValueError("독립 원본과 출력의 방송 식별자가 다릅니다")
                start, alignment = live.align(original, output, made.get("files"), halt)
            else:
                start, alignment = source["start"], {"basis": "declared-offset", "precision_s": 0, "uncertainty": []}
            length, span = ear.seconds(output / binding["output"], halt), ear.seconds(original, halt)
            if not length or not span or not all(map(math.isfinite, (length, span))) or start + length > span + .12:
                raise ValueError("독립 원본에 출력 전체와 대응하는 구간이 없습니다")
            if recorder and abs(alignment["coverage_s"][1] - length) > .12:
                raise ValueError("출력 조각의 길이가 전체 듣기 출력과 다릅니다")
            if not recorder:
                alignment.update(coverage_s=[0, length], anchors=[
                    {"output_s": t, "source_s": start + t} for t in (0, length / 2, length)])
            digest = live.digest(original)
            evidence = {"source_sha256": digest, "source_media": original.name if recorder else source["input"],
                        "input_value_sha256": hashlib.sha256(ctx["input_value"].encode()).hexdigest(),
                        "output_sha256": made["output"]["sha256"], "start_s": start, "alignment": alignment,
                        "run_id": ctx["run_id"], "input_id": source["input"], "git_head": head, "candidate": candidate,
                        "episode_id": declared["id"], "state": "ready"}
            written(owned / "listen-source.json", json.dumps(evidence, ensure_ascii=False))
            episode.update(source_sha256=digest, source_record=owned.name + "/listen-source.json", start_s=start)
            # The episode's consumer may read this pair until the raw invocation is collected.
            # A fresh subdirectory keeps producer-created links and partial files out of host writes.
            if not plain(output, stat.S_IFDIR):
                raise ValueError("에피소드 출력 폴더가 바뀌었습니다")
            original_dir = Path(tempfile.mkdtemp(prefix="reference-", dir=output))
            copy = original_dir / ("original" + original.suffix)
            shutil.copyfile(original, copy)
            if live.digest(copy) != digest:
                raise ValueError("원본을 보관하는 동안 영상이 바뀌었습니다")
            details = {"media_id": digest, "broadcast_id": recorder.broadcast if recorder else None,
                       "path": copy.relative_to(output).as_posix(), "sha256": digest, "media_start_s": 0,
                       "retained_range_s": [0, span]}
            manifest = {**evidence, "input_value": ctx["input_value"], "source": details}
            # Replace the directory entry atomically, even when a producer left its own claimed offset there.
            temp_manifest = original_dir / "record.json"
            temp_manifest.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            temp_manifest.replace(output / "listen-source.json")
            return {**ctx, **evidence}
        if action == "makeComparisonWindow":
            if not run_checks():
                return {"state": "product-stopped"}
            video = watch.watched(output, declared, hide)
            if video and video.get("error"):
                raise ValueError(video["error"])
            if why := kept_from(output, kept, hide, given, video):
                raise OSError(why)
            episode.update(folder=kept.name, input=source["input"], output=binding["output"])
            if not needs_ai(declared, episode, spec["oneshot"].get("ai_eval")):
                return {"state": "ready"}
            selected = {**binding, "source": {**source, "start": args["start_s"]}}
            paired = {**plan, "listen": selected, "episode_listening": True,
                      "preview_audio": declared.get("preview_audio", False)}
            verdict = ear.hear(kept / "listen", spec, paired,
                               env, cache, halt, hide, original=original, store=store)
            if not verdict:
                raise ValueError("에피소드 듣기가 중단됐습니다")
            episode["ear"] = verdict
            return {"state": "ready"}
        if action == "releaseOriginal" and recorder:
            recorder.close()
        return {}

    def checked_service(action, args):
        nonlocal host_error
        try:
            return service(action, args)
        except (ear.Deaf, OSError) as exc:
            host_error = exc
            raise

    with tempfile.TemporaryDirectory(prefix="oneshot-invocation-") as tmp:
        invocation = Path(tmp) / "invocation.json"
        written(invocation, env["ONESHOT_LISTEN_CONTEXT"])
        env["ONESHOT_LISTEN_CONTEXT_FILE"] = str(invocation)
        result = oneshot_listening.drive(request, checked_service)
    if host_error:
        raise host_error
    if result["state"] == "ready":
        return ear.failing({"mode": record["mode"], "ear": episode.get("ear")})
    return "" if result["state"] == "product-stopped" else result.get("reason") or "에피소드 듣기 근거가 없습니다"
