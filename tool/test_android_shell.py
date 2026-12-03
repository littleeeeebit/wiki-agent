"""Source-level WebView policy guard; this does not replace an Android device test."""

from pathlib import Path
import json
import os
import re
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
POWERSHELL = shutil.which("pwsh")


def test_new_window_links_use_existing_navigation_guard_and_require_user_gesture():
    source = (ROOT / "android/app/src/main/java/dev/wikiagent/mobile/MainActivity.java").read_text(encoding="utf-8")
    settings = dict(re.findall(r"settings\.(setSupportMultipleWindows|setJavaScriptCanOpenWindowsAutomatically)\((true|false)\)", source))
    # Android treats target=_blank as top-level navigation when multiple
    # windows are disabled, so the installed WebViewClient handles the URL.
    assert settings.get("setSupportMultipleWindows") == "false"
    assert settings.get("setJavaScriptCanOpenWindowsAutomatically") == "false"
    assert "shouldOverrideUrlLoading" in source and "Intent.ACTION_VIEW" in source
    assert "request.hasGesture()" in source and "PairingLink.external(" in source


def test_tauri_companion_keeps_storage_and_has_no_native_command_grants():
    config = json.loads((ROOT / "android/tauri/tauri.conf.json").read_text(encoding="utf-8"))
    assert config["identifier"] == "dev.wikiagent.mobile"
    assert config["app"]["security"]["capabilities"] == []
    assert config["bundle"]["android"]["versionCode"] > 5
    runtime = (ROOT / "android/tauri/src/lib.rs").read_text(encoding="utf-8")
    assert "mobile_entry_point" in runtime
    assert ".invoke_handler(" not in runtime and ".plugin(" not in runtime
    source = (ROOT / "android/app/src/main/java/dev/wikiagent/mobile/MainActivity.java").read_text(encoding="utf-8")
    assert "extends TauriActivity" in source
    assert 'removeJavascriptInterface("ipc")' in source
    assert 'removeWebMessageListener(webView, "ipc")' in source
    assert 'PREFS = "mobile"' in source and 'ORIGIN = "origin"' in source
    assert "setDataDirectorySuffix" not in source and "deleteDatabase" not in source
    assert "setAllowFileAccess(false)" in source and "MIXED_CONTENT_NEVER_ALLOW" in source
    assert "setAcceptThirdPartyCookies(view, false)" in source and "handler.cancel()" in source


def test_release_build_refuses_replacement_keys_and_keeps_persistent_outputs():
    source = (ROOT / "tool/build_android.ps1").read_text(encoding="utf-8")
    assert "-genkeypair" not in source
    assert "android/release-signing.sha256" in source
    assert "raw/android/wiki-agent.apk" in source and "raw/android/wiki-agent.aab" in source
    assert "pre-tauri-0.1.4.apk" in source
    assert re.fullmatch(r"[0-9a-f]{64}\s*", (ROOT / "android/release-signing.sha256").read_text(encoding="utf-8"))


@pytest.mark.skipif(POWERSHELL is None, reason="exercises the PowerShell build entry")
def test_android_codegen_resets_ignored_packaging_inputs_before_cargo(tmp_path):
    scripts = tmp_path / "tool"
    scripts.mkdir()
    build = scripts / "build_android_rust.ps1"
    shutil.copyfile(ROOT / "tool" / build.name, build)
    android = tmp_path / "android"
    inputs = [
        android / "app/src/main/jniLibs/arm64-v8a/fixture.so",
        android / "app/src/main/java/dev/wikiagent/mobile/generated/Fixture.kt",
        android / "tauri.settings.gradle",
        android / "app/tauri.build.gradle.kts",
        android / "app/proguard-tauri.pro",
    ]
    for path in inputs:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("previous output", encoding="utf-8")
    tracked = android / "app/src/main/java/dev/wikiagent/mobile/MainActivity.java"
    tracked.write_text("tracked source", encoding="utf-8")
    sdk = tmp_path / "sdk"
    (sdk / "ndk/27.2.12479018").mkdir(parents=True)
    check = r"""
    function cargo {
        if ($args[0] -eq 'clean') {
            $arguments = $args
            if ('wry', 'tauri', 'wiki-agent-mobile' | Where-Object { $_ -notin $arguments }) {
                throw 'Build scripts are not reset'
            }
            $global:LASTEXITCODE = 0
            return
        }
        if ($args[0] -ne 'build') { throw 'Unexpected cargo command' }
        Write-Output 'Reached the fresh Cargo build'
        exit 0
    }
    & './tool/build_android_rust.ps1'
    exit $LASTEXITCODE
    """
    run = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", check], cwd=tmp_path,
                         env={**os.environ, "ANDROID_HOME": str(sdk)}, capture_output=True, text=True, errors="replace", timeout=30)
    assert run.returncode == 0 and "Reached the fresh Cargo build" in run.stdout, run.stderr
    assert all(not path.exists() for path in inputs)
    assert list(inputs[1].parent.iterdir()) == []
    assert tracked.read_text(encoding="utf-8") == "tracked source"
