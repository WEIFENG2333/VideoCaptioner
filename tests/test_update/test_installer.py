"""更新安装器：原子备份+回滚 helper 脚本生成 / 解压 / 安装根定位 / 自更新可行性。"""

import zipfile

import pytest

from videocaptioner.core.download.downloader import gh_mirror_urls
from videocaptioner.core.update import installer


def test_install_root_none_when_not_frozen(monkeypatch):
    monkeypatch.setattr(installer, "is_frozen", lambda: False)
    assert installer.install_root() is None


def test_can_self_update_false_when_not_frozen(monkeypatch):
    monkeypatch.setattr(installer, "is_frozen", lambda: False)
    assert installer.can_self_update() is False


def test_apply_update_raises_when_not_frozen(monkeypatch, tmp_path):
    monkeypatch.setattr(installer, "install_root", lambda: None)
    zip_path = tmp_path / "x.zip"
    zip_path.write_bytes(b"")
    with pytest.raises(RuntimeError):
        installer.apply_update(zip_path)


def test_choose_staging_dir_prefers_target_parent_when_writable(tmp_path):
    app_parent = tmp_path / "apps"
    app_parent.mkdir()
    target = app_parent / "VideoCaptioner"
    zip_path = tmp_path / "cache" / "VideoCaptioner-2.0.0.zip"
    staging = installer._choose_staging_dir(target, zip_path, 42)
    assert staging.parent == app_parent
    assert staging.name == ".vc-update-staging-42"


def test_win_helper_waits_for_pid_backups_and_rolls_back_on_failure(tmp_path):
    new_dir = tmp_path / "staging" / "VideoCaptioner"
    target = tmp_path / "app" / "VideoCaptioner"
    backup = f"{target}{installer.BACKUP_SUFFIX}"
    script = installer._win_helper(new_dir, target, 4321, staging=tmp_path / "staging")

    assert "PID eq 4321" in script  # 等本进程退出
    # 先原子改名备份（而非先 rmdir 删旧版），并有文件锁重试和失败回滚分支
    assert f'move "{target}" "{backup}"' in script
    assert f'move "{new_dir}" "{target}"' in script
    assert ":rollback" in script
    assert f'move "{backup}" "{target}"' in script
    # 仅在 swap 成功后删备份
    assert f'rmdir /s /q "{backup}"' in script
    assert "VideoCaptioner.exe" in script  # 重启
    assert "del " in script  # 自删除
    # Inno 安装副本的卸载器要从备份目录保留到新目录
    assert "unins000" in script
    assert f'if exist "{backup}\\unins000.exe"' in script


def test_unix_helper_mac_backups_rolls_back_clears_quarantine_and_reopens(tmp_path):
    new_app = tmp_path / "staging" / "VideoCaptioner.app"
    target = tmp_path / "Applications" / "VideoCaptioner.app"
    backup = f"{target}{installer.BACKUP_SUFFIX}"
    script = installer._unix_helper(
        new_app, target, 99, is_mac=True, staging=tmp_path / "staging"
    )
    assert "kill -0 99" in script  # 等本进程退出
    assert f'if mv "{target}" "{backup}"; then' in script
    assert f'if mv "{new_app}" "{target}"; then' in script
    assert f'mv "{backup}" "{target}" || true' in script  # 失败立刻回滚
    assert f'rm -rf "{backup}"' in script
    assert "xattr -dr com.apple.quarantine" in script  # 清隔离属性
    assert f'open "{target}"' in script  # 重启


def test_unix_helper_linux_no_quarantine(tmp_path):
    new_dir = tmp_path / "new" / "VideoCaptioner"
    target = tmp_path / "opt" / "VideoCaptioner"
    script = installer._unix_helper(new_dir, target, 7, is_mac=False)
    assert "xattr" not in script
    assert f'"{target}/VideoCaptioner"' in script  # 直接启动可执行文件


def test_extract_finds_named_top_level(tmp_path, monkeypatch):
    monkeypatch.setattr(installer.platform, "system", lambda: "Windows")
    src = tmp_path / "VideoCaptioner.zip"
    with zipfile.ZipFile(src, "w") as zf:
        zf.writestr("VideoCaptioner/VideoCaptioner.exe", "binary")
        zf.writestr("VideoCaptioner/resource/x.txt", "data")
    out = installer._extract(src, tmp_path / "staging")
    assert out.name == "VideoCaptioner"
    assert (out / "VideoCaptioner.exe").exists()


def test_extract_falls_back_to_single_top_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(installer.platform, "system", lambda: "Linux")
    src = tmp_path / "pkg.zip"
    with zipfile.ZipFile(src, "w") as zf:
        zf.writestr("Renamed/Contents/x", "binary")
    out = installer._extract(src, tmp_path / "staging")
    assert out.name == "Renamed"


def test_extract_uses_ditto_on_macos(tmp_path, monkeypatch):
    """macOS 走 ditto（保留 .app 软链/可执行位）；用 stub 验证分发，不依赖真 ditto。"""
    monkeypatch.setattr(installer.platform, "system", lambda: "Darwin")
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        (tmp_path / "staging" / "VideoCaptioner.app").mkdir(parents=True, exist_ok=True)
        import subprocess as _sp

        return _sp.CompletedProcess(cmd, 0)

    monkeypatch.setattr(installer.subprocess, "run", fake_run)
    out = installer._extract(tmp_path / "x.zip", tmp_path / "staging")
    assert calls and calls[0][:3] == ["ditto", "-x", "-k"]
    assert out.name == "VideoCaptioner.app"


def test_download_update_passes_sha256(monkeypatch, tmp_path):
    from videocaptioner.core.update.client import UpdateInfo

    captured = {}

    def fake_download_file(urls, dest, *, sha256=None, on_progress=None, should_cancel=None):
        captured["urls"] = list(urls)
        captured["sha256"] = sha256
        dest.write_bytes(b"x")
        return dest

    monkeypatch.setattr(installer, "download_file", fake_download_file)
    info = UpdateInfo(
        version="3.0.0",
        notes="",
        url="https://github.com/x/y.zip",
        sha256="deadbeef",
        size=1,
    )
    out = installer.download_update(info, tmp_path)
    assert out.name == "VideoCaptioner-3.0.0.zip"
    assert captured["sha256"] == "deadbeef"
    assert tuple(captured["urls"]) == gh_mirror_urls("https://github.com/x/y.zip")
    assert captured["urls"][-1] == "https://github.com/x/y.zip"


def test_win_helper_leaves_target_cwd_and_logs_swap_errors(tmp_path):
    new_dir = tmp_path / "staging" / "VideoCaptioner"
    target = tmp_path / "app" / "VideoCaptioner"
    error_log = tmp_path / "cache" / installer.UPDATE_ERROR_FILENAME
    script = installer._win_helper(
        new_dir, target, 4321, staging=tmp_path / "staging", error_log=error_log
    )
    # 必须先切出安装目录，防止 cmd 自身占用 target 目录句柄导致 move 必败形成循环更新
    assert 'cd /d "%TEMP%"' in script
    assert f'start "" /D "{target}" "{target / "VideoCaptioner.exe"}"' in script
    assert f'echo swap_failed:target_locked_or_permission_denied > "{error_log}"' in script
    assert f'echo swap_failed:move_new_dir_failed_rolled_back > "{error_log}"' in script


def test_apply_update_windows_uses_cache_cwd_and_helper_name(tmp_path, monkeypatch):
    app_parent = tmp_path / "apps"
    target = app_parent / "VideoCaptioner"
    target.mkdir(parents=True)
    cache_dir = tmp_path / "user with spaces" / "update"
    cache_dir.mkdir(parents=True)
    zip_path = cache_dir / "VideoCaptioner-2.0.5.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("VideoCaptioner/VideoCaptioner.exe", "new-binary")

    launched = {}

    def fake_popen(cmd, **kwargs):
        launched["cmd"] = cmd
        launched["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(installer, "install_root", lambda: target)
    monkeypatch.setattr(installer.platform, "system", lambda: "Windows")
    monkeypatch.setattr(installer.subprocess, "Popen", fake_popen)

    installer.apply_update(zip_path)

    assert launched["cmd"][:2] == ["cmd", "/c"]
    assert launched["cmd"][2].startswith("apply_update_") and launched["cmd"][2].endswith(".cmd")
    assert launched["kwargs"]["cwd"] == str(cache_dir)
    assert (cache_dir / launched["cmd"][2]).is_file()


def test_is_dir_writable_and_can_self_update_reject_unwritable_parent(tmp_path, monkeypatch):
    app_parent = tmp_path / "apps"
    target = app_parent / "VideoCaptioner"
    target.mkdir(parents=True)
    monkeypatch.setattr(installer, "install_root", lambda: target)
    assert installer.can_self_update() is True

    monkeypatch.setattr(installer, "_is_dir_writable", lambda p: p != app_parent)
    assert installer.can_self_update() is False
