"""
vpngate_client.tun_manager — 连接模式生命周期管理器 (v3.3 内核方案)

连接引擎已全量迁移到 mihomo 内核用户态 OpenVPN (vpngate_client.mihomo_engine):
  - 不再使用 openvpn.exe / TAP-Windows6 / tapctl / 系统路由劫持;
  - 不再需要管理员权限 (旧 redirect-gateway 路由方案已废弃);
  - 本模块保留为兼容外壳: start_global/stop_global 直通 core.connect_node/
    core.disconnect (内核隧道), 状态语义不变。
"""

import sys

from .logging_util import get_logger
from .texts import t

logger = get_logger("tun_manager")

IS_WINDOWS = sys.platform == "win32"


class TunManager:
    """连接生命周期兼容外壳 (内核隧道)"""

    def __init__(self, core, config_dir=None):
        self.core = core
        self.mode = "off"            # off | tun | system
        self._global_node = None

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def start_global(self, node, log_callback=None, status_callback=None,
                     require_admin: bool = False, use_relay: bool = None,
                     global_mode: bool = True) -> bool:
        """启动内核隧道 (mihomo 用户态 OpenVPN, 无需管理员/无系统路由改动)。

        require_admin 参数仅为签名兼容保留, 已无效果 (内核方案零提权)。
        """
        if self.mode != "off":
            if log_callback:
                log_callback(t("tun.log.already_running"))
            self.stop_global(log_callback=log_callback)

        if status_callback:
            status_callback("connecting", t("tun.status.starting"))

        success = self.core.connect_node(
            node, log_callback=log_callback, status_callback=status_callback,
            use_relay=use_relay, global_mode=global_mode,
        )
        if success:
            self._global_node = node
            self.mode = "tun" if global_mode else "system"
        return success

    def stop_global(self, log_callback=None, status_callback=None):
        """断开隧道"""
        self.core.disconnect(log_callback=log_callback, status_callback=status_callback)
        self._global_node = None
        self.mode = "off"

    @property
    def global_node(self):
        return self._global_node
