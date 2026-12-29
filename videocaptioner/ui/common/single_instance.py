"""单实例保护（基于 Qt QLocalServer / QLocalSocket，跨 Windows Named Pipe 与 macOS/Linux Socket）。

避免用户重复双击桌面图标启动两个主进程，并发争抢 config.toml、diskcache SQLite 或录音设备。
检测到已有实例时发送 ACTIVATE 信号唤醒原窗口并安静退出；设置环境变量
``VIDEOCAPTIONER_ALLOW_MULTI_INSTANCE=1`` 可显式放行多开。
"""

from __future__ import annotations

import hashlib
import os

from PyQt5.QtCore import QObject, pyqtSignal
from PyQt5.QtNetwork import QLocalServer, QLocalSocket

_ACTIVATE_PAYLOAD = b"ACTIVATE\n"


def default_instance_key() -> str:
    """按当前用户隔离单实例名称，避免多用户共享主机互相冲突。"""
    user = os.environ.get("USER") or os.environ.get("USERNAME") or "default"
    digest = hashlib.sha256(f"videocaptioner-gui:{user}".encode("utf-8")).hexdigest()[:12]
    return f"videocaptioner-{digest}"


class SingleInstanceGuard(QObject):
    """GUI 单实例守护。主实例持有监听 socket，次实例唤醒主实例后返回 False。"""

    activated = pyqtSignal()

    def __init__(self, key: str = "", parent: QObject | None = None):
        super().__init__(parent)
        self._key = key or default_instance_key()
        self._server: QLocalServer | None = None

    @property
    def key(self) -> str:
        return self._key

    def try_acquire(self, timeout_ms: int = 250) -> bool:
        """尝试成为唯一主实例。已有存活实例时发送唤醒消息并返回 False。"""
        probe = QLocalSocket(self)
        probe.connectToServer(self._key)
        if probe.waitForConnected(timeout_ms):
            probe.write(_ACTIVATE_PAYLOAD)
            probe.flush()
            probe.waitForBytesWritten(timeout_ms)
            probe.disconnectFromServer()
            probe.deleteLater()
            return False
        probe.deleteLater()

        # 连接失败说明没有存活主实例；先清掉上次异常崩溃遗留的死 socket 文件。
        QLocalServer.removeServer(self._key)
        server = QLocalServer(self)
        server.newConnection.connect(self._on_connection)
        if not server.listen(self._key):
            # 极罕见权限/沙箱受限时宁可放行启动，也不阻断用户打开应用
            server.deleteLater()
            return True
        self._server = server
        return True

    def release(self) -> None:
        if self._server is None:
            return
        self._server.close()
        self._server.deleteLater()
        self._server = None
        QLocalServer.removeServer(self._key)

    def _on_connection(self) -> None:
        if self._server is None:
            return
        while self._server.hasPendingConnections():
            conn = self._server.nextPendingConnection()
            if conn is None:
                continue
            conn.waitForReadyRead(100)
            conn.readAll()
            conn.disconnectFromServer()
            conn.deleteLater()
            self.activated.emit()
