"""软件自动更新：调后端检查 → 后台下载（校验）→ 原子替换重启 → 升级感知与缓存清理。无 PyQt 依赖。"""

from videocaptioner.core.update.client import (
    Announcement,
    CheckResult,
    UpdateInfo,
    app_channel,
    check_update,
)
from videocaptioner.core.update.installer import (
    apply_update,
    can_self_update,
    download_update,
    install_root,
    is_frozen,
)
from videocaptioner.core.update.lifecycle import (
    VersionTransition,
    cleanup_update_cache,
    clear_pending_prev_version,
    consume_update_error,
    detect_version_transition,
    peek_pending_prev_version,
    record_pending_update,
)

__all__ = [
    "UpdateInfo",
    "Announcement",
    "CheckResult",
    "VersionTransition",
    "check_update",
    "app_channel",
    "download_update",
    "apply_update",
    "install_root",
    "can_self_update",
    "is_frozen",
    "record_pending_update",
    "detect_version_transition",
    "peek_pending_prev_version",
    "clear_pending_prev_version",
    "consume_update_error",
    "cleanup_update_cache",
]
