"""Source-level WebView policy guard; this does not replace an Android device test."""

from pathlib import Path
import json
import re


ROOT = Path(__file__).resolve().parents[1]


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
