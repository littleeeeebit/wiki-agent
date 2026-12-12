"""Only an approved, live decoder check may resume the adapters build on an unchanged server."""

import hashlib
import json
import sys
from copy import deepcopy
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from main import oneshot_build, oneshot_codecopsd as codec, oneshot_spec, oneshot_stuck, specs, update
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_spec import world  # noqa: F401
from test_oneshot_tell import at, o


@pytest.fixture
def approved(world, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(update, "STARTED", "server")
    monkeypatch.setenv("AD_VIDEO_MAKER_GPU_PYTHON", sys.executable)
    monkeypatch.setattr(oneshot_build, "head", lambda path: "build")
    value = deepcopy(codec.APPROVAL)
    detail = oneshot_stuck.word({}, value)
    stop = dict(state="build", reason="maintenance", detail=detail, server="server")
    at("build", stopped=stop, tests_head="tests", design_head="design", contract=[codec.REFERENCE],
       told=[dict(stage="build", text=detail, ts=2)])
    entry = dict(ts=1, escalation=dict(target=codec.TARGET),
                 conflict_key=[codec.TARGET, "maintenance", "build", "tests", "design"],
                 answer=dict(kind="person", proposed="spec-update", value=value))
    design = o()["design"]
    design["tests"] = [dict(id="T7", test_name=codec.TEST, after_measure=dict(episode="adapters"))]
    oneshot_spec.saved("budget", escalations=[entry], worktree=str(tmp_path), oneshot={"design": design})
    image = tmp_path / codec.REFERENCE
    image.parent.mkdir(parents=True)
    image.write_bytes(b"reference")
    return stop


@pytest.mark.parametrize("failure", ["decoder", "reference", "approval", "race", "wrong_version", "empty", None])
def test_only_live_readiness_resumes_build_and_preserves_t7(approved, monkeypatch, failure):
    def run(args, cwd, **kwargs):
        if args[0] == "git":
            assert args[1:3] == ["diff", "--quiet"]
            return CompletedProcess(args, int(failure == "reference"))
        assert args[:2] == [str(Path(sys.executable).resolve()), "-I"]
        assert args[2:] == [str(Path(codec.__file__).resolve()), str(cwd / codec.REFERENCE)]
        if failure == "race":
            oneshot_spec.saved("budget", oneshot={"stopped": {**approved, "detail": "new request"}})
        digest = hashlib.sha256(b"reference").hexdigest()
        packages = {} if failure == "wrong_version" else codec.PACKAGES
        output = json.dumps(dict(python=sys.executable, packages=packages, macroblocks=1344,
                                 nonzero_residuals=0 if failure == "empty" else 10, reference_sha256=digest))
        return CompletedProcess(args, int(failure == "decoder"), output, "decoder missing")

    if failure == "approval":
        oneshot_spec.saved("budget", oneshot={"told": []})
    monkeypatch.setattr(specs, "sh", run)
    with patch.object(oneshot_build, "unstuck"), patch.object(oneshot_build, "resume") as resume, \
            patch.object(oneshot_spec, "view", lambda spec: spec):
        if failure:
            with pytest.raises(HTTPException) as blocked:
                oneshot_spec.resume("budget")
            assert blocked.value.status_code == 409 and o()["stopped"] and not resume.called
        else:
            oneshot_spec.resume("budget")
            text = resume.call_args.kwargs["maintenance"]
            assert approved["detail"] in text and "T7 is still pending" in text
            assert o()["stage"] == o()["working"] == "build" and not o()["stopped"]


@pytest.mark.parametrize("field", ["after", "reason", "extra_item"])
def test_mixed_maintenance_still_requires_a_server_change(approved, field):
    spec = oneshot_spec.spec_of("budget")
    value = spec["escalations"][-1]["answer"]["value"]
    if field == "extra_item":
        value["changes"].append(dict(id="T11", after="other", before=""))
    else:
        item = value if field == "reason" else value["changes"][0]
        item[field] += " Update the server for a new evidence format before resuming."
    o = spec["oneshot"]
    o["told"][-1]["text"] = o["stopped"]["detail"] = oneshot_stuck.word(spec, value)
    with patch.object(codec, "verify") as verify, pytest.raises(HTTPException, match="유지보수") as blocked:
        oneshot_stuck.maintenance_handoff(spec)
    assert blocked.value.status_code == 409
    verify.assert_not_called()


def test_decoder_mismatch_blocks_even_after_the_server_changes(approved, monkeypatch):
    monkeypatch.setattr(update, "STARTED", "updated")
    monkeypatch.setattr(codec, "version", lambda name: "0.6.0" if name == "imageio-ffmpeg" else "0.1.0")
    with pytest.raises(ValueError, match="imageio-ffmpeg 0.6.0"):
        codec.probe(b"")
    with patch.object(codec, "verify", side_effect=HTTPException(409, "decoder missing")), pytest.raises(
            HTTPException, match="decoder missing"):
        oneshot_stuck.maintenance_handoff(oneshot_spec.spec_of("budget"))
