"""
vpngate_client — VPN Gate 住宅节点聚合客户端核心包

同时暴露 frozen (PyInstaller) 打包环境下的应用路径常量。
"""

from .core import DEFAULT_SUBSCRIPTION_URL, VpnGateClientCore  # noqa: F401
from .constants import (  # noqa: F401
    IS_FROZEN,
    APP_DIR,
    RESOURCE_DIR,
    DATA_DIR,
    CONFIG_FILE,
    LOG_DIR,
)

__all__ = [
    "DEFAULT_SUBSCRIPTION_URL",
    "VpnGateClientCore",
    "IS_FROZEN",
    "APP_DIR",
    "RESOURCE_DIR",
    "DATA_DIR",
    "CONFIG_FILE",
    "LOG_DIR",
]
