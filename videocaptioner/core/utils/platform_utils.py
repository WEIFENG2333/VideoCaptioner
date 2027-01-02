"""
跨平台工具函数
"""

import importlib.util
import logging
import os
import platform
import subprocess

from videocaptioner.core.entities import TranscribeModelEnum

logger = logging.getLogger(__name__)


def open_folder(path):
    """
    跨平台打开文件夹

    Args:
        path: 要打开的文件夹路径
    """
    system = platform.system()

    if system == "Windows":
        if hasattr(os, "startfile"):
            getattr(os, "startfile")(path)
        else:
            subprocess.Popen(["explorer", path])
    elif system == "Darwin":  # macOS
        subprocess.Popen(["open", path])
    elif system == "Linux":
        subprocess.Popen(["xdg-open", path])
    else:
        # 其他系统，尝试使用默认方式
        try:
            subprocess.Popen(["xdg-open", path])
        except (OSError, subprocess.SubprocessError):
            logger.warning(f"Cannot open folder on current system: {path}")


def reveal_in_explorer(file_path):
    """跨平台在文件管理器中显示并选中文件"""
    system = platform.system()
    try:
        if system == "Windows":
            subprocess.Popen(["explorer", "/select,", os.path.normpath(file_path)])
        elif system == "Darwin":
            subprocess.Popen(["open", "-R", file_path])
        else:
            # Linux 没有统一的选中文件方式，打开父文件夹
            subprocess.Popen(["xdg-open", os.path.dirname(file_path)])
    except (OSError, subprocess.SubprocessError):
        logger.warning(f"can not reveal in explorer: {file_path}")


def open_file(path):
    """
    跨平台打开文件

    Args:
        path: 要打开的文件路径
    """
    system = platform.system()

    if system == "Windows":
        if hasattr(os, "startfile"):
            getattr(os, "startfile")(path)
        else:
            subprocess.Popen(["cmd", "/c", "start", "", path])
    elif system == "Darwin":  # macOS
        subprocess.Popen(["open", path])
    elif system == "Linux":
        subprocess.Popen(["xdg-open", path])
    else:
        # 其他系统，尝试使用默认方式
        try:
            subprocess.Popen(["xdg-open", path])
        except (OSError, subprocess.SubprocessError):
            logger.warning(f"Cannot open file on current system: {path}")


def is_macos() -> bool:
    """
    检测是否为 macOS 系统

    Returns:
        bool: 如果是 macOS 返回 True，否则返回 False
    """
    return platform.system() == "Darwin"


SENSEVOICE_RUNTIME_DEPENDENCIES = ("funasr", "torch", "torchaudio")


def missing_sensevoice_dependencies() -> list[str]:
    """无需导入大型运行库，检查本地 SenseVoice 的可选依赖。"""
    return [
        name
        for name in SENSEVOICE_RUNTIME_DEPENDENCIES
        if importlib.util.find_spec(name) is None
    ]


def is_model_available(model: TranscribeModelEnum) -> bool:
    """检查当前平台和运行环境是否支持指定的转录模型。"""
    if model == TranscribeModelEnum.FASTER_WHISPER:
        return not is_macos()
    if model == TranscribeModelEnum.SENSEVOICE:
        return not missing_sensevoice_dependencies()
    return True


def get_available_transcribe_models() -> list[TranscribeModelEnum]:
    """获取当前平台可用的转录模型列表。"""
    return [model for model in TranscribeModelEnum if is_model_available(model)]
