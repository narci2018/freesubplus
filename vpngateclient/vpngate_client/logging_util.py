"""
vpngate_client.logging_util — 轻量文件日志 (崩溃排查 / 运行审计)

frozen 打包后没有控制台, 所有异常都会静默丢失, 因此核心错误必须落盘。

设计原则: 日志失败绝不阻塞主流程 —— 导入本模块或调用 get_logger()
永远不会抛异常; 文件日志不可用时自动降级: 临时目录 -> 仅控制台。
"""

import logging
import tempfile
import traceback
from datetime import datetime
from pathlib import Path

from .constants import DATA_DIR

_configured = False
_active_log_dir = None  # Optional[Path], 供诊断展示实际日志位置


def _candidate_log_dirs():
    """日志目录候选: 数据目录 -> 临时目录"""
    dirs = [DATA_DIR / "logs"]
    try:
        dirs.append(Path(tempfile.gettempdir()) / "VPNGateClient_logs")
    except Exception:
        pass
    return dirs


def _setup() -> logging.Logger:
    global _configured, _active_log_dir
    logger = logging.getLogger("vpngate_client")
    if not _configured:
        logger.setLevel(logging.INFO)
        for d in _candidate_log_dirs():
            try:
                d.mkdir(parents=True, exist_ok=True)
                fh = logging.FileHandler(
                    d / f"client_{datetime.now().strftime('%Y%m%d')}.log",
                    encoding="utf-8",
                )
                fh.setFormatter(logging.Formatter(
                    "%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
                logger.addHandler(fh)
                _active_log_dir = d
                break
            except Exception:
                fh = None
                continue
        _configured = True
    return logger


def active_log_dir():
    """返回实际生效的日志目录 (未启用文件日志时返回 None)"""
    _setup()
    return _active_log_dir


def get_logger(name: str = "vpngate_client") -> logging.Logger:
    return _setup().getChild(name) if name != "vpngate_client" else _setup()


def log_exception(logger: logging.Logger, prefix: str = ""):
    logger.error("%s%s", prefix, traceback.format_exc())
