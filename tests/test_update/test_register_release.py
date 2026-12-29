from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path

_SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "register_release.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("register_release", _SCRIPT_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_platform_key_filters_updatable_zips_only():
    mod = _load_script()
    assert mod._platform_key("VideoCaptioner-2.0.0-windows-x64.zip") == "windows-x64"
    assert mod._platform_key("VideoCaptioner-2.0.0-macos-arm64-app.zip") == "macos-arm64"
    assert mod._platform_key("VideoCaptioner-2.0.0-macos-x64-app.zip") == "macos-x64"
    # Bare macOS onedir zip & installers must be excluded from auto-update.
    assert mod._platform_key("VideoCaptioner-2.0.0-macos-arm64.zip") is None
    assert mod._platform_key("VideoCaptioner-2.0.0-windows-x64-setup.exe") is None
    assert mod._platform_key("VideoCaptioner-2.0.0-macos-arm64.dmg") is None


def test_build_platforms_and_format_ts_snippet(tmp_path: Path):
    mod = _load_script()
    win_zip = tmp_path / "VideoCaptioner-2.0.0-windows-x64.zip"
    mac_zip = tmp_path / "VideoCaptioner-2.0.0-macos-arm64-app.zip"
    ignored_zip = tmp_path / "VideoCaptioner-2.0.0-macos-arm64.zip"

    win_bytes = b"win-zip-content"
    mac_bytes = b"mac-app-zip-content"
    win_zip.write_bytes(win_bytes)
    mac_zip.write_bytes(mac_bytes)
    ignored_zip.write_bytes(b"ignored")

    platforms = mod.build_platforms(tmp_path, "WEIFENG2333/VideoCaptioner", "v2.0.0")
    assert set(platforms.keys()) == {"windows-x64", "macos-arm64"}
    assert platforms["windows-x64"]["sha256"] == hashlib.sha256(win_bytes).hexdigest()
    assert platforms["windows-x64"]["size"] == len(win_bytes)
    assert (
        platforms["macos-arm64"]["url"]
        == "https://github.com/WEIFENG2333/VideoCaptioner/releases/download/v2.0.0/VideoCaptioner-2.0.0-macos-arm64-app.zip"
    )

    snippet = mod.format_release_snippet("2.0.0", "2.0 正式版", platforms, rollout_percent=20)
    assert 'version: "2.0.0",' in snippet
    assert 'notes: "2.0 正式版",' in snippet
    assert "enabled: true," in snippet
    assert "rolloutPercent: 20," in snippet
    assert '"windows-x64": {' in snippet
    assert '"macos-arm64": {' in snippet
