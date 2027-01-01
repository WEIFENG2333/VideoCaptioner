#!/usr/bin/env python3
"""Build a desktop bundle for the current platform with PyInstaller."""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass

ROOT = Path(__file__).resolve().parent.parent
SPEC_FILE = ROOT / "VideoCaptioner.spec"
BUILD_DIR = ROOT / "build"
DIST_DIR = ROOT / "dist"
ARTIFACT_DIR = ROOT / "artifacts"
RUNTIME_DIR = BUILD_DIR / "desktop-runtime"


def _run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    print("+ " + " ".join(cmd))
    return subprocess.run(cmd, cwd=str(ROOT), check=True, **kwargs)


def _version() -> str:
    try:
        import importlib.metadata

        return importlib.metadata.version("videocaptioner").lstrip("v")
    except Exception:
        pass
    try:
        result = subprocess.run(
            [sys.executable, "-m", "hatchling", "version"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout.strip().lstrip("v")
    except Exception:
        result = subprocess.run(
            ["git", "describe", "--tags", "--always"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip().lstrip("v")
    return "0.0.0-dev"


def ensure_version_file(version: str) -> None:
    version_file = ROOT / "videocaptioner" / "_version.py"
    if version_file.exists():
        return
    version_file.write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    print(f"Generated {version_file.relative_to(ROOT)} ({version})")


def clean() -> None:
    for path in [BUILD_DIR, DIST_DIR, ARTIFACT_DIR]:
        if path.exists():
            print(f"Removing {path.relative_to(ROOT)}")
            shutil.rmtree(path)


def prepare_ffmpeg() -> None:
    """Download the current platform's static ffmpeg into runtime resources.

    全应用只依赖 ffmpeg 一个二进制：媒体探测走 ``ffmpeg -i``
    （core/utils/media_info.py），音频解码走 ffmpeg 管道
    （core/utils/audio_io.py），ffprobe 不随包。
    """
    try:
        from static_ffmpeg.run import (
            get_or_fetch_platform_executables_else_raise,
            get_platform_key,
        )
    except ImportError as exc:
        raise RuntimeError(
            "static-ffmpeg is required for desktop builds. "
            "Run with: uv run --with pyinstaller --with static-ffmpeg python scripts/build_desktop.py"
        ) from exc

    runtime_bin = RUNTIME_DIR / "resource" / "bin"
    runtime_bin.mkdir(parents=True, exist_ok=True)
    cache_dir = BUILD_DIR / "static-ffmpeg" / get_platform_key()
    ffmpeg, _ffprobe = get_or_fetch_platform_executables_else_raise(download_dir=str(cache_dir))
    for src in [Path(ffmpeg)]:
        dst = runtime_bin / src.name
        if dst.exists():
            dst.chmod(dst.stat().st_mode | stat.S_IWUSR)
        shutil.copy2(src, dst)
        if platform.system() != "Windows":
            mode = dst.stat().st_mode
            dst.chmod(mode | stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        print(f"Bundled {dst.relative_to(ROOT)}")


def prepare_whisper_cpp() -> None:
    """Bundle the official whisper.cpp CPU build into runtime resources (Windows only).

    本地转录开箱即用：桌面包自带 whisper-cli（BLAS CPU 版，~20MB），用户装好
    模型即可转录；GPU 版仍走应用内「管理模型」一键下载。固定 tag + sha256 可复现。
    """
    if platform.system() != "Windows":
        return
    import hashlib
    import io
    import urllib.request
    import zipfile

    url = (
        "https://github.com/ggml-org/whisper.cpp/releases/download/"
        "v1.9.1/whisper-blas-bin-x64.zip"
    )
    sha256 = "3c319eab3e87f85883e1ff3d14426c0a1986c661c5eb5985e8af431ed9c4f71f"
    runtime_bin = RUNTIME_DIR / "resource" / "bin"
    runtime_bin.mkdir(parents=True, exist_ok=True)
    if (runtime_bin / "whisper-cli.exe").exists():
        print("whisper-cli.exe already prepared")
        return

    cache = BUILD_DIR / "whisper-cpp" / Path(url).name
    if not cache.exists():
        cache.parent.mkdir(parents=True, exist_ok=True)
        print(f"Downloading {url}")
        with urllib.request.urlopen(url, timeout=300) as resp:
            data = resp.read()
        cache.write_bytes(data)
    digest = hashlib.sha256(cache.read_bytes()).hexdigest()
    if digest != sha256:
        cache.unlink(missing_ok=True)
        raise RuntimeError(f"whisper.cpp checksum mismatch: {digest}")

    wanted_exe = "whisper-cli.exe"
    with zipfile.ZipFile(io.BytesIO(cache.read_bytes())) as zf:
        for info in zf.infolist():
            base = Path(info.filename).name
            if base == wanted_exe or (base.endswith(".dll") and base != "SDL2.dll"):
                (runtime_bin / base).write_bytes(zf.read(info))
    print(f"Bundled whisper-cli.exe into {runtime_bin.relative_to(ROOT)}")


def prepare_7zip() -> None:
    """Bundle 7-Zip CLI (7z.exe + 7z.dll) into runtime resources on Windows.

    Faster-Whisper-XXL 官方 Windows .7z 包使用 BCJ2 压缩过滤器，纯 Python 的
    py7zr 不支持；把 7z.exe + 7z.dll（~1.6MB）随 Windows 桌面包打入 resource/bin，
    确保全版本 Windows 用户一键下载 GPU 运行程序都能稳定解压。
    """
    if platform.system() != "Windows":
        return
    runtime_bin = RUNTIME_DIR / "resource" / "bin"
    runtime_bin.mkdir(parents=True, exist_ok=True)
    if (runtime_bin / "7z.exe").exists():
        print("7z.exe already prepared")
        return

    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "7-Zip" / "7z.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "7-Zip" / "7z.exe",
    ]
    for name in ("7z", "7za"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))

    src = next((c for c in candidates if c.is_file()), None)
    if src is None:
        print("WARNING: 7z.exe not found; BCJ2 .7z extraction will rely on system tar.exe / 7-Zip")
        return

    copied = [src]
    dll = src.parent / "7z.dll"
    if src.name.lower() == "7z.exe" and dll.is_file():
        copied.append(dll)
    for item in copied:
        dst = runtime_bin / item.name
        if dst.exists():
            dst.chmod(dst.stat().st_mode | stat.S_IWUSR)
        shutil.copy2(item, dst)
        print(f"Bundled {dst.relative_to(ROOT)}")


def prepare_macsysaudio() -> None:
    """Build the macOS system-audio helper (ScreenCaptureKit) into runtime resources.

    macOS only, ~91KB static Swift binary — small + unchanging, so it ships INSIDE the
    bundle (no download step, no signing needed: an unsigned helper still works, the user
    just grants「屏幕录制」once and the grant persists for a never-updated app).

    Same staging pattern as ffmpeg: build → copy into RUNTIME_DIR/resource/bin with +x;
    PyInstaller's onedir COLLECT preserves the mode bit, so find_macsysaudio_binary finds
    an executable at BUNDLED_BIN_PATH (else os.access(X_OK) fails and 「系统声音」 hides).

    Best-effort: without the Swift toolchain (Xcode CLT) it warns and continues — the app
    still runs, system audio capture is just unavailable. Needs native/macsysaudio/ in the
    repo (git-tracked) for the build.sh source to exist on a fresh checkout.
    """
    if platform.system() != "Darwin":
        return
    runtime_bin = RUNTIME_DIR / "resource" / "bin"
    runtime_bin.mkdir(parents=True, exist_ok=True)
    build_sh = ROOT / "native" / "macsysaudio" / "build.sh"
    src = ROOT / "resource" / "bin" / "macsysaudio"
    try:
        if build_sh.exists():
            _run(["bash", str(build_sh)])
    except Exception as exc:
        print(f"WARNING: macsysaudio build failed ({exc}); system audio will be unavailable")
    if not src.exists():
        print("WARNING: macsysaudio binary not found (native/macsysaudio not built); "
              "system audio capture will be unavailable in this build")
        return
    dst = runtime_bin / "macsysaudio"
    if dst.exists():
        dst.chmod(dst.stat().st_mode | stat.S_IWUSR)
    shutil.copy2(src, dst)
    dst.chmod(dst.stat().st_mode | stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(f"Bundled {dst.relative_to(ROOT)}")


def build_pyinstaller() -> None:
    env = os.environ.copy()
    env["VIDEOCAPTIONER_DESKTOP_RUNTIME_DIR"] = str(RUNTIME_DIR)
    _run([
        sys.executable,
        "-m",
        "PyInstaller",
        str(SPEC_FILE),
        "--noconfirm",
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(BUILD_DIR / "pyinstaller"),
    ], env=env)


def _platform_tag() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower().replace("amd64", "x64").replace("x86_64", "x64")
    if system == "darwin":
        system = "macos"
    return f"{system}-{machine}"


def _archive_dir(source: Path, archive: Path) -> None:
    archive.parent.mkdir(parents=True, exist_ok=True)
    if archive.exists():
        archive.unlink()
    if platform.system() == "Darwin":
        # macOS 必须用 ditto：zipfile 会把符号链接拍平成普通文件、丢掉可执行位，解压出的
        # .app（Python/Qt framework 的 Versions/Current 软链 + 主程序 +x）将无法启动。
        # ditto 保留软链/权限/代码签名，且产物是标准 zip。客户端 _extract 对应也用 ditto。
        _run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(source), str(archive)])
    else:
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for file in sorted(source.rglob("*")):
                if file.is_file():
                    zf.write(file, file.relative_to(source.parent))
    print(f"Created {archive.relative_to(ROOT)}")


_WINDOWS_WHISPER_RUNTIME_DLLS = (
    "vcomp140.dll",
    "msvcp140.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
)


def stage_windows_runtime_dlls() -> None:
    """Copy VC++ runtime DLLs alongside bundled Windows CLI binaries.

    PyInstaller collects VC++/OpenMP DLLs into ``_internal/``, while
    ``whisper-cli.exe`` and ``ggml-*.dll`` live under ``_internal/resource/bin/``.
    Without the DLLs in the executable's own directory, launching ``whisper-cli``
    fails on clean Windows machines with ``0xC0000135`` (STATUS_DLL_NOT_FOUND).
    """
    if platform.system() != "Windows":
        return
    internal = DIST_DIR / "VideoCaptioner" / "_internal"
    bin_dir = internal / "resource" / "bin"
    if not internal.is_dir() or not bin_dir.is_dir():
        return
    lookup = {p.name.lower(): p for p in internal.iterdir() if p.is_file()}
    system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    copied = []
    for dll_name in _WINDOWS_WHISPER_RUNTIME_DLLS:
        src = lookup.get(dll_name)
        if src is None and system32.is_dir():
            candidate = system32 / dll_name
            if candidate.is_file():
                src = candidate
        if src is None:
            continue
        dst = bin_dir / src.name
        if not dst.exists():
            shutil.copy2(src, dst)
            copied.append(src.name)
    if copied:
        print(f"Staged VC++ runtime DLLs into resource/bin: {', '.join(copied)}")


def verify_bundle() -> None:
    bundle = DIST_DIR / "VideoCaptioner"
    if platform.system() == "Windows":
        exe = bundle / "VideoCaptioner.exe"
    else:
        exe = bundle / "VideoCaptioner"
    if not exe.exists():
        raise RuntimeError(f"Executable not found: {exe}")

    data_root = bundle / "_internal"
    required = [
        data_root / "resource" / "assets" / "logo.png",
        data_root / "resource" / "fonts" / "NotoSansSC-Regular.ttf",
        data_root / "resource" / "subtitle_styles" / "ass" / "default.json",
        data_root / "resource" / "bin" / ("ffmpeg.exe" if platform.system() == "Windows" else "ffmpeg"),
    ]
    missing = [str(path.relative_to(ROOT)) for path in required if not path.exists()]
    if missing:
        raise RuntimeError("Missing bundled resources:\n  - " + "\n  - ".join(missing))
    if platform.system() == "Windows":
        seven_zip = data_root / "resource" / "bin" / "7z.exe"
        seven_za = data_root / "resource" / "bin" / "7za.exe"
        has_7z = seven_zip.exists() or seven_za.exists()
        print(f"  7z (BCJ2 .7z extractor): {'present' if has_7z else 'MISSING'}")
        if not has_7z and os.environ.get("CI") == "true":
            raise RuntimeError("Missing bundled 7z.exe in Windows CI desktop build")
        bin_dir = data_root / "resource" / "bin"
        whisper_cli = bin_dir / "whisper-cli.exe"
        if not whisper_cli.exists():
            raise RuntimeError(f"Missing bundled whisper-cli.exe: {whisper_cli}")
        # Explicitly verify app-local VC++/OpenMP DLLs so clean machines don't rely on System32.
        present_dlls = {p.name.lower() for p in bin_dir.iterdir() if p.is_file()}
        missing_dlls = [
            dll for dll in _WINDOWS_WHISPER_RUNTIME_DLLS if dll not in present_dlls
        ]
        if missing_dlls:
            raise RuntimeError(
                "Missing app-local VC++ runtime DLLs alongside whisper-cli.exe: "
                + ", ".join(missing_dlls)
            )
        check_env = os.environ.copy()
        check_env["PATH"] = str(bin_dir)
        probe = subprocess.run(
            [str(whisper_cli), "--help"],
            cwd=str(bin_dir),
            env=check_env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if probe.returncode != 0:
            raise RuntimeError(
                f"Bundled whisper-cli.exe failed self-check (code={probe.returncode}): "
                f"{probe.stderr.strip()[:300]}"
            )
        print("  whisper-cli.exe self-check: OK")
    if platform.system() == "Darwin":
        # 软检查（不阻断构建）：缺它只是「系统声音」不可用，不是整包坏了。
        helper = data_root / "resource" / "bin" / "macsysaudio"
        print(f"  macsysaudio (系统声音): {'present' if helper.exists() else 'MISSING — system audio disabled'}")
    print(f"Verified desktop bundle: {bundle.relative_to(ROOT)}")


def archive(version: str) -> None:
    bundle = DIST_DIR / "VideoCaptioner"
    tag = _platform_tag()
    _archive_dir(bundle, ARTIFACT_DIR / f"VideoCaptioner-{version}-{tag}.zip")
    app = DIST_DIR / "VideoCaptioner.app"
    if app.exists():
        # ad-hoc 签名后再打包：更新负载（app-zip）与 dmg 走同一签名姿态，规避 Apple Silicon
        # 「已损坏」硬拦截。无 Apple 证书，ad-hoc 不消除 Gatekeeper 首启提示（需公证）。
        if subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(app)]).returncode != 0:
            print("⚠ ad-hoc codesign 失败（不阻断打包）")
        _archive_dir(app, ARTIFACT_DIR / f"VideoCaptioner-{version}-{tag}-app.zip")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clean", action="store_true", help="Remove build/dist/artifacts first")
    parser.add_argument("--no-archive", action="store_true", help="Build and verify without creating zip archives")
    args = parser.parse_args()

    version = _version()
    if args.clean:
        clean()
    ensure_version_file(version)
    prepare_ffmpeg()
    prepare_whisper_cpp()
    prepare_7zip()
    prepare_macsysaudio()
    build_pyinstaller()
    stage_windows_runtime_dlls()
    verify_bundle()
    if not args.no_archive:
        archive(version)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
