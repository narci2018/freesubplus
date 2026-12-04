"""
vpngate_client.gui — 现代化桌面界面 (CustomTkinter 6)

设计: 深空科技风 · Win11 质感 · 圆角卡片 · 三分类 Tab
业务逻辑与旧版一一对应, 仅重写 UI 层。
"""

import queue
import re
import ssl
import subprocess
import sys
import time
import threading

# 兼容 Windows 损坏证书库, 防止 SSLError: [ASN1: NOT_ENOUGH_DATA]
try:
    ssl.create_default_context()
except Exception:
    try:
        import certifi
        _orig_create_ctx = ssl.create_default_context
        def _safe_create_ctx(*args, **kwargs):
            if "cafile" not in kwargs:
                kwargs["cafile"] = certifi.where()
            return _orig_create_ctx(*args, **kwargs)
        ssl.create_default_context = _safe_create_ctx
        ssl._create_default_https_context = _safe_create_ctx
    except Exception:
        pass

from datetime import datetime
from typing import Optional, Dict, Any, List, Tuple, Callable

import tkinter as tk
from tkinter import ttk, messagebox
import customtkinter as ctk

from .core import VpnGateClientCore, LV_OVPN, LV_DEAD
from .constants import DEFAULT_SUBSCRIPTION_URL, DEFAULT_UPSTREAM_SUB_URL, IS_FROZEN
from .tun_manager import TunManager
from .win_proxy import (
    run_as_admin, set_system_proxy, clear_system_proxy, recover_stale_system_proxy,
    set_system_proxy_disabled,
)
from .fancy_table import FancyTable
from .texts import t
from .upstream_nodes import node_key
from .logging_util import get_logger

logger = get_logger("gui")

# CJK 字体回退链
if sys.platform == "win32":
    _FONT = "Microsoft YaHei UI"
    _MONO = "Consolas"
else:
    _FONT = "Helvetica"
    _MONO = "monospace"

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

ACCENT = "#22d3ee"        # 霓虹青 (主强调)
ACCENT_DIM = "#0e7490"
INDIGO = "#818cf8"        # 电感蓝紫 (次强调)
GREEN = "#34d399"
RED = "#f87171"
AMBER = "#fbbf24"
BG = "#05080f"            # 页面底色
CARD = "#0c1424"          # 卡片
SURFACE = "#111c30"       # 二级表面
INPUT_BG = "#091120"
BORDER = "#1c2a44"
TEXT = "#e8eef7"
DIM = "#8fa3bd"


class ScrollableRelayDropdown(ctk.CTkFrame):
    """现代化自定义中转节点下拉选择器 (彻底解决 Win32 Menu 无法滚轮滚动、卡死主界面的问题)
    
    核心特性:
      - 绝对杜绝 Win32 Menu 模态消息死锁与卡顿，永不造成主界面卡死
      - 原生支持鼠标滚轮平滑滚动 (<MouseWheel>)，即使 200+ 节点也极速丝滑
      - 悬浮面板正对在下拉框正下方展开，自带高科技深空暗黑边框
      - 顶部提供实时搜索过滤输入框 (可按名称、国家、IP 毫秒级即时过滤)
      - 清晰标注彩色延迟指示灯 (🟢 🟡 🟠 ⚫)、节点名称、延迟与下行测速
      - 单击任意行立即选中并收起面板
      - 点击空白处、按 Esc 键、再次点击下拉框均可自动收起
    """
    def __init__(self, master, width: int = 410, height: int = 30,
                 get_nodes_fn: Optional[Callable[[], List[Dict[str, Any]]]] = None,
                 on_select_fn: Optional[Callable[[str], None]] = None,
                 selected_key_fn: Optional[Callable[[], Optional[str]]] = None,
                 font_family: str = _FONT,
                 **kwargs):
        self._bg_color = kwargs.pop("fg_color", INPUT_BG)
        self._border_color = kwargs.pop("border_color", BORDER)
        self._hover_color = "#16243d"
        self._text_color = kwargs.pop("text_color", TEXT)
        self._font = (font_family, 12)

        super().__init__(master, width=width, height=height,
                         corner_radius=8, border_width=1,
                         fg_color=self._bg_color, border_color=self._border_color,
                         cursor="hand2", **kwargs)
        self.pack_propagate(False)

        self.get_nodes_fn = get_nodes_fn or (lambda: [])
        self.on_select_fn = on_select_fn
        self.selected_key_fn = selected_key_fn or (lambda: None)
        self.font_family = font_family

        self.lbl_text = ctk.CTkLabel(self, text="请选择中转节点...", anchor="w",
                                     font=self._font, text_color=self._text_color)
        self.lbl_text.pack(side="left", fill="x", expand=True, padx=(10, 4))

        self.lbl_arrow = ctk.CTkLabel(self, text="▼", font=(font_family, 10), text_color=DIM)
        self.lbl_arrow.pack(side="right", padx=(4, 10))

        for w in (self, self.lbl_text, self.lbl_arrow):
            w.bind("<Button-1>", lambda e: self.toggle_dropdown())
            w.bind("<Enter>", lambda e: self._on_enter())
            w.bind("<Leave>", lambda e: self._on_leave())

        self._popup: Optional[ctk.CTkToplevel] = None
        self._global_bind_id = None
        self._root_config_id = None

    def _on_enter(self):
        self.configure(fg_color=self._hover_color, border_color="#334155")

    def _on_leave(self):
        self.configure(fg_color=self._bg_color, border_color=self._border_color)

    def set(self, text: str):
        try:
            self.lbl_text.configure(text=text)
        except Exception:
            pass

    def get(self) -> str:
        try:
            return self.lbl_text.cget("text")
        except Exception:
            return ""

    def configure(self, **kwargs):
        if "values" in kwargs:
            kwargs.pop("values")  # 兼容 CTkComboBox.configure(values=...) 调用
        super().configure(**kwargs)

    def toggle_dropdown(self):
        if self._popup and self._popup.winfo_exists():
            self.close_dropdown()
        else:
            self.open_dropdown()

    def close_dropdown(self):
        try:
            root = self.winfo_toplevel()
            if self._global_bind_id:
                root.unbind("<Button-1>", self._global_bind_id)
                self._global_bind_id = None
            if self._root_config_id:
                root.unbind("<Configure>", self._root_config_id)
                self._root_config_id = None
        except Exception:
            pass
        if self._popup and self._popup.winfo_exists():
            try:
                self._popup.destroy()
            except Exception:
                pass
        self._popup = None
        try:
            self.lbl_arrow.configure(text="▼")
        except Exception:
            pass

    def open_dropdown(self):
        self.close_dropdown()
        try:
            self.lbl_arrow.configure(text="▲")
        except Exception:
            pass

        self.update_idletasks()
        rx = self.winfo_rootx()
        ry = self.winfo_rooty() + self.winfo_height() + 2
        w = max(540, self.winfo_width())
        h = 350

        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        if rx + w > screen_w - 10:
            rx = screen_w - w - 10
        if ry + h > screen_h - 40:
            ry = max(10, self.winfo_rooty() - h - 2)

        popup = ctk.CTkToplevel(self)
        popup.overrideredirect(True)
        popup.attributes("-topmost", True)
        popup.geometry(f"{w}x{h}+{rx}+{ry}")
        self._popup = popup

        outer = ctk.CTkFrame(popup, corner_radius=10, border_width=1,
                             border_color="#334155", fg_color=CARD)
        outer.pack(fill="both", expand=True)

        top_bar = ctk.CTkFrame(outer, fg_color="transparent", height=36)
        top_bar.pack(fill="x", padx=10, pady=(8, 4))

        search_var = tk.StringVar()
        search_entry = ctk.CTkEntry(top_bar, textvariable=search_var,
                                    placeholder_text="🔍 快速搜索中转节点名称、国家、IP...",
                                    height=28, corner_radius=6, font=(self.font_family, 11),
                                    fg_color=INPUT_BG, border_color=BORDER)
        search_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))

        lbl_count = ctk.CTkLabel(top_bar, text="", font=(self.font_family, 10), text_color=DIM)
        lbl_count.pack(side="left", padx=(0, 8))

        btn_close = ctk.CTkButton(top_bar, text="✕", width=26, height=26, corner_radius=6,
                                  fg_color=SURFACE, hover_color="#1c2a45",
                                  font=(self.font_family, 11), command=self.close_dropdown)
        btn_close.pack(side="right")

        tree_frame = ctk.CTkFrame(outer, fg_color="transparent")
        tree_frame.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        cols = ("name", "ping", "speed")
        tree = ttk.Treeview(tree_frame, columns=cols, show="headings",
                            selectmode="browse", style="Aura.Treeview")
        tree.heading("name", text="节点名称", anchor="w")
        tree.heading("ping", text="延迟", anchor="center")
        tree.heading("speed", text="实测速率", anchor="center")
        tree.column("name", width=w - 190, anchor="w")
        tree.column("ping", width=75, anchor="center")
        tree.column("speed", width=85, anchor="center")

        sb = ttk.Scrollbar(tree_frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        # 鼠标滚轮原生平滑滚动
        def _on_wheel(e):
            try:
                tree.yview_scroll(-int(e.delta / 60), "units")
            except Exception:
                pass
        tree.bind("<MouseWheel>", _on_wheel, add="+")
        outer.bind("<MouseWheel>", _on_wheel, add="+")

        nodes = self.get_nodes_fn()
        cur_key = self.selected_key_fn()

        def _populate(filter_kw: str = ""):
            tree.delete(*tree.get_children())
            kw = filter_kw.strip().lower()
            rendered = 0
            for n in nodes:
                name = n.get("name", "")
                addr = f"{n.get('address', '')}:{n.get('port', '')}"
                if kw and kw not in name.lower() and kw not in addr.lower():
                    continue
                rendered += 1
                ping = int(n.get("ping_ms", 9999))
                mbps = float(n.get("speed_mbps", 0) or 0)
                dot = "⚫" if ping >= 9999 else ("🟢" if ping <= 100 else ("🟡" if ping <= 300 else "🟠"))
                ping_txt = "超时" if ping >= 9999 else f"{ping}ms"
                speed_txt = f"{mbps:.1f} Mbps" if mbps > 0 else "--"

                k = node_key(n)
                tags = []
                if k == cur_key:
                    tags.append("connected_node")
                elif ping <= 100:
                    tags.append("fast")
                elif ping <= 300:
                    tags.append("medium")
                elif ping < 9999:
                    tags.append("slow")
                else:
                    tags.append("dead")

                tree.insert("", "end", iid=k, values=(f"{dot} {name}", ping_txt, speed_txt), tags=tuple(tags))
            lbl_count.configure(text=f"共 {rendered} / {len(nodes)} 个节点")

        search_var.trace_add("write", lambda *_: _populate(search_var.get()))
        _populate()

        def _on_select_item(event):
            try:
                if tree.identify_region(event.x, event.y) in ("cell", "tree"):
                    row_id = tree.identify_row(event.y)
                    if not row_id:
                        sel = tree.selection()
                        row_id = sel[0] if sel else None
                    if row_id:
                        values = tree.item(row_id, "values")
                        if values:
                            self.set(f"{values[0]} · {values[1]}")
                        self.close_dropdown()
                        if self.on_select_fn:
                            self.on_select_fn(row_id)
            except Exception:
                pass

        tree.bind("<ButtonRelease-1>", _on_select_item)
        tree.bind("<Return>", lambda e: _on_select_item(e))
        popup.bind("<Escape>", lambda _: self.close_dropdown())

        # 点击外部或按 Esc 自动关闭
        root = self.winfo_toplevel()
        def _check_outside(e):
            if not self._popup or not self._popup.winfo_exists():
                return
            px, py = self._popup.winfo_rootx(), self._popup.winfo_rooty()
            pw, ph = self._popup.winfo_width(), self._popup.winfo_height()
            if not (px <= e.x_root <= px + pw and py <= e.y_root <= py + ph):
                bx, by = self.winfo_rootx(), self.winfo_rooty()
                bw, bh = self.winfo_width(), self.winfo_height()
                if not (bx <= e.x_root <= bx + bw and by <= e.y_root <= by + bh):
                    self.close_dropdown()

        self._global_bind_id = root.bind("<Button-1>", _check_outside, add="+")
        self._root_config_id = root.bind("<Configure>", lambda e: self.close_dropdown() if e.widget == root else None, add="+")

        try:
            search_entry.focus_set()
        except Exception:
            pass


# ======================================================================
# 订阅列表纯逻辑 (无 Tk 依赖, 便于单测直接调用)
# ======================================================================
TAB_AVAILABLE = "✅ 可用 ({n})"
TAB_SUBSCRIBE = "📡 订阅列表 ({n})"
# 订阅暴露改由 mihomo 内核的 vless 入站承载 (30001..30016); 旧的
# SUB_SUB_PORT=18169 手搓 HTTP 订阅服务已废弃, 仅保留常量供历史配置读取。
SUB_VLESS_PORT_BASE = 30001
SUB_MAX_NODES = 16
SUB_SUB_PORT = 18169

# 中转订阅只有 name 文本, 没有结构化国家字段; 按名字判定地域优先级。
# 两字母缩写必须带边界, 否则 "ID" 会命中任意含 "id" 的普通单词。
_HK_SUB_RE = re.compile(
    r"香港|🇭🇰|Hong\s*Kong|深港|广港|沪港|京港|"
    r"(?:^|[\s\-_\[\]\(\)])HK(?:[\s\-_\[\]\(\)]|\d|$)", re.IGNORECASE)
_TW_SUB_RE = re.compile(
    r"台湾|🇹🇼|Taiwan|台北|台中|台南|新竹|"
    r"(?:^|[\s\-_\[\]\(\)])TW(?:[\s\-_\[\]\(\)]|\d|$)", re.IGNORECASE)
_APAC_SUB_RE = re.compile(
    r"日本|🇯🇵|Japan|韩国|🇰🇷|Korea|新加坡|🇸🇬|Singapore|马来西亚|🇲🇾|Malaysia|"
    r"泰国|🇹🇭|Thailand|越南|🇻🇳|Vietnam|菲律宾|🇵🇭|Philippines|印尼|🇮🇩|Indonesia|"
    r"印度|🇮🇳|India|澳大利亚|🇦🇺|Australia|澳门|🇲🇴|Macau|亚太|亚洲|Asia|Pacific|"
    r"(?:^|[\s\-_\[\]\(\)])(?:JP|KR|SG|MY|TH|VN|PH|ID|IN|AU)(?:[\s\-_\[\]\(\)]|\d|$)",
    re.IGNORECASE)


def sub_entry_key(node: Dict[str, Any]) -> str:
    """订阅条目去重键: ip:port (与 core/gui 节点 key 口径一致)。"""
    return f"{node.get('ip', '')}:{node.get('port', '')}"


def _sub_default_is_udp(node: Dict[str, Any]) -> bool:
    """UDP 判定以 ovpn_config 的 proto 指令为准 (与内核引擎同源, 不再依赖 bridge)。"""
    from .mihomo_engine import is_udp_node
    return is_udp_node(node)


def make_sub_entry(node: Dict[str, Any], now: Optional[float] = None) -> Dict[str, Any]:
    """把判活节点完整快照成订阅条目 (ovpn_config 必带, mihomo 内核直接消费)。"""
    entry = dict(node)
    entry["node_id"] = sub_entry_key(node)
    entry["added_at"] = float(now) if now is not None else time.time()
    return entry


def add_sub_entries(entries: List[Dict[str, Any]], nodes: List[Dict[str, Any]],
                    now: Optional[float] = None,
                    is_udp: Optional[Callable[[Dict[str, Any]], bool]] = None
                    ) -> Tuple[List[Dict[str, Any]], int, int]:
    """按 ip:port 去重加入订阅列表 (自动过滤 UDP 节点, 保证 100% 中转启动成功率)。

    返回 (新列表, 实际加入数, 被跳过的 UDP 节点数); 不修改入参。
    """
    from .mihomo_engine import is_tcp_node
    result = [dict(e) for e in (entries or []) if isinstance(e, dict)]
    seen = {sub_entry_key(e) for e in result}
    added = 0
    skipped_udp = 0
    for n in nodes or []:
        if not isinstance(n, dict):
            continue
        if not is_tcp_node(n):
            skipped_udp += 1
            continue
        k = sub_entry_key(n)
        if k in seen or k == ":":
            continue
        seen.add(k)
        result.append(make_sub_entry(n, now))
        added += 1
    return result, added, skipped_udp


def serialize_sub_config(entries: List[Dict[str, Any]],
                         relay_key: Optional[str],
                         relay_enabled: Optional[bool] = None) -> Dict[str, Any]:
    """生成持久化片段 (写入 core.config 的三个键)。

    `relay_enabled`: 订阅是否挂 SUBRELAY 中转。v3.4.6 起默认 True (用户指令:
    「暴露订阅默认开中转, 全部通过默认最优中转进行中转暴露」; `sub_relay_key`
    留空 = 自动优选 HK→TW→亚太, GUI 下拉可手选)。
    None 表示沿用既有持久化值 (不写键)。
    """
    out: Dict[str, Any] = {
        "subscription_nodes": [dict(e) for e in (entries or []) if isinstance(e, dict)],
        "sub_relay_key": str(relay_key) if relay_key else "",
    }
    if relay_enabled is not None:
        out["sub_relay_enabled"] = bool(relay_enabled)
    return out


def restore_sub_config(cfg: Optional[Dict[str, Any]]
                       ) -> Tuple[List[Dict[str, Any]], Optional[str], int, bool]:
    """从旧配置恢复订阅列表; 丢弃无效/重复条目。

    返回 (条目, 中转 key, 丢弃数, 中转是否启用)。
    `sub_relay_enabled` 缺省 True: 默认开启中转 (住宅IP大多必须中转, 直连不通)。
    """
    raw = (cfg or {}).get("subscription_nodes")
    entries: List[Dict[str, Any]] = []
    seen = set()
    dropped = 0
    for e in (raw if isinstance(raw, list) else []):
        if not isinstance(e, dict):
            dropped += 1
            continue
        k = sub_entry_key(e)
        if k == ":" or not e.get("ovpn_config") or k in seen:
            dropped += 1
            continue
        seen.add(k)
        item = dict(e)
        item.setdefault("node_id", k)
        item.setdefault("added_at", time.time())
        entries.append(item)
    relay_key = (cfg or {}).get("sub_relay_key") or None
    relay_enabled = bool((cfg or {}).get("sub_relay_enabled", True))
    return entries, relay_key, dropped, relay_enabled


def sub_relay_region_priority(node: Dict[str, Any],
                              selected_key: Optional[str] = None) -> int:
    """中转候选地域优先级: 手选 0 → 香港 1 → 台湾 2 → 其他亚太 3 → 其余 4。"""
    key = f"{node.get('address', '')}:{node.get('port', '')}"
    name = str(node.get("name") or "")
    if selected_key and (key == selected_key or name == selected_key or selected_key in name):
        return 0
    if _HK_SUB_RE.search(name):
        return 1
    if _TW_SUB_RE.search(name):
        return 2
    if _APAC_SUB_RE.search(name):
        return 3
    return 4


def sort_relay_nodes_for_sub(nodes: List[Dict[str, Any]],
                             selected_key: Optional[str] = None) -> List[Dict[str, Any]]:
    """亚太优先预排序: HK → TW → 其他亚太 → ping 升序 → speed 降序。
    手选中转置顶; 结果整体传给 mihomo 引擎 start(relay_nodes=...), 内核侧不再重排。
    """
    def _number(value: Any, default: float) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    def _key(n: Dict[str, Any]):
        ping = _number(n.get("ping_ms"), 9999.0)
        speed = _number(n.get("speed_mbps"), 0.0)
        return (sub_relay_region_priority(n, selected_key), ping, -speed)

    return sorted(list(nodes or []), key=_key)


class VpnGateClientGUI:
    def __init__(self, root: ctk.CTk):
        self.root = root
        self.root.title(t("app.title"))
        self.root.geometry("1240x800")
        self.root.minsize(1040, 680)
        self.root.configure(fg_color=BG)

        self.core = VpnGateClientCore()
        self.tun = TunManager(self.core)
        # 默认系统代理模式 (用户要求, v3.3 起固定): 纯用户态, 零管理员/UAC;
        # 连接引擎为 mihomo 内核 (无需 openvpn.exe/TAP)。TUN 按钮仅改 UI 语义
        # (隧道全局性由内核出口承担), 不再触发任何系统路由操作。
        self.proxy_mode = ctk.StringVar(value="system")
        self.core.config["proxy_mode"] = "system"
        try:
            recover_stale_system_proxy()
        except Exception:
            pass
        self._connecting = False

        # 后台线程 -> UI 线程的回调队列 (线程安全; 由主线程 _drain_ui_queue 消化)
        self._ui_queue: "queue.Queue" = queue.Queue()
        self._log_queue: "queue.Queue" = queue.Queue()
        self._last_relay_heal_time: float = 0.0
        self.displayed_nodes: List[Dict[str, Any]] = []
        self.current_selected_node: Optional[Dict[str, Any]] = None
        self._relay_display_map: Dict[str, str] = {}  # 下拉文本 -> 节点 key
        self.relay_enabled = ctk.BooleanVar(value=True)  # 『启用中转』开关, 默认打开
        self._official_merging = False  # 官方节点后台合并单飞标记

        self._fixed_widgets: list = []  # 垂直布局中的固定高度区域 (布局计算用)
        # 订阅列表: 条目与手选中转持久化在 core.config, 隧道运行状态只在内存
        self.sub_nodes: List[Dict[str, Any]] = []
        self.sub_relay_key: Optional[str] = None
        # 订阅是否挂 SUBRELAY 中转: 默认直连关闭中转 (实测中转会导致 OpenVPN 握手高丢包超时,
        # 详见 mihomo_engine.MihomoEngine.start 的 docstring; 用户可按需在界面勾选)
        self.sub_relay_enabled = ctk.BooleanVar(value=True)
        self._sub_runtime: Dict[str, Dict[str, Any]] = {}
        # 手动「🔍 实检可达性」的结果 (与内核 runtime 分离, 不被轮询覆盖)
        self._sub_manual: Dict[str, Dict[str, Any]] = {}
        self._build_ui()
        self._load_subscription_list()
        self.root.after(2000, self._poll_sub_status)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._show_loading(t("loading.data"))
        # 窗口显示后按实际高度分配表格/日志区 (保证动作条按钮始终可见)
        self.root.after(300, self._apply_layout_heights)
        self.root.bind("<Configure>", self._on_window_resize)
        # 启动 UI 队列消化循环 (替代后台线程直接调 root.after 的不安全模式)
        self.root.after(100, self._drain_ui_queue)
        self.root.after(150, self._flush_log_scroll)  # v3.4.6: 日志滚动防抖循环
        self.root.after(200, self._async_bootstrap)

    def _on_window_resize(self, event):
        """窗口尺寸变化时保持布局: 表格自适应剩余, 日志区高度不变。"""
        if event.widget is not self.root:
            return
        if getattr(self, "_layout_timer", None):
            try:
                self.root.after_cancel(self._layout_timer)
            except Exception:
                pass
        self._layout_timer = self.root.after(150, self._apply_layout_heights)

    def _apply_layout_heights(self):
        """布局由 pack 顺序保证: 日志/动作条先锁定高度, 表格吃剩余。
        此处只需在窗口尺寸变化时重申日志高度。"""
        self._apply_log_height()

    # ==================================================================
    # UI 构建
    # ==================================================================
    def _build_ui(self):
        main = ctk.CTkFrame(self.root, fg_color="transparent")
        main.pack(fill="both", expand=True, padx=16, pady=12)

        # ---- 顶部卡片区容器 (header+mode+relay): 高度可由拖动条调整 ----
        self._top_holder = ctk.CTkFrame(main, fg_color="transparent")
        self._top_holder.pack(fill="x")
        self._top_height = 0  # 0 = 自适应内容; >0 = 拖动锁定高度
        top = self._top_holder

        # ---- 顶栏: 品牌区 | 状态徽章 | 订阅源 ----
        header = ctk.CTkFrame(top, fg_color=CARD, corner_radius=14,
                              border_width=1, border_color=BORDER)
        header.pack(fill="x", pady=(0, 10))
        self._fixed_widgets.append(header)

        brand = ctk.CTkFrame(header, fg_color="transparent")
        brand.pack(side="left", padx=(16, 0), pady=10)
        ctk.CTkLabel(brand, text=t("app.brand"), font=(_FONT, 20, "bold"),
                     text_color=ACCENT).pack(anchor="w")
        ctk.CTkLabel(brand, text=t("app.subtitle"),
                     font=(_FONT, 11), text_color=DIM).pack(anchor="w")

        self.status_badge = ctk.CTkLabel(header, text="● " + t("status.not_connected"),
                                         height=30, corner_radius=15,
                                         fg_color=INPUT_BG, text_color=DIM,
                                         font=(_FONT, 12, "bold"))
        self.status_badge.pack(side="right", padx=(8, 16), pady=10)

        self.admin_badge = ctk.CTkLabel(header, text="", height=30, corner_radius=15,
                                        fg_color=INPUT_BG, text_color=DIM, font=(_FONT, 11, "bold"))
        self.admin_badge.pack(side="right", padx=0, pady=10)

        self.btn_elevate = ctk.CTkButton(header, text=t("topbar.elevate"), width=88, height=30,
                                         corner_radius=8, font=(_FONT, 11, "bold"),
                                         fg_color="#7c2d12", hover_color="#9a3412",
                                         command=self._on_elevate)
        self._refresh_admin_badge()

        sub = ctk.CTkFrame(header, fg_color="transparent")
        sub.pack(side="right", padx=12, pady=10)
        self.entry_sub_url = ctk.CTkEntry(sub, width=330, height=30, corner_radius=8,
                                          fg_color=INPUT_BG, border_color=BORDER,
                                          text_color="#7dd3fc", font=(_MONO, 11))
        self.entry_sub_url.insert(0, DEFAULT_SUBSCRIPTION_URL)
        self.entry_sub_url.pack(side="left", padx=(0, 6))
        self.btn_refresh = ctk.CTkButton(sub, text=t("topbar.refresh_sub"), width=104, height=30,
                                         corner_radius=8, font=(_FONT, 12, "bold"),
                                         fg_color=ACCENT_DIM, hover_color="#155e75",
                                         command=self._async_refresh_nodes)
        self.btn_refresh.pack(side="left")

        # ---- 本地服务端直读行: 订阅行下方, 直接拉取本机 Hub 内存池刚测活通过的节点 ----
        local_row = ctk.CTkFrame(sub, fg_color="transparent")
        local_row.pack(side="bottom", pady=(6, 0))
        ctk.CTkLabel(local_row, text="⌂ 本地服务端 (绕过 CDN, 直读刚测活节点)",
                     font=(_FONT, 11), text_color=DIM).pack(side="left", padx=(0, 8))
        self.btn_load_local = ctk.CTkButton(
            local_row, text="⚡ 直读本地测活", width=128, height=30, corner_radius=8,
            font=(_FONT, 12, "bold"), fg_color="#065f46", hover_color="#047857",
            command=self._async_load_local_hub)
        self.btn_load_local.pack(side="left")

        # ---- 模式选择卡 ----
        mode_bar = ctk.CTkFrame(top, fg_color=CARD, corner_radius=14,
                                border_width=1, border_color=BORDER)
        mode_bar.pack(fill="x", pady=(0, 10))
        self._fixed_widgets.append(mode_bar)

        row_mode = ctk.CTkFrame(mode_bar, fg_color="transparent")
        row_mode.pack(fill="x", padx=14, pady=8)
        ctk.CTkLabel(row_mode, text=t("mode.label"), font=(_FONT, 12, "bold"),
                     text_color=INDIGO).pack(side="left", padx=(2, 12))

        self._mode_btns: Dict[str, ctk.CTkButton] = {}
        for m_key, m_text in [("tun", t("mode.tun")), ("system", t("mode.system"))]:
            btn = ctk.CTkButton(
                row_mode, text=m_text, width=140, height=30, corner_radius=8,
                font=(_FONT, 12, "bold"),
                command=lambda k=m_key: self._on_select_mode(k),
            )
            btn.pack(side="left", padx=(0, 8))
            self._mode_btns[m_key] = btn

        self.lbl_mode_tip = ctk.CTkLabel(
            row_mode, text="", font=(_FONT, 11), text_color=DIM
        )
        self.lbl_mode_tip.pack(side="left", padx=(8, 0))
        self._update_mode_ui()

        # ---- 中转订阅卡 (两行: 订阅地址/更新/模式 + 节点手选下拉/状态) ----
        relay_bar = ctk.CTkFrame(top, fg_color=CARD, corner_radius=14,
                                 border_width=1, border_color=BORDER)
        relay_bar.pack(fill="x", pady=(0, 10))
        self._fixed_widgets.append(relay_bar)

        row1 = ctk.CTkFrame(relay_bar, fg_color="transparent")
        row1.pack(fill="x", padx=14, pady=(8, 2))
        ctk.CTkLabel(row1, text=t("relay.card_title"), font=(_FONT, 12, "bold"),
                     text_color=INDIGO).pack(side="left", padx=(2, 10))
        self.entry_relay_url = ctk.CTkEntry(row1, width=430, height=30, corner_radius=8,
                                            fg_color=INPUT_BG, border_color=BORDER,
                                            text_color="#7dd3fc", font=(_MONO, 11))
        self.entry_relay_url.insert(0, self.core.config.get("upstream_sub_url")
                                    or DEFAULT_UPSTREAM_SUB_URL)
        self.entry_relay_url.pack(side="left", padx=(0, 8))
        self.btn_relay_update = ctk.CTkButton(
            row1, text=t("relay.update"), width=132, height=30, corner_radius=8,
            font=(_FONT, 12, "bold"), fg_color="#4338ca", hover_color="#4f46e5",
            command=self._async_update_relay)
        self.btn_relay_update.pack(side="left", padx=(0, 8))
        self.btn_relay_mode = ctk.CTkButton(
            row1, text=t("relay.mode_auto"), width=92, height=30, corner_radius=8,
            font=(_FONT, 12, "bold"), fg_color="#065f46", hover_color="#047857",
            command=self._on_toggle_relay_mode)
        self.btn_relay_mode.pack(side="left")

        row2 = ctk.CTkFrame(relay_bar, fg_color="transparent")
        row2.pack(fill="x", padx=14, pady=(2, 8))
        ctk.CTkLabel(row2, text=t("toolbar.relay_node"), font=(_FONT, 12, "bold"),
                     text_color=DIM).pack(side="left", padx=(2, 8))
        self.cb_relay_node = ScrollableRelayDropdown(
            row2, width=410, height=30,
            get_nodes_fn=lambda: self.core.relay.nodes_sorted(),
            on_select_fn=self._on_pick_relay_node_key,
            selected_key_fn=lambda: self.core.relay.selected_key,
            font_family=_FONT,
            fg_color=INPUT_BG, border_color=BORDER, text_color=TEXT)
        self.cb_relay_node.set(t("toolbar.relay_node_hint"))
        self.cb_relay_node.pack(side="left", padx=(0, 8))
        self.btn_relay_list = ctk.CTkButton(
            row2, text="📋 列表浏览", width=92, height=30, corner_radius=8,
            font=(_FONT, 12), fg_color=SURFACE, hover_color="#1c2a45",
            border_width=1, border_color=BORDER,
            command=self._open_relay_node_dialog)
        self.btn_relay_list.pack(side="left", padx=(0, 12))
        self.lbl_relay_status = ctk.CTkLabel(
            row2, text=t("relay.not_ready"), font=(_FONT, 11), text_color=DIM)
        self.lbl_relay_status.pack(side="left")

        # ---- 工具条: 国家筛选 + 搜索 + 排序 ----
        toolbar = ctk.CTkFrame(top, fg_color=CARD, corner_radius=14,
                               border_width=1, border_color=BORDER)
        toolbar.pack(fill="x", pady=(0, 6))
        self._fixed_widgets.append(toolbar)

        # ---- 顶部区拖动条: 拖动调整顶部卡片区 (品牌/模式/中转/工具条) 的可见高度 ----
        self._sash_top = ctk.CTkFrame(main, fg_color="#16243d", height=8,
                                      corner_radius=4, cursor="sb_v_double_arrow")
        self._sash_top.pack(fill="x", pady=(0, 6))
        self._sash_top.bind("<ButtonPress-1>", self._sash_top_press)
        self._sash_top.bind("<B1-Motion>", self._sash_top_drag)

        ctk.CTkLabel(toolbar, text=t("toolbar.country"), font=(_FONT, 12, "bold"),
                     text_color=DIM).pack(side="left", padx=(16, 6), pady=10)
        self.cb_country = ctk.CTkComboBox(toolbar, width=200, height=30, corner_radius=8,
                                          fg_color=INPUT_BG, border_color=BORDER,
                                          button_color=SURFACE, button_hover_color="#1c2a45",
                                          text_color=TEXT, dropdown_fg_color=CARD,
                                          font=(_FONT, 12), command=lambda _=None: self._filter_nodes())
        self.cb_country.set(t("toolbar.country_all"))
        self.cb_country.pack(side="left", padx=(0, 14))

        ctk.CTkLabel(toolbar, text=t("toolbar.search"), font=(_FONT, 12, "bold"),
                     text_color=DIM).pack(side="left", padx=(0, 6))
        self.entry_search = ctk.CTkEntry(toolbar, width=180, height=30, corner_radius=8,
                                         fg_color=INPUT_BG, border_color=BORDER,
                                         placeholder_text=t("toolbar.search_placeholder"),
                                         font=(_FONT, 12))
        self.entry_search.pack(side="left", padx=(0, 14))
        self.entry_search.bind("<KeyRelease>", lambda e: self._filter_nodes())

        ctk.CTkButton(toolbar, text=t("toolbar.sort_ping"), width=92, height=30, corner_radius=8,
                      font=(_FONT, 12), fg_color=SURFACE, hover_color="#1c2a45",
                      border_width=1, border_color=BORDER,
                      command=self._sort_by_ping).pack(side="left", padx=(0, 6))
        ctk.CTkButton(toolbar, text=t("toolbar.sort_speed"), width=92, height=30, corner_radius=8,
                      font=(_FONT, 12), fg_color=SURFACE, hover_color="#1c2a45",
                      border_width=1, border_color=BORDER,
                      command=self._sort_by_speed).pack(side="left", padx=(0, 6))

        self.lbl_stats = ctk.CTkLabel(toolbar, text=t("toolbar.stats", shown=0, total=0),
                                      font=(_FONT, 11), text_color=DIM)
        self.lbl_stats.pack(side="right", padx=16)

        # ---- 三分类 Tab ----
        self.notebook = ctk.CTkTabview(main, fg_color=CARD, corner_radius=14,
                                       border_width=1, border_color=BORDER,
                                       segmented_button_fg_color=SURFACE,
                                       segmented_button_selected_color=ACCENT_DIM,
                                       segmented_button_selected_hover_color="#155e75",
                                       segmented_button_unselected_color=SURFACE,
                                       text_color=DIM)
        # 表格区 fill=both expand=True 吃掉剩余空间; 但 pack 顺序在日志区【之后】
        # (见下方 _pack_table), 保证日志/动作条优先锁定高度, 按钮永不被挤出窗口。
        self.tab_all = self.notebook.add(t("tab.all"))
        self.tab_direct = self.notebook.add(TAB_AVAILABLE.format(n=0))
        self.tab_relay = self.notebook.add(TAB_SUBSCRIBE.format(n=0))
        self.tab_unreach = self.notebook.add(t("tab.unreachable", n=0))

        self.table_all = self._make_table(self.tab_all, show_conn=True)
        self.table_direct = self._make_table(self.tab_direct, show_conn=False)
        # table_relay 保留为第 4 张节点表对象 (维持 _tables 契约: 排序/选中循环不报错),
        # 但不再 pack 显示 —— tab_relay 容器改由「📡 订阅列表」视图独占。
        self.table_relay = self._make_table(self.tab_relay, show_conn=False, pack_table=False)
        self.table_unreach = self._make_table(self.tab_unreach, show_conn=False)
        self._tables = (self.table_all, self.table_direct, self.table_relay, self.table_unreach)
        self._build_sub_view()

        # 数据加载占位层 (无节点数据期间覆盖表格区)
        self.lbl_loading = ctk.CTkLabel(
            self.notebook, text=t("loading.data"),
            font=(_FONT, 22, "bold"), text_color=ACCENT, fg_color=BG,
            width=420, height=72, corner_radius=14)

        # ---- 日志区拖动条: 紧贴日志区上方, 拖动改变日志高度 ----
        # (与顶部拖动条分离: 顶部拖动条在工具条下方, 各管一段)
        self._log_height = 118  # 日志区当前高度 (px)
        self._table_height = 330  # 表格区当前高度 (px)
        # (拖动条在日志卡之后 pack: side=bottom 先 pack 的在最底部, 故日志卡最底,
        #  拖动条紧贴其上方 — 即“日志区上方”的正确位置)
        self._log_sash = ctk.CTkFrame(main, fg_color="#16243d", height=8, corner_radius=4, cursor="sb_v_double_arrow")
        self._log_sash.bind("<ButtonPress-1>", self._sash_press)
        self._log_sash.bind("<B1-Motion>", self._sash_drag)
        self._log_sash.bind("<ButtonRelease-1>", lambda e: None)

        # ---- 动作条 + 进度 ----
        action = ctk.CTkFrame(main, fg_color="transparent")
        action.pack(fill="x", pady=(0, 8))
        self._fixed_widgets.append(action)

        self.btn_connect = ctk.CTkButton(action, text=t("action.connect"), width=130, height=36,
                                         corner_radius=10, font=(_FONT, 13, "bold"),
                                         fg_color="#047857", hover_color="#059669",
                                         command=self._on_connect)
        self.btn_connect.pack(side="left", padx=(0, 8))
        self.btn_disconnect = ctk.CTkButton(action, text=t("action.disconnect"), width=92, height=36,
                                            corner_radius=10, font=(_FONT, 13, "bold"),
                                            fg_color="#b91c1c", hover_color="#dc2626",
                                            command=self._on_disconnect, state="disabled")
        self.btn_disconnect.pack(side="left", padx=(0, 16))

        self.btn_probe_all = ctk.CTkButton(action, text="⚡ 测活全部节点", width=125, height=36,
                                           corner_radius=10, font=(_FONT, 12, "bold"),
                                           fg_color="#0e7490", hover_color="#0891b2", text_color="#ffffff",
                                           command=self._on_probe_all_nodes)
        self.btn_probe_all.pack(side="left", padx=(0, 8))
        self.btn_classify = self.btn_probe_all
        self.btn_ping_all = self.btn_probe_all

        ctk.CTkButton(action, text=t("action.single_ping"), width=95, height=36, corner_radius=10,
                      font=(_FONT, 12), fg_color=SURFACE, hover_color="#1c2a45", border_width=1,
                      border_color=BORDER, command=self._on_single_ping).pack(side="left", padx=(0, 8))
        self.btn_speed_test = ctk.CTkButton(action, text=t("action.speed_test"), width=95, height=36,
                                            corner_radius=10, font=(_FONT, 12), fg_color=SURFACE,
                                            hover_color="#1c2a45", border_width=1, border_color=BORDER,
                                            command=self._on_speed_test)
        self.btn_speed_test.pack(side="left", padx=(0, 8))

        # 『启用中转』开关: 打开时一键连接经选中中转节点链式代理, 关闭则本机直连
        self.sw_relay = ctk.CTkSwitch(
            action, text=t("action.relay_switch"), variable=self.relay_enabled,
            width=110, height=24, font=(_FONT, 12, "bold"),
            progress_color=ACCENT_DIM, button_color=TEXT,
            button_hover_color="#e2e8f0", fg_color=INPUT_BG, border_color=BORDER,
            border_width=1)
        self.sw_relay.pack(side="left", padx=(6, 4))

        # 『暴露为订阅』: 判活节点经真隧道桥接为 v2rayN 可解析的本地订阅
        self.btn_expose_sub = ctk.CTkButton(
            action, text=" ⇲ 暴露为订阅", width=108, height=30, corner_radius=8,
            font=(_FONT, 12, "bold"), fg_color="#4c1d95", hover_color="#5b21b6",
            text_color="#e0d7ff", command=self._on_expose_subscription)
        self.btn_expose_sub.pack(side="left", padx=(6, 0))

        self.progressbar = ctk.CTkProgressBar(action, width=180, height=8, corner_radius=4,
                                              progress_color=ACCENT, fg_color="#0a1322")
        self.progressbar.set(0)
        self.progressbar.pack(side="right", padx=(10, 0))
        self.lbl_progress = ctk.CTkLabel(action, text="", font=(_FONT, 11), text_color=DIM)
        self.lbl_progress.pack(side="right")

        # ---- 日志区 (side=bottom 贴底: 锁定自身高度, 表格吃中间剩余) ----
        # pack 顺序 (side=bottom): 日志卡最贴底, 拖动条紧贴其上方 → 拖动条在日志区上方
        log_card = ctk.CTkFrame(main, fg_color=CARD, corner_radius=14,
                                border_width=1, border_color=BORDER)
        log_card.pack(side="bottom", fill="x")
        self._log_sash.pack(side="bottom", fill="x", pady=(6, 0))
        log_head = ctk.CTkFrame(log_card, fg_color="transparent")
        log_head.pack(fill="x", padx=14, pady=(8, 2))
        ctk.CTkLabel(log_head, text=t("log.title"), font=(_FONT, 11, "bold"),
                     text_color=DIM).pack(side="left")
        ctk.CTkButton(log_head, text=t("log.clear"), width=52, height=22, corner_radius=6,
                      font=(_FONT, 11), fg_color=INPUT_BG, hover_color="#16243d",
                      text_color=DIM, command=self._clear_log).pack(side="right")

        self.txt_log = ctk.CTkTextbox(log_card, height=130, fg_color="#060b15",
                                      text_color="#9fb3d1", font=(_MONO, 11))
        self.txt_log.pack(fill="both", expand=True, padx=8, pady=(2, 8))
        self._log_card = log_card
        self._apply_log_height()
        # 表格区最后 pack (fill=both expand=True): 高度 = 顶部固定区与底部日志区之间的剩余空间
        self.notebook.pack(fill="both", expand=True, pady=(0, 6))
        self._log_tag_map = {"[错误]": "err", "error": "err",
                             "已连接": "ok", "成功": "ok", "[连接]": "conn"}
        try:
            self.txt_log.tag_config("err", foreground=RED)
            self.txt_log.tag_config("ok", foreground=GREEN)
            self.txt_log.tag_config("conn", foreground=ACCENT)
            self.txt_log.tag_config("ts", foreground="#3b5578")
        except Exception:
            self._log_tag_map = None

    # ------------------------------------------------------------------
    def _make_table(self, parent, show_conn: bool, pack_table: bool = True) -> FancyTable:
        """霓虹风高级表格: 表头排序/斑马纹/悬停辉光/延迟彩点/带宽条"""
        columns = [
            {"key": "flag_country", "title": t("col.country"), "width": 140, "anchor": "w"},
            {"key": "ip_port", "title": t("col.addr"), "width": 170, "anchor": "center"},
            {"key": "proto", "title": t("col.proto"), "width": 64, "anchor": "center"},
        ]
        if show_conn:
            columns.append({"key": "conn", "title": t("col.conn"), "width": 92,
                            "anchor": "center"})
        columns += [
            {"key": "ping", "title": t("col.ping"), "width": 108, "anchor": "center"},
            {"key": "speed", "title": t("col.speed"), "width": 158, "anchor": "center"},
            {"key": "uptime", "title": t("col.uptime"), "width": 88, "anchor": "center"},
            {"key": "sessions", "title": t("col.sessions"), "width": 64, "anchor": "center"},
            {"key": "operator", "title": t("col.operator"), "width": 240, "anchor": "w",
             "stretch": True},
        ]
        table = FancyTable(parent, columns,
                           on_select=self._on_tree_select_key,
                           on_double=lambda _k: self._on_connect(),
                           font_family=_FONT)
        if pack_table:
            table.pack(fill="both", expand=True)
        return table

    def _build_sub_view(self):
        """📡 订阅列表视图: 复用 tab_relay 容器, 表格独立于 _tables 节点表元组。"""
        bar = ctk.CTkFrame(self.tab_relay, fg_color="transparent")
        bar.pack(fill="x", padx=8, pady=(8, 4))
        self.btn_sub_start = ctk.CTkButton(
            bar, text="▶ 启动订阅服务", width=108, height=30, corner_radius=8,
            font=(_FONT, 11, "bold"), fg_color="#047857", hover_color="#059669",
            command=self._on_sub_start)
        self.btn_sub_start.pack(side="left", padx=(0, 6))
        self.btn_sub_stop = ctk.CTkButton(
            bar, text="⏹ 停止订阅服务", width=108, height=30, corner_radius=8,
            font=(_FONT, 11, "bold"), fg_color="#7f1d1d", hover_color="#991b1b",
            command=self._on_sub_stop)
        self.btn_sub_stop.pack(side="left", padx=(0, 6))
        # 单节点控制: 允许用户随时手动启动/停止选中的单个或多个节点 (不会自动断开)
        self.btn_sub_start_sel = ctk.CTkButton(
            bar, text="▶ 启动所选", width=92, height=30, corner_radius=8,
            font=(_FONT, 11), fg_color="#0284c7", hover_color="#0369a1",
            command=self._on_sub_start_selected)
        self.btn_sub_start_sel.pack(side="left", padx=(0, 6))
        self.btn_sub_stop_sel = ctk.CTkButton(
            bar, text="⏹ 停止所选", width=92, height=30, corner_radius=8,
            font=(_FONT, 11), fg_color="#b45309", hover_color="#92400e",
            command=self._on_sub_stop_selected)
        self.btn_sub_stop_sel.pack(side="left", padx=(0, 6))
        # 实检: VPN Gate 公共节点变动极快 (实测快照 1 小时后 6 个节点只剩 0~1 个
        # 可达), 所以必须能在不启动服务的情况下随时复查当前真实可达性。
        self.btn_sub_check = ctk.CTkButton(
            bar, text="🔍 实检可达性", width=104, height=30, corner_radius=8,
            font=(_FONT, 11), fg_color="#334155", hover_color="#475569",
            command=self._on_sub_precheck)
        self.btn_sub_check.pack(side="left", padx=(0, 6))
        # 中转开关: 默认关闭。实测 (同一可达节点) 直连 generate_204 114ms 通过,
        # 挂 SUBRELAY 后内核握手数为 0 -> 中转在订阅链路上净效果为负, 故按需开启。
        self.cb_sub_relay_on = ctk.CTkCheckBox(
            bar, text="🛰️ 启用中转", font=(_FONT, 11), text_color=TEXT,
            checkbox_width=18, checkbox_height=18, corner_radius=5,
            border_width=2, border_color=BORDER, fg_color="#0e7490",
            hover_color="#0891b2", variable=self.sub_relay_enabled,
            command=self._on_sub_relay_toggled)
        self.cb_sub_relay_on.pack(side="left", padx=(0, 6))
        # 更换中转: 独立 sub_relay_key, 绝不用 _open_relay_node_dialog
        # (那个对话框内部会调用 core.relay.select_manual 污染正式链路中转)
        self.cb_sub_relay = ScrollableRelayDropdown(
            bar, width=280, height=30,
            get_nodes_fn=self._relay_candidates_for_sub,
            on_select_fn=self._on_sub_relay_selected,
            selected_key_fn=lambda: self.sub_relay_key,
            font_family=_FONT,
            fg_color=INPUT_BG, border_color=BORDER, text_color=TEXT)
        self.cb_sub_relay.set("🛰️ 订阅中转: 已关闭 (直连)")
        self.cb_sub_relay.pack(side="left", padx=(6, 6))
        self.lbl_sub_relay = ctk.CTkLabel(bar, text="", font=(_FONT, 10), text_color=ACCENT)
        self.lbl_sub_relay.pack(side="left", padx=(0, 6))
        ctk.CTkButton(bar, text="移除选中 (可多选)", width=118, height=30, corner_radius=8,
                      font=(_FONT, 11), fg_color=SURFACE, hover_color="#1c2a45",
                      border_width=1, border_color=BORDER,
                      command=self._on_sub_remove).pack(side="right", padx=(6, 0))
        ctk.CTkButton(bar, text="清空列表", width=88, height=30, corner_radius=8,
                      font=(_FONT, 11), fg_color=SURFACE, hover_color="#1c2a45",
                      border_width=1, border_color=BORDER,
                      command=self._on_sub_clear).pack(side="right", padx=(6, 0))

        url_row = ctk.CTkFrame(self.tab_relay, fg_color="transparent")
        url_row.pack(fill="x", padx=8, pady=(0, 6))
        ctk.CTkLabel(url_row, text="订阅地址:", font=(_FONT, 11),
                     text_color=DIM).pack(side="left", padx=(0, 6))
        self.entry_sub_addr = ctk.CTkEntry(
            url_row, height=28, font=(_MONO, 11), text_color="#7dd3fc",
            fg_color=INPUT_BG, border_color=BORDER, state="readonly")
        self.entry_sub_addr.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(url_row, text="复制订阅", width=84, height=28, corner_radius=8,
                      font=(_FONT, 11), fg_color="#0e7490", hover_color="#0891b2",
                      command=self._on_sub_copy_url).pack(side="left")

        cols = [
            {"key": "country", "title": "国家/地区", "width": 140, "anchor": "w"},
            {"key": "addr", "title": "ip:port", "width": 170, "anchor": "center"},
            {"key": "proto", "title": "协议", "width": 70, "anchor": "center"},
            {"key": "added", "title": "加入时间", "width": 150, "anchor": "center"},
            {"key": "status", "title": "入站状态", "width": 220,
             "anchor": "w"},
            # v3.4.7: 隧道预热状态列 (成功/失败/启动中/重试中) —— 入站端口起得来
            # ≠ 隧道拨得通; 用户实测 8 节点暴露后只有 4 个 v2rayN 非 -1, 需要
            # 一眼看出哪个节点的内核全握手 (预热) 没成功。
            # v3.4.8: 这列不只是诊断 —— ✓ 成功 = 唯一进订阅的准入条件,
            # 用户可直接按这列判断 v2rayN 刷新后能拿到几个节点。
            {"key": "warm", "title": "启动状态", "width": 110,
             "anchor": "center", "stretch": True},
        ]
        self.table_sub = FancyTable(self.tab_relay, cols,
                                    font_family=_FONT)
        self.table_sub.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self._build_sub_context_menu()

    def _build_sub_context_menu(self):
        """订阅列表右键上下文菜单: 支持启动/停止/复制链接/移除。"""
        import tkinter as tk
        self._sub_menu = tk.Menu(self.root, tearoff=0, bg="#0e1830", fg="#e8eef7",
                                 activebackground="#0e7490", activeforeground="#ffffff",
                                 font=(_FONT, 10))
        self._sub_menu.add_command(label="▶ 启动所选节点", command=self._on_sub_start_selected)
        self._sub_menu.add_command(label="⏹ 停止所选节点", command=self._on_sub_stop_selected)
        self._sub_menu.add_separator()
        self._sub_menu.add_command(label="📋 复制节点 SOCKS5 链接", command=self._on_sub_copy_selected_links)
        self._sub_menu.add_command(label="🗑 从列表中移除", command=self._on_sub_remove)

        def _popup(event):
            row_id = self.table_sub.tree.identify_row(event.y)
            if row_id:
                cur = self.table_sub.tree.selection()
                if row_id not in cur:
                    self.table_sub.tree.selection_set(row_id)
            if self.table_sub.get_selected_keys():
                self._sub_menu.post(event.x_root, event.y_root)

        self.table_sub.tree.bind("<Button-3>", _popup)

    def _on_sub_start_selected(self):
        keys = self.table_sub.get_selected_keys()
        if not keys:
            messagebox.showinfo("提示", "请先在列表中选中要启动的节点")
            return
        eng = getattr(self, "_mihomo", None)
        if not eng or not eng.is_running():
            self._on_sub_start()
            return
        for k in keys:
            eng.start_node(k)
        self._refresh_sub_table()

    def _on_sub_stop_selected(self):
        keys = self.table_sub.get_selected_keys()
        if not keys:
            messagebox.showinfo("提示", "请先在列表中选中要停止的节点")
            return
        eng = getattr(self, "_mihomo", None)
        if not eng or not eng.is_running():
            return
        for k in keys:
            eng.stop_node(k)
        self._refresh_sub_table()

    def _on_sub_copy_selected_links(self):
        keys = self.table_sub.get_selected_keys()
        if not keys:
            return
        eng = getattr(self, "_mihomo", None)
        if not eng:
            return
        from .mihomo_engine import primary_lan_ip, node_key
        lan = primary_lan_ip()
        links = []
        for r in eng.rows:
            k = node_key(r.get("node") or {})
            if k in keys and r.get("port"):
                frag = str(r.get("label") or "AuraApp").strip()
                links.append(f"socks://{lan}:{r['port']}#{frag}")
        if links:
            text = "\n".join(links)
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self._log(f"[订阅] 已复制选中的 {len(links)} 个节点 SOCKS5 链接")

    def _sash_top_press(self, event):
        """顶部拖动开始: 记录起点。"""
        self._top_drag_y = event.y_root
        self._top_drag_h = self._top_holder.winfo_height()

    def _top_natural_height(self) -> int:
        """顶部卡片区内容自然高度 (header+mode+relay+toolbar + 间距)。"""
        natural = 16
        for w in self._fixed_widgets[:4]:
            try:
                natural += w.winfo_reqheight() + 10
            except Exception:
                pass
        return natural

    def _sash_top_drag(self, event):
        """拖动调整顶部卡片区高度 (范围: 三卡折叠 110px ~ 自然高度)。"""
        try:
            delta = event.y_root - getattr(self, "_top_drag_y", event.y_root)
            natural = self._top_natural_height()
            new_h = max(110, min(natural, self._top_drag_h + delta))
            if new_h != self._top_height:
                self._top_height = new_h
                self._top_holder.pack_propagate(False)
                self._top_holder.configure(height=new_h)
        except Exception:
            pass

    def _sash_press(self, event):
        """拖动开始: 记录起始位置与日志区高度。"""
        self._drag_start_y = event.y_root
        self._drag_start_h = self._log_height

    def _sash_drag(self, event):
        """拖动中: 日志区高度随之改变 (向上拖 = 日志变高)。"""
        try:
            delta = event.y_root - getattr(self, "_drag_start_y", event.y_root)
            new_log = max(60, min(500, self._drag_start_h - delta))
            if new_log != self._log_height:
                self._log_height = new_log
                self._apply_log_height()
        except Exception:
            pass

    def _apply_log_height(self):
        """把日志区高度设为 _log_height (表格区自动吃剩余空间)。"""
        try:
            self._log_card.pack_propagate(False)
            self._log_card.configure(height=self._log_height)
            self.txt_log.configure(height=max(40, self._log_height - 40))
        except Exception:
            pass

    def _refresh_admin_badge(self):
        is_adm = self.core.is_admin()
        self.admin_badge.configure(
            text=(t("topbar.admin_yes") if is_adm else t("topbar.admin_no")),
            text_color=GREEN if is_adm else AMBER,
            fg_color="#064e3b" if is_adm else "#451a03")
        if not is_adm:
            self.btn_elevate.pack_forget()
            self.btn_elevate.pack(side="right", padx=(8, 0), pady=10)
        else:
            self.btn_elevate.pack_forget()

    # ==================================================================
    # 模式 / 日志 / 状态
    # ==================================================================
    def _update_mode_ui(self):
        cur = self.proxy_mode.get()
        for k, btn in self._mode_btns.items():
            if k == cur:
                btn.configure(
                    fg_color=ACCENT_DIM, hover_color="#155e75",
                    text_color="#ffffff", border_width=0
                )
            else:
                btn.configure(
                    fg_color=SURFACE, hover_color="#1c2a45",
                    text_color=DIM, border_width=1, border_color=BORDER
                )
        tip_text = t(f"mode.tip.{cur}") if f"mode.tip.{cur}" in {"mode.tip.tun", "mode.tip.system"} else ""
        if hasattr(self, "lbl_mode_tip"):
            self.lbl_mode_tip.configure(text=tip_text)

    def _on_mode_change(self):
        self._update_mode_ui()

    def _on_select_mode(self, mode: str):
        if self._connecting or self.core.connection_status == "connected":
            messagebox.showinfo(t("dialog.title"), "请先断开当前连接后再切换代理模式")
            return
        self.proxy_mode.set(mode)
        self.core.config["proxy_mode"] = mode
        try:
            from .core import save_client_config
            save_client_config(self.core.config)
        except Exception:
            pass
        self._update_mode_ui()
        self._log(f"[*] 切换代理模式: {t(f'mode.{mode}')}")

    def _log(self, text: str):
        """后台线程安全写入日志队列 (无锁零争抢, 杜绝 cross-thread root.after 导致的主线程 GIL 卡死)。"""
        try:
            self._log_queue.put_nowait(str(text))
        except Exception:
            pass

    def _flush_log_scroll(self):
        """主线程定时任务: 批量消费日志队列并写入 Text (单批最多 50 行, 极大减少 Tk 重绘与锁开销)。"""
        lines = []
        try:
            while len(lines) < 50:
                lines.append(self._log_queue.get_nowait())
        except queue.Empty:
            pass

        if lines:
            try:
                # 防止日志无限增长拖垮 Text 渲染: 超过 800 行裁剪掉最早的 200 行
                end_line = int(self.txt_log.index("end-1c").split(".")[0])
                if end_line + len(lines) > 800:
                    self.txt_log.delete("1.0", f"{max(1, end_line + len(lines) - 600)}.0")
                for text in lines:
                    ts = datetime.now().strftime("%H:%M:%S")
                    self.txt_log.insert("end", f"{ts} ", "ts")
                    self.txt_log.insert("end", text + "\n")
                    low = text.lower()
                    if "[错误]" in text or "error" in low:
                        tag = "err"
                    elif "已连接" in text or "成功" in text:
                        tag = "ok"
                    elif "[连接]" in text:
                        tag = "conn"
                    else:
                        tag = None
                    if tag:
                        self.txt_log.tag_add(tag, "end-2l", "end-1l")
                self.txt_log.see("end")
            except Exception:
                pass

        try:
            self.root.after(100, self._flush_log_scroll)
        except RuntimeError:
            pass

    def _clear_log(self):
        self.txt_log.delete("1.0", "end")

    def _update_status(self, status: str, text: str):
        def _apply():
            try:
                if status == "connected":
                    self.status_badge.configure(text=f"● {text}", text_color=GREEN, fg_color="#064e3b")
                    self.btn_connect.configure(state="disabled")
                    self.btn_disconnect.configure(state="normal")
                    self._connecting = False
                elif status == "connecting":
                    self.status_badge.configure(text=f"● {text}", text_color=AMBER, fg_color="#451a03")
                    self.btn_connect.configure(state="disabled")
                    self.btn_disconnect.configure(state="normal")
                elif status == "error":
                    self.status_badge.configure(text=f"● 错误: {text}", text_color=RED, fg_color="#450a0a")
                    self.btn_connect.configure(state="normal")
                    self.btn_disconnect.configure(state="disabled")
                    self._connecting = False
                else:
                    self.status_badge.configure(text=f"● {text}", text_color=DIM, fg_color=INPUT_BG)
                    self.btn_connect.configure(state="normal")
                    self.btn_disconnect.configure(state="disabled")
                    self._connecting = False
            except Exception:
                pass
        try:
            self.root.after(0, _apply)
        except RuntimeError:
            pass

    def _set_progress(self, fraction: Optional[float] = None, text: str = ""):
        def _apply():
            try:
                if fraction is None:
                    self.progressbar.set(0)
                else:
                    self.progressbar.set(max(0.0, min(1.0, fraction)))
                self.lbl_progress.configure(text=text)
            except Exception:
                pass
        try:
            self.root.after(0, _apply)
        except RuntimeError:
            pass

    # ==================================================================
    # 加载占位层
    # ==================================================================
    def _show_loading(self, text: Optional[str] = None):
        text = text if text is not None else t("loading.data")
        def _apply():
            try:
                self.lbl_loading.configure(text=text)
                self.lbl_loading.place(relx=0.5, rely=0.5, anchor="center",
                                       in_=self.notebook)
                self.lbl_loading.lift()
            except Exception:
                pass
        try:
            self.root.after(0, _apply)
        except RuntimeError:
            pass

    def _hide_loading(self):
        def _apply():
            try:
                self.lbl_loading.place_forget()
            except Exception:
                pass
        try:
            self.root.after(0, _apply)
        except RuntimeError:
            pass

    # ==================================================================
    # 启动引导: 缓存秒启中转 → 缓存节点立即渲染 → 缺失才走网络
    # ==================================================================
    def _async_bootstrap(self):
        """启动时序:
        1) 后台启动中转 (有本地缓存 0 等待恢复, 无缓存才拉订阅, 快速选 HK<100ms);
        2) 住宅节点优先读本地缓存立即渲染; 无缓存才通过中转链路拉取。
        """
        self._run_startup_doctor()
        self._show_loading(t("loading.relay"))
        self._set_relay_status(t("relay.quick_starting"), AMBER)
        sub_url = self.entry_sub_url.get().strip() or DEFAULT_SUBSCRIPTION_URL
        relay_url = self.entry_relay_url.get().strip() or DEFAULT_UPSTREAM_SUB_URL
        self.status_badge.configure(text=t("status.fetching"), text_color=ACCENT,
                                    fg_color="#083344")

        def _task():
            # 住宅节点与中转链路并行拉取: 订阅拉取不依赖 xray, 不应等它。
            # 缓存优先: 命中则立即渲染; 无缓存才走网络 (多源合并)。
            nodes_done = threading.Event()

            def _load_nodes():
                try:
                    # 节点列表持久化: 重启保留 (不因 30 分钟 TTL 丢弃), 手动刷新才更新
                    # (测活分类恢复统一在 _on_nodes_loaded 做, 缓存/网络两条路径都覆盖)
                    data = self.core.load_cached_nodes(sub_url, max_age_secs=0)
                    if data:
                        self._marshal(lambda: self._on_nodes_loaded(data, from_cache=True))
                    else:
                        self._log(t("fetch.log.cache_missing"))
                        # 无缓存 → 网络拉取 (fetch_nodes 内部已并行拉官方源合并去重)
                        self._async_refresh_nodes(sub_url)
                except Exception:
                    self._async_refresh_nodes(sub_url)
                finally:
                    nodes_done.set()

            threading.Thread(target=_load_nodes, daemon=True).start()

            # 1) 中转链路 (失败不阻塞; 官方源在就绪后由刷新/合并补拉)
            try:
                ok = self.core.boot_relay(
                    relay_url,
                    log_cb=lambda m: self._log(m),
                    progress_cb=lambda m: self._set_relay_status(m, AMBER),
                    nodes_cb=lambda: self._marshal(self._on_relay_nodes_changed))
                self._wire_relay_ui_hooks()
                self._marshal(lambda: self._refresh_relay_ui(update_combo_values=True))
                if not ok:
                    self._set_relay_status(t("relay.not_ready"), RED)
            except Exception as e:
                self._log(t("fetch.log.error", err=e))
                self._set_relay_status(t("relay.not_ready"), RED)

        threading.Thread(target=_task, daemon=True).start()

    def _marshal(self, fn):
        """后台线程 → UI 线程安全调度 (队列 + 主线程轮询, 绝不在后台线程触碰 Tk)。

        旧实现直接从后台线程调用 root.after(), 需要抢 Tcl 全局锁, 与主线程
        渲染互相阻塞 (py-spy 实测卡在 Misc._register), 是 UI 卡顿主因之一。
        现在只往线程安全队列投递, 由主线程 _drain_ui_queue 定时消化。
        """
        try:
            self._ui_queue.put_nowait(fn)
        except Exception:
            pass

    def _drain_ui_queue(self):
        """主线程定时任务: 批量消化后台线程投递的 UI 回调 (每次最多 60 个)。"""
        try:
            n = 0
            while n < 60:
                try:
                    fn = self._ui_queue.get_nowait()
                except queue.Empty:
                    break
                self._safe(fn)
                n += 1
        finally:
            try:
                self.root.after(150, self._drain_ui_queue)
            except RuntimeError:
                pass  # 窗口已销毁

    @staticmethod
    def _safe(fn):
        try:
            fn()
        except Exception:
            logger.debug("UI 回调异常", exc_info=True)

    # ------------------------------------------------------------------
    # 中转: UI 钩子 / 下拉框 / 手动自动模式 / 更新订阅
    # ------------------------------------------------------------------
    def _wire_relay_ui_hooks(self):
        """把 RelayManager 的后台事件接到 UI (boot/update 之后调用,
        保留 core 自身的 on_relay_changed 同步逻辑)。"""
        r = self.core.relay
        r.on_log = lambda m: self._log(m)
        r.on_progress = lambda m: self._set_relay_status(m, AMBER)
        r.on_nodes_changed = lambda: self._marshal(self._on_relay_nodes_changed)
        core_hook = r.on_relay_changed
        def _hook(node):
            if core_hook:
                try:
                    core_hook(node)
                except Exception:
                    pass
            self._marshal(self._refresh_relay_ui)
        r.on_relay_changed = _hook

    _relay_ui_pending = False

    def _on_relay_nodes_changed(self):
        """中转节点指标变动回调: 500ms 节流, 仅更新状态标签和当前项, 绝不破坏性重建下拉菜单。"""
        if self._relay_ui_pending:
            return
        self._relay_ui_pending = True
        def _fire():
            self._relay_ui_pending = False
            self._refresh_relay_ui(update_combo_values=False)
        try:
            self.root.after(500, _fire)
        except RuntimeError:
            self._relay_ui_pending = False

    def _refresh_relay_ui(self, update_combo_values: bool = False):
        """刷新模式按钮 / 状态行 / 节点下拉 (始终在 UI 线程执行)。"""
        r = self.core.relay
        node = r.selected_node()
        if r.mode == "manual":
            self.btn_relay_mode.configure(text="🔒 手动锁定",
                                          fg_color="#7c2d12", hover_color="#9a3412")
            if r.is_healthy and node:
                self._set_relay_status_immediate(
                    f"🔒 手动锁定: {node.get('name', '')[:28]} | 延迟 {node.get('ping_ms', 0)}ms | {float(node.get('speed_mbps', 0) or 0):.1f} Mbps",
                    "#38bdf8")
            else:
                self._set_relay_status_immediate(t("relay.not_ready"), AMBER)
        else:
            self.btn_relay_mode.configure(text="⚡ 自动最优",
                                          fg_color="#065f46", hover_color="#047857")
            if r.is_healthy and node:
                self._set_relay_status_immediate(
                    f"⚡ 自动选优: {node.get('name', '')[:28]} | 延迟 {node.get('ping_ms', 0)}ms | {float(node.get('speed_mbps', 0) or 0):.1f} Mbps (已自动选优)",
                    GREEN)
            else:
                self._set_relay_status_immediate(t("relay.not_ready"), AMBER)
            # 假就绪自动恢复: xray 活着但选中节点不可达 → 后台切到可达节点 (带冷却时间, 杜绝无限线程自旋风暴)
            now_t = time.time()
            if r.is_ready and not r.is_healthy and not r._paused and not getattr(self, "_relay_healing", False) \
                    and (now_t - getattr(self, "_last_relay_heal_time", 0.0) > 20.0):
                self._last_relay_heal_time = now_t
                self._relay_healing = True
                def _heal():
                    try:
                        r.ensure_healthy()
                    except Exception:
                        pass
                    finally:
                        self._relay_healing = False
                    self._marshal(self._refresh_relay_ui)
                threading.Thread(target=_heal, daemon=True).start()
        self._refresh_relay_combo(node, update_values=update_combo_values)

    def _set_relay_status_immediate(self, text: str, color: str):
        try:
            self.lbl_relay_status.configure(text=text, text_color=color)
        except Exception:
            pass

    def _refresh_relay_combo(self, selected: Optional[Dict[str, Any]] = None, update_values: bool = False):
        """刷新中转下拉框文字 (由 ScrollableRelayDropdown 处理，绝无 Win32 Menu 阻塞)。"""
        r = self.core.relay
        cur_key = node_key(selected) if selected else r.selected_key
        cur_text = None

        if update_values or not getattr(self, "_relay_display_map", None):
            new_map = {}
            for n in r.nodes_sorted():
                display = self._format_relay_option(n)
                new_map[display] = node_key(n)
                if node_key(n) == cur_key:
                    cur_text = display
            self._relay_display_map = new_map
        else:
            # 快速查找当前选择项文本
            for display, k in getattr(self, "_relay_display_map", {}).items():
                if k == cur_key:
                    cur_text = display
                    break

        if not cur_text and selected:
            cur_text = self._format_relay_option(selected)
        if not cur_text:
            cur_text = t("toolbar.relay_node_hint")

        try:
            self.cb_relay_node.set(cur_text)
        except Exception:
            pass

    @staticmethod
    def _format_relay_option(n: Dict[str, Any]) -> str:
        ping = int(n.get("ping_ms", 9999))
        name = n.get("name", "") or f"{n.get('address', '')}:{n.get('port', '')}"
        if ping >= 9999:
            dot = "⚫"
            tail = t("relay.opt_timeout")
        else:
            dot = "🟢" if ping <= 100 else ("🟡" if ping <= 300 else "🟠")
            tail = f"{ping}ms"
        mbps = float(n.get("speed_mbps", 0) or 0)
        if mbps > 0:
            tail += f" · {mbps:.1f}Mbps"
        return f"{dot} {name} · {tail} 〔{n.get('address', '')}:{n.get('port', '')}〕"

    def _on_pick_relay_node_key(self, key: str):
        if not key:
            return
        def _task():
            try:
                ok = self.core.relay.select_manual(key)
                if ok:
                    self._marshal(lambda: self._refresh_relay_ui(update_combo_values=True))
            except Exception as e:
                self._log(t("fetch.log.error", err=e))
        threading.Thread(target=_task, daemon=True).start()

    def _on_pick_relay_node(self, display: str):
        key = getattr(self, "_relay_display_map", {}).get(display)
        if key:
            self._on_pick_relay_node_key(key)

    def _open_relay_node_dialog(self):
        """打开中转节点选择对话框 (支持按国家/关键字实时搜索, 滚动列表, 响应极其流畅)"""
        dlg = ctk.CTkToplevel(self.root)
        dlg.title("选择中转节点")
        dlg.geometry("640x540")
        dlg.minsize(500, 400)
        dlg.transient(self.root)
        dlg.grab_set()

        top_bar = ctk.CTkFrame(dlg, fg_color="transparent")
        top_bar.pack(fill="x", padx=16, pady=(16, 8))

        search_var = tk.StringVar()
        entry = ctk.CTkEntry(top_bar, textvariable=search_var, placeholder_text="🔍 搜索节点名称、国家、IP...",
                             height=36, corner_radius=8, font=(_FONT, 12))
        entry.pack(fill="x", side="left", expand=True, padx=(0, 10))

        scroll = ctk.CTkScrollableFrame(dlg, fg_color=CARD, corner_radius=12,
                                        border_width=1, border_color=BORDER)
        scroll.pack(fill="both", expand=True, padx=16, pady=(0, 12))

        # 鼠标滚轮穿透绑定
        def _on_dlg_wheel(e):
            try:
                scroll._parent_canvas.yview_scroll(-int(e.delta / 60), "units")
            except Exception:
                pass
        dlg.bind_all("<MouseWheel>", _on_dlg_wheel, add="+")

        lbl_count = ctk.CTkLabel(dlg, text="", font=(_FONT, 11), text_color=DIM)
        lbl_count.pack(side="left", padx=16, pady=(0, 12))

        def _close_dlg():
            try:
                dlg.unbind_all("<MouseWheel>")
            except Exception:
                pass
            try:
                dlg.destroy()
            except Exception:
                pass

        btn_close = ctk.CTkButton(dlg, text="关闭", width=80, height=30, corner_radius=8,
                                  fg_color=SURFACE, hover_color="#1c2a45",
                                  command=_close_dlg)
        btn_close.pack(side="right", padx=16, pady=(0, 12))
        dlg.protocol("WM_DELETE_WINDOW", _close_dlg)

        def _render_list():
            for w in scroll.winfo_children():
                w.destroy()
            kw = search_var.get().strip().lower()
            nodes = self.core.relay.nodes_sorted()
            rendered = 0
            cur_key = self.core.relay.selected_key

            for n in nodes:
                name = n.get("name", "")
                addr = f"{n.get('address', '')}:{n.get('port', '')}"
                if kw and kw not in name.lower() and kw not in addr.lower():
                    continue

                rendered += 1
                ping = int(n.get("ping_ms", 9999))
                mbps = float(n.get("speed_mbps", 0) or 0)
                is_sel = (node_key(n) == cur_key)

                row = ctk.CTkFrame(scroll, fg_color=INPUT_BG if not is_sel else "#064e3b",
                                   corner_radius=8, height=44)
                row.pack(fill="x", pady=3, padx=2)
                row.pack_propagate(False)

                dot = "⚫" if ping >= 9999 else ("🟢" if ping <= 100 else ("🟡" if ping <= 300 else "🟠"))
                dot_color = DIM if ping >= 9999 else (GREEN if ping <= 100 else ("#f59e0b" if ping <= 300 else AMBER))
                ctk.CTkLabel(row, text=dot, font=(_FONT, 14)).pack(side="left", padx=(10, 6))

                title_lbl = ctk.CTkLabel(row, text=name[:35], font=(_FONT, 12, "bold" if is_sel else "normal"),
                                         text_color=TEXT if not is_sel else "#6ee7b7", anchor="w")
                title_lbl.pack(side="left", fill="x", expand=True, padx=(0, 10))

                ping_text = "超时" if ping >= 9999 else f"{ping}ms"
                ctk.CTkLabel(row, text=ping_text, width=60, font=(_MONO, 11), text_color=dot_color).pack(side="left", padx=4)

                speed_text = f"{mbps:.1f} Mbps" if mbps > 0 else "--"
                ctk.CTkLabel(row, text=speed_text, width=80, font=(_MONO, 11), text_color=ACCENT).pack(side="left", padx=4)

                def _pick(k=node_key(n)):
                    dlg.destroy()
                    def _task():
                        try:
                            ok = self.core.relay.select_manual(k)
                            if ok:
                                self._marshal(lambda: self._refresh_relay_ui(update_combo_values=True))
                        except Exception as e:
                            self._log(t("fetch.log.error", err=e))
                    threading.Thread(target=_task, daemon=True).start()

                btn_text = "✓ 已选" if is_sel else "选择"
                btn_fg = "#059669" if is_sel else SURFACE
                btn = ctk.CTkButton(row, text=btn_text, width=64, height=26, corner_radius=6,
                                    font=(_FONT, 11, "bold"), fg_color=btn_fg, hover_color="#047857",
                                    command=_pick)
                btn.pack(side="right", padx=(4, 8))

            lbl_count.configure(text=f"共显示 {rendered} / {len(nodes)} 个中转节点")

        search_var.trace_add("write", lambda *_: _render_list())
        _render_list()

    def _on_toggle_relay_mode(self):
        r = self.core.relay
        if r.mode == "auto":
            # 自动 → 手动: 锁定当前节点
            key = r.selected_key
            if not key:
                return
            def _task():
                r.select_manual(key)
                self._marshal(self._refresh_relay_ui)
            threading.Thread(target=_task, daemon=True).start()
        else:
            # 手动 → 自动: 立即按已知最优选线
            def _task():
                r.set_auto_mode()
                self._marshal(self._refresh_relay_ui)
            threading.Thread(target=_task, daemon=True).start()

    def _async_update_relay(self):
        """『更新中转订阅』: 重新拉订阅 → 快速选线 → 后台全量测速。"""
        relay_url = self.entry_relay_url.get().strip() or DEFAULT_UPSTREAM_SUB_URL
        self.btn_relay_update.configure(state="disabled")
        self._set_relay_status(t("relay.fetching"), AMBER)
        self._log(t("relay.log.updating", url=relay_url))

        def _task():
            try:
                ok = self.core.update_relay_subscription(
                    relay_url,
                    log_cb=lambda m: self._log(m),
                    progress_cb=lambda m: self._set_relay_status(m, AMBER),
                    nodes_cb=lambda: self._marshal(self._on_relay_nodes_changed))
                self._wire_relay_ui_hooks()
                self._marshal(lambda: self._refresh_relay_ui(update_combo_values=True))
                if ok:
                    # 新中转链路就绪后, 顺带刷新住宅节点 (官方源走新链路合并)
                    self._marshal(lambda: self._async_refresh_nodes())
                else:
                    self._set_relay_status(t("relay.not_ready"), RED)
            except Exception as e:
                self._log(t("fetch.log.error", err=e))
                self._set_relay_status(t("relay.not_ready"), RED)
            finally:
                self._marshal(lambda: self.btn_relay_update.configure(state="normal"))

        threading.Thread(target=_task, daemon=True).start()

    def _set_relay_status(self, text: str, color: str):
        self._marshal(lambda: self._set_relay_status_immediate(text, color))

    # ==================================================================
    # 订阅 / 体检 / 自动分类
    # ==================================================================
    def _async_refresh_nodes(self, url: Optional[str] = None):
        """重新拉取住宅节点 (订阅源 + 官方 6 端点经中转并发合并)。"""
        url = url or self.entry_sub_url.get().strip() or DEFAULT_SUBSCRIPTION_URL
        self.btn_refresh.configure(state="disabled")
        # 仅当当前完全无数据时才展示占位，避免冲掉已有列表导致界面不可点
        if not getattr(self.core, "nodes", None):
            self._show_loading()
        self._log(t("fetch.log.start", url=url))
        self.status_badge.configure(text=t("status.fetching"), text_color=ACCENT,
                                    fg_color="#083344")
        self._set_progress(0.15, "[1/2] 正在拉取订阅源节点...")

        def _task():
            try:
                data = self.core.fetch_nodes(url, wait_official_secs=0)
                self._marshal(lambda: self._on_nodes_loaded(data, from_cache=False))
                self._async_merge_official()
            except Exception as e:
                self._log(t("fetch.log.error", err=e))
                self._update_status("disconnected", t("status.not_connected"))
                self._hide_loading()
                self._set_progress(None, "")
            finally:
                self._marshal(lambda: self.btn_refresh.configure(state="normal"))

        threading.Thread(target=_task, daemon=True).start()

    def _async_load_local_hub(self):
        """直读本地服务端 Hub (127.0.0.1:18168) 内存池中刚测活通过的住宅节点。

        绕过 GitHub 同步 + jsDelivr CDN 两层缓存延迟, 拿到的永远是服务端
        最新一轮探活的实时结果。Hub 未启动时自动回退订阅源拉取。
        """
        self.btn_load_local.configure(state="disabled")
        if not getattr(self.core, "nodes", None):
            self._show_loading()
        self._log("[本地服务端] 正在直读 127.0.0.1:18168 内存池测活节点...")
        self.status_badge.configure(text=t("status.fetching"), text_color=ACCENT,
                                    fg_color="#083344")
        self._set_progress(0.2, "正在直读本地服务端测活节点...")

        def _task():
            try:
                import requests as _rq
                r = _rq.get("http://127.0.0.1:18168/api/residential/nodes.json",
                            timeout=10, headers={"User-Agent": "VPNGateClient/1.0"})
                r.raise_for_status()
                payload = r.json()
                # 兼容两种结构: 顶层 {nodes,...} 或 {data:{nodes,...}} 包装
                data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
                if not data or not data.get("nodes"):
                    raise RuntimeError("本地服务端返回空节点列表")
                updated = data.get("updated_at_utc") or ""
                n_sub = len(data["nodes"])
                self._log(f"[本地服务端] 拉取成功: {n_sub} 个测活通过节点"
                          + (f" (服务端测活时间: {updated})" if updated else ""))

                # 走与订阅源完全相同的入列管线 (去重/合并/渲染/缓存)
                core = self.core
                seen_ids = set()
                deduped = []
                for idx, n in enumerate(data["nodes"]):
                    nid = n.get("node_id") or f"{n.get('ip')}:{n.get('port')}"
                    if nid in seen_ids:
                        nid = f"{nid}_{idx}"
                        n["node_id"] = nid
                    seen_ids.add(nid)
                    deduped.append(n)
                core.nodes = deduped
                core.countries = core._merge_countries(data.get("countries", []), core.nodes)
                core.metadata = {
                    "version": data.get("version", "1.0"),
                    "updated_at": data.get("updated_at", 0),
                    "updated_at_utc": updated,
                    "total_alive": len(core.nodes),
                    "countries_count": len(core.countries),
                    "subscription_count": n_sub,
                    "official_merged": 0,
                    "official_source_failed": True,
                    "local_hub": True,
                }
                merged = {"nodes": core.nodes, "countries": core.countries}
                merged.update(core.metadata)
                core._save_nodes_cache("local://hub", merged)
                self._marshal(lambda: self._on_nodes_loaded(merged, from_cache=False))
                self._set_progress(None, "")
            except Exception as e:
                self._log(f"[本地服务端] 直读失败 ({e}), 回退订阅源拉取...")
                # 回退: 复用订阅源刷新 (其内部会自行处理 UI 状态)
                self._async_refresh_nodes()
                return
            finally:
                self._marshal(lambda: self.btn_load_local.configure(state="normal"))

        threading.Thread(target=_task, daemon=True).start()

    # ------------------------------------------------------------------
    # 「暴露为订阅」: 判活节点 -> 本地真隧道桥接 -> v2rayN 可解析订阅
    # ------------------------------------------------------------------
    def _alive_nodes(self) -> list:
        """当前判活节点 (经中转验证可用且为 TCP 传输), 按延迟升序。"""
        from .mihomo_engine import is_tcp_node
        nodes = [n for n in (self.core.nodes or [])
                 if n.get("conn_type") in ("direct", "relayed") and is_tcp_node(n)]
        nodes.sort(key=lambda n: (n.get("real_ping_ms") or 9999))
        return nodes

    # ------------------------------------------------------------------
    # 订阅暴露 (mihomo 内核): 引擎懒建 + 单个订阅 URL
    # ------------------------------------------------------------------
    def _engine(self):
        """mihomo 引擎单例 (懒建); 旧 bridge.py 保留在磁盘但不再被引用。"""
        if getattr(self, "_mihomo", None) is None:
            from .mihomo_engine import MihomoEngine
            self._mihomo = MihomoEngine(on_log=self._log)
        return self._mihomo

    def _sub_link_text(self) -> str:
        """订阅内容: 优先返回**单个订阅 URL** (v2rayN 自行解析), 端点未就绪时
        退化为逐条 vless:// 文本。"""
        from .mihomo_engine import MihomoEngine  # noqa: F401  (触发模块校验路径)
        eng = getattr(self, "_mihomo", None)
        if not eng or not eng.is_running():
            return "订阅服务未启动 — 点「▶ 启动订阅服务」后即可复制"
        url = eng.subscription_url()
        if url:
            return url
        return eng.subscription_text() or "订阅服务未就绪"

    def _on_expose_subscription(self):
        alive = self._alive_nodes()
        if not alive:
            messagebox.showinfo("暂无判活节点",
                                "还没有判活节点可暴露。\n请先点「⚡ 测活全部节点」拿到存活列表。")
            return
        self._show_expose_dialog(alive)

    def _show_expose_dialog(self, alive_nodes):
        dlg = ctk.CTkToplevel(self.root)
        dlg.title("暴露为订阅 (v2rayN 兼容)")
        dlg.geometry("780x560")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.configure(fg_color="#0a1322")

        head = ctk.CTkFrame(dlg, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(14, 4))
        ctk.CTkLabel(head, text=f"选择要暴露的节点 ({len(alive_nodes)} 个判活)",
                     font=(_FONT, 15, "bold"), text_color=TEXT).pack(side="left")
        self._expose_dlg = dlg

        # 提示行
        ctk.CTkLabel(dlg, text=("原理: AuraApp 用 mihomo (Clash Meta) 内核把 .ovpn 直接编译成 "
                                "type: openvpn 出站, 再为每个节点开一个 vless 入站 "
                                "(0.0.0.0:30001..30016); 其他设备的 v2rayN 只需添加**一个订阅地址**"
                                f"(http://本机IP:30110/sub) 即可整体导入, 流量真实从对应国家出去。\n上限 "
                                f"{SUB_MAX_NODES} 个节点; UDP 节点同样可加入 (内核原生中转承载 UDP); "
                                "不再创建 TAP/TUN 网卡, 也不改系统路由。"),
                     font=(_FONT, 11), text_color=DIM, justify="left").pack(
            fill="x", padx=16, pady=(0, 6))

        # 节点复选列表
        list_wrap = ctk.CTkScrollableFrame(dlg, fg_color=CARD, corner_radius=10)
        list_wrap.pack(fill="both", expand=True, padx=16, pady=(0, 10))
        vars_ = []
        for n in alive_nodes:
            v = ctk.BooleanVar(value=False)
            vars_.append((v, n))
            flag = n.get("country_flag", "🌐")
            cname = n.get("country_name_cn") or n.get("country_name") or ""
            ct = n.get("conn_type", "")
            ct_txt = "直连" if ct == "direct" else "中转" if ct == "relayed" else ct
            ping = n.get("real_ping_ms") or n.get("tcp_ms") or "?"
            ctk.CTkCheckBox(
                list_wrap,
                text=f"{flag} {cname}  {n.get('ip')}:{n.get('port')}  "
                     f"[{ct_txt}] {ping}ms",
                variable=v, font=(_FONT, 12),
                fg_color=ACCENT, hover_color=ACCENT_DIM,
                border_color=BORDER, border_width=2).pack(
                fill="x", pady=3, padx=6, anchor="w")

        btns = ctk.CTkFrame(dlg, fg_color="transparent")
        btns.pack(fill="x", padx=16, pady=(0, 14))

        def _sel_nodes():
            return [n for v, n in vars_ if v.get()]

        def _toggle_all():
            new_val = not all(v.get() for v, _ in vars_)
            for v, _ in vars_:
                v.set(new_val)

        ctk.CTkButton(btns, text="全选 / 反全选", width=110, height=34,
                      corner_radius=8, font=(_FONT, 12),
                      fg_color=SURFACE, hover_color="#1c2a45",
                      border_width=1, border_color=BORDER,
                      command=_toggle_all).pack(side="left")
        ctk.CTkButton(btns, text="关闭", width=80, height=34,
                      corner_radius=8, font=(_FONT, 12),
                      fg_color=SURFACE, hover_color="#1c2a45",
                      command=dlg.destroy).pack(side="left", padx=(8, 0))
        status_lbl = ctk.CTkLabel(btns, text="", font=(_FONT, 11), text_color=DIM)
        status_lbl.pack(side="left", padx=(12, 0))

        def _start():
            sel = _sel_nodes()
            if not sel:
                messagebox.showinfo("未选择", "请至少勾选一个节点 (支持单选/多选/全选)")
                return
            # 弹窗只负责「加入订阅列表」——不启动任何内核/入站。
            # 启动统一由「📡 订阅列表」视图调用 mihomo 引擎, 中转在那里做亚太预排序。
            self.sub_nodes, n_add, _n_udp = add_sub_entries(self.sub_nodes, sel)
            self._save_subscription_list()
            self._marshal(self._refresh_sub_table)
            dup = len(sel) - n_add
            msg = f"已加入订阅列表 {n_add} 个节点"
            if dup > 0:
                msg += f" (已有 {dup} 个重复跳过)"
            if len(self.sub_nodes) > SUB_MAX_NODES:
                msg += f"；⚠ 已超出内核入站上限 {SUB_MAX_NODES} 个, 多余节点不会分配端口"
            self._log("[订阅] " + msg + "。正在自动实检新加入节点…")
            status_lbl.configure(text=msg + "，正在自动实检…",
                                 text_color="#34d399")
            dlg.destroy()
            # 自动当场实检 (2026-11-25 bugfix): VPN Gate 节点 churn 极快,
            # 快照恢复的「可用」分类可能已失真数小时。加入那一刻就复查,
            # 失败节点立刻标「✗ 暂不可达」并联动测活快照, 不再把「刚选就
            # 连不上」推迟到 v2rayN 测延迟时才暴露。复用 _on_sub_precheck
            # (含 _sub_manual 写回 + last_probe_ok 落盘 + 快照双向同步)。
            try:
                self._on_sub_precheck()
            except Exception:
                pass

        btn_start = ctk.CTkButton(btns, text="＋ 加入订阅列表", width=150, height=34,
                                  corner_radius=8, font=(_FONT, 12, "bold"),
                                  fg_color="#4c1d95", hover_color="#5b21b6",
                                  text_color="#e0d7ff",
                                  command=_start)
        btn_start.pack(side="left", padx=(8, 0))

        def _copy_url():
            self.root.clipboard_clear()
            self.root.clipboard_append(self._sub_link_text())
            eng = getattr(self, "_mihomo", None)
            if eng and eng.is_running():
                status_lbl.configure(text="已复制订阅地址 (v2rayN「添加订阅」直接粘贴)",
                                     text_color=ACCENT)
            else:
                status_lbl.configure(text="订阅服务未启动, 复制的是提示文本", text_color="#fbbf24")

        btn_copy = ctk.CTkButton(btns, text="复制订阅地址", width=120, height=34,
                                 corner_radius=8, font=(_FONT, 12),
                                 fg_color="#0e7490", hover_color="#0891b2",
                                 command=_copy_url, state="normal")
        btn_copy.pack(side="left", padx=(8, 0))

    def _stop_expose(self, dlg=None):
        if getattr(self.core, "relay", None):
            try:
                self.core.relay.resume_sweep()
            except Exception:
                pass
        eng = getattr(self, "_mihomo", None)  # 可能从未启动过
        if eng:
            try:
                eng.stop_all()
            except Exception:
                pass
        if dlg:
            try:
                dlg.destroy()
            except Exception:
                pass
        self._log("[订阅] 内核已停止, vless 入站与防火墙规则已释放")

    # ------------------------------------------------------------------
    # 📡 订阅列表: 持久化 / 渲染 / 启停 / 换中转 / 增删 (UI 回写一律走 _marshal)
    # ------------------------------------------------------------------
    def _sub_url(self) -> str:
        """展示/复制用: 单个订阅 URL (v2rayN「添加订阅」直接粘这个)。"""
        eng = getattr(self, "_mihomo", None)
        if eng and eng.is_running():
            url = eng.subscription_url()
            if url:
                return url
            return eng.endpoint_summary()
        from .mihomo_engine import SUB_HTTP_PORT, primary_lan_ip
        return f"http://{primary_lan_ip()}:{SUB_HTTP_PORT}/sub (未启动)"

    def _save_subscription_list(self):
        from .core import save_client_config
        self.core.config.update(serialize_sub_config(
            self.sub_nodes, self.sub_relay_key, bool(self.sub_relay_enabled.get())))
        save_client_config(self.core.config)

    def _load_subscription_list(self):
        entries, relay_key, dropped, relay_enabled = restore_sub_config(
            getattr(self.core, "config", None))
        self.sub_nodes = entries
        self.sub_relay_key = relay_key
        try:
            self.sub_relay_enabled.set(relay_enabled)
        except Exception:
            pass
        self._sub_runtime = {}
        if dropped:
            self._log(f"[订阅] 已忽略 {dropped} 条无效/重复的历史订阅条目")
        if hasattr(self, "table_sub"):
            self._refresh_sub_table()

    def _relay_candidates_for_sub(self) -> List[Dict[str, Any]]:
        """亚太优先预排序 + 手选中转置顶; 超时候选剔除。"""
        relay = getattr(self.core, "relay", None)
        nodes = getattr(relay, "nodes", None) if relay else None
        candidates = []
        for n in nodes or []:
            try:
                ping = int(n.get("ping_ms", 9999))
            except (TypeError, ValueError):
                ping = 9999
            key = f"{n.get('address','')}:{n.get('port','')}"
            is_selected = bool(self.sub_relay_key and (key == self.sub_relay_key or str(n.get('name')) == self.sub_relay_key))
            # 过滤明显超时的死链 (ping >= 2000ms), 但手选中转必须无条件保留并置顶
            if ping < 2000 or is_selected:
                candidates.append(n)
        valid_keys = {f"{n.get('address','')}:{n.get('port','')}" for n in candidates}
        if self.sub_relay_key and self.sub_relay_key not in valid_keys:
            self.sub_relay_key = None
        return sort_relay_nodes_for_sub(candidates, self.sub_relay_key)

    def _sync_probe_stamp(self, results: Dict[str, Dict[str, Any]],
                          only_keys: Optional[set] = None) -> int:
        """实检结论 <-> 测活快照 双向同步 (2026-11-25 bugfix)。

        背景: 测活快照只写成功结果, 死节点的旧「可用」记录 7 天内一直被
        restore 恢复 → 主列表「✅ 可用 (N)」Tab 收录实测已死的节点 → 用户
        全加入订阅后实检 0/5, 抱怨「节点为何无法连接, 刚选的!」。

        * 失败且快照仍是 LV_OVPN -> 盖 dead 章: 不再靠旧记录装「可用」。
        * 成功且快照缺失/为 dead -> 写回 LV_OVPN: 闪烁低谷被误章的节点
          实检通过即恢复, 与「重测通过即更新」承诺闭环。
        * v3.4.4 免章保护: `relayed_only: True` (测活判「需中转可达」、实检
          只有直连通路失败) 的节点**不盖 dead 章** —— 它在测活时经中转握手
          成功过, 直连失败是订阅默认直连的预期行为, 不是节点死了。盖了章
          就等于把「刚测可用」的证据抹掉, 正是「刚测速可用→加入就不可达」
          误伤链的最后一环。
        条目 ts 刷新为本次实检时间。返回发生变化的条目数 (0 = 快照不可写)。
        """
        try:
            snap = VpnGateClientCore._load_probe_snapshot()
        except Exception:
            return 0
        now = time.time()
        changed = 0
        for k, r in results.items():
            if only_keys is not None and k not in only_keys:
                continue
            if r.get("relayed_only") and not r.get("ok"):
                continue  # 仅中转可达: 免章, 保留测活的 relayed 证据
            ent = snap.get(k)
            if r.get("ok"):
                ms = r.get("ms") or 9999
                # v3.4.4: 经中转复检通过的节点 conn_type 保持 relayed
                # (它没有直连通路, 标 direct 会让下次直连实检再次"冤枉"它)
                ct = "relayed" if r.get("relayed_only") else "direct"
                fresh = {"ts": now, "level": LV_OVPN, "conn_type": ct,
                         "probe_ms": ms, "tcp_ms": ms}
                if isinstance(ent, dict):
                    if ent.get("level") != LV_OVPN:
                        changed += 1
                    ent.update(fresh)
                else:
                    snap[k] = fresh
                    changed += 1
            else:
                if isinstance(ent, dict) and ent.get("level") == LV_OVPN:
                    ent["level"] = LV_DEAD
                    ent["ts"] = now
                    changed += 1
        if changed:
            try:
                VpnGateClientCore._save_probe_snapshot(snap)
            except Exception:
                return 0
        # 内存同步: core.nodes 的 conn_type 一并更新, 「✅ 可用 / ⛔ 不可用」
        # Tab 下次刷新立即生效 (不必等重启或重新测活)。
        try:
            for n in getattr(self, "core", None).nodes if getattr(self, "core", None) else []:
                nid = f"{n.get('ip')}:{n.get('port')}"
                if nid in results:
                    r = results[nid]
                    if r.get("ok"):
                        n["conn_type"] = "relayed" if r.get("relayed_only") else "direct"
                        n["real_ping_ms"] = r.get("ms") or 9999
                        n["probe_level"] = LV_OVPN
                        n["probe_reason"] = ("sub_precheck_relayed_ok"
                                             if r.get("relayed_only") else "sub_precheck")
                    else:
                        if r.get("relayed_only"):
                            # 仅中转可达: 保留 relayed 分类与原延迟证据, 不降级
                            n["probe_reason"] = "sub_precheck_relayed_only"
                        elif n.get("conn_type") in ("direct", "relayed"):
                            n["conn_type"] = "unreachable"
                            n["real_ping_ms"] = 9999
                            n["probe_reason"] = "sub_precheck_dead"
        except Exception:
            pass
        return changed

    def _sub_reach_info(self, key: str, entry: Optional[Dict[str, Any]] = None
                        ) -> Tuple[Optional[bool], str]:
        """节点可达性标注: 优先最近一次手动/启动实检, 其次内核 runtime。

        手动实检结果单独存 `_sub_manual`, 因为 `_poll_sub_status` 每 2 秒会用
        `runtime_snapshot()` 整体覆盖 `_sub_runtime`。
        持久化 (v3.3.1): 内存两处都没有时回退订阅条目自带的 last_probe_ok
        (随 config.json 落盘, 重启保留上次实检结论)。
        """
        for src in (self._sub_manual, self._sub_runtime):
            info = src.get(key) or {}
            if "reachable" in info:
                return info.get("reachable"), str(info.get("precheck") or "")
        if entry is not None and "last_probe_ok" in entry:
            ok = bool(entry.get("last_probe_ok"))
            when = ""
            try:
                ts = float(entry.get("last_probe_at") or 0)
                if ts > 0:
                    when = datetime.fromtimestamp(ts).strftime("%m-%d %H:%M")
            except Exception:
                pass
            if ok:
                return True, (f"✓ 实检可达 ({when})" if when else "✓ 实检可达")
            # v3.4.4: 仅中转可达 (测活经中转通、订阅直连不通) 不按死节点显示
            if bool(entry.get("last_probe_relayed")):
                return False, (f"⚠ 仅中转可达 ({when})" if when else "⚠ 仅中转可达 (直连)")
            return False, (f"✗ 暂不可达 ({when})" if when else "✗ 暂不可达")
        return None, ""

    def _refresh_sub_table(self):
        rows = []
        for e in self.sub_nodes:
            k = sub_entry_key(e)
            rt = self._sub_runtime.get(k) or {}
            state = str(rt.get("state") or "")
            reachable, pc = self._sub_reach_info(k, entry=e)   # 实检结论 (含持久化回退)
            if state == "up":
                status = f"✓ socks 入站 :{rt.get('vless_port', '-')}"
                row_state = "connected"
                # 入站在跑 ≠ 隧道可用: 内核的 openvpn 出站是按需拨号, 死节点照样
                # 能起 listener。实检说不可达就必须显式提醒, 否则用户只会看到 -1。
                if reachable is False:
                    status += f" · {pc or '✗ 节点暂不可达'}"
                    row_state = "medium"
            elif state == "starting":
                status = "… 内核下发中" + (f" · {pc}" if pc else "")
                row_state = "medium"
            elif state == "failed":
                status = "✗ " + str(rt.get("detail") or "入站失败")[:70]
                row_state = "dead"
            else:
                status = pc or "未启动"
                # v3.4.4: 「⚠ 仅中转可达」不是死节点, 不按 dead 渲染 (灰色误导)
                if pc.startswith("⚠"):
                    row_state = "medium"
                else:
                    row_state = "dead" if pc.startswith("✗") else "normal"
            proto = "UDP" if _sub_default_is_udp(e) else "TCP"
            added = datetime.fromtimestamp(
                float(e.get("added_at") or time.time())).strftime("%m-%d %H:%M")
            country = f"{e.get('country_flag', '🌐')} " + (
                e.get("country_name_cn") or e.get("country_name") or "")
            # 启动状态真实呈现: 连通则显示测出网延迟 (如 ✓ 连通 (244ms)), 手动停止显示 ⏹ 已停止, 绝不搞模糊的"就绪"
            warm_state = str(rt.get("warm_state") or "")
            warm_ms = rt.get("warm_ms")
            if warm_state == "ok":
                warm_text = f"✓ 连通 ({warm_ms}ms)" if warm_ms else "✓ 连通"
                row_state = "connected"
            elif warm_state == "stopped":
                warm_text = "⏹ 已停止"
                row_state = "dead"
            elif warm_state == "starting":
                warm_text = "⟳ 启动中"
                row_state = "medium"
            elif warm_state == "retry":
                warm_text = "⟳ 探测中"
                row_state = "medium"
            elif warm_state in ("unreachable", "failed"):
                warm_text = "✗ 未连通"
                row_state = "slow"
            else:
                warm_text = "—"
            rows.append({
                "key": k,
                "values": (country, k, proto, added, status, warm_text),
                "state": row_state,
                "sortv": (country, k, proto, float(e.get("added_at") or 0),
                          status, warm_text),
            })
        self.table_sub.set_rows(rows)
        self._rename_tab(2, TAB_SUBSCRIBE.format(n=len(self.sub_nodes)))
        try:
            url = self._sub_url()
            # v3.4.6 性能: URL 只在真变时才重建 readonly 输入框内容
            # (轮询每 2 秒 configure/delete/insert 纯白工)
            if getattr(self, "_sub_url_shown", None) != url:
                self._sub_url_shown = url
                self.entry_sub_addr.configure(state="normal")
                self.entry_sub_addr.delete(0, "end")
                self.entry_sub_addr.insert(0, url)
                self.entry_sub_addr.configure(state="readonly")
        except Exception:
            pass
        try:
            if not self.sub_relay_enabled.get():
                # 中转已手动关闭: 直连模式 (非默认)
                self.cb_sub_relay.set("🛰️ 订阅中转: 已关闭 (直连)")
                self.lbl_sub_relay.configure(text="直连模式: 仅直连可达的节点可用")
            elif self.sub_relay_key:
                self.cb_sub_relay.set(f"🛰️ {self.sub_relay_key}")
                self.lbl_sub_relay.configure(text=f"⚠ 手选: {self.sub_relay_key}")
            else:
                self.cb_sub_relay.set("🛰️ 订阅中转: 自动优选")
                self.lbl_sub_relay.configure(text="默认最优中转 (HK→TW→亚太)")
        except Exception:
            pass

    def _poll_sub_status(self):
        """每 2 秒从内核引擎同步运行状态 (仅内存, 不持久化)。"""
        try:
            eng = getattr(self, "_mihomo", None)
            if eng and eng.rows:
                runtime = eng.runtime_snapshot()
                if runtime != self._sub_runtime:
                    self._sub_runtime = runtime
                    self._marshal(self._refresh_sub_table)
        except Exception:
            pass
        finally:
            try:
                self.root.after(2000, self._poll_sub_status)
            except RuntimeError:
                pass

    def _on_sub_relay_toggled(self):
        """中转开关翻转: 持久化并在服务运行时重启内核使配置生效。"""
        on = bool(self.sub_relay_enabled.get())
        self._save_subscription_list()
        self._marshal(self._refresh_sub_table)
        self._log(f"[订阅] 中转 {'已启用 (下次启动/重启生效)' if on else '已关闭 -> 直连'}")
        eng = getattr(self, "_mihomo", None)
        if eng and eng.is_running():
            self._launch_engine(restart=True)

    def _on_sub_relay_selected(self, key: str):
        """独立订阅中转 key: 绝不调用 core.relay.select_manual 污染正式链路。"""
        if not key:
            return
        self.sub_relay_key = key
        self._save_subscription_list()
        self._marshal(self._refresh_sub_table)
        self._log(f"[订阅] 中转已切换为: {key} (下次启动/重启服务生效)")
        eng = getattr(self, "_mihomo", None)
        if eng and eng.is_running():
            self._launch_engine(restart=True)

    def _launch_engine(self, restart: bool = False):
        """后台线程调 mihomo 引擎 start(); 中转候选已在 GUI 侧做亚太优先预排序。"""
        if not self.sub_nodes:
            self._marshal(lambda: messagebox.showinfo(
                "订阅列表为空", "请先在 📡 订阅列表加入节点 (先测活, 再点『⇲ 暴露为订阅』)。"))
            return
        eng = self._engine()
        if restart:
            try:
                eng.stop_all(silent=True)
            except Exception:
                pass
            self._sub_runtime = {}
        nodes_snapshot = [dict(n) for n in self.sub_nodes]
        relays = self._relay_candidates_for_sub()
        relay_on = bool(self.sub_relay_enabled.get())
        if relay_on:
            tip = f"手选 {self.sub_relay_key} 置顶, " if self.sub_relay_key else ""
            self._log(f"[订阅] 中转模式 (默认): 全部节点经「{tip or '自动优选 '}」中转暴露, "
                      f"预排序 HK→TW→亚太→ping→speed, 共 {len(relays)} 个候选; "
                      f"实检也走中转通路 (与暴露形态一致)")
        else:
            self._log(f"[订阅] 直连模式 (中转已手动关闭): 启动前先做一轮实检, "
                      f"把已下线节点排到末尾")
        self._marshal(lambda: self.btn_sub_start.configure(
            state="disabled", text="⏳ 启动中..."))

        def _task():
            try:
                # 订阅运行期间必须暂停本地后台 sweep 测速切线, 防止中途换端口切线导致网络瞬间被掐断
                if getattr(self.core, "relay", None):
                    try:
                        self.core.relay.pause_sweep()
                    except Exception:
                        pass
                # v3.4.4: relayed 节点直连失败时用中转通路复检 (与手动实检同语义)
                relay_ep = None
                try:
                    if relay_on:
                        if not (self.core.relay and self.core.relay.is_ready):
                            self.core.relay.ensure_healthy()
                        if self.core.relay and self.core.relay.is_ready:
                            relay_ep = self.core.relay.socks()
                except Exception:
                    relay_ep = None

                # 智能自愈替补: 启动前实检，若发现有节点失活不可达，
                # 自动从可用节点池中挑选优质节点无感替补，确保下发到订阅列表的节点 100% 具备出网能力！
                current_nodes = [dict(n) for n in nodes_snapshot]
                from .mihomo_engine import precheck_nodes, node_key
                checked_nodes, pc_map = precheck_nodes(
                    current_nodes, timeout=3.5, on_log=self._log,
                    relay_proxy=relay_ep, drop_dead=False)

                dead_keys = {k for k, v in pc_map.items() if not v.get("ok")}
                candidate_pool = list(getattr(self.core, "nodes", []) or [])
                if not candidate_pool:
                    try:
                        cached = self.core.load_cached_nodes(max_age_secs=0)
                        candidate_pool = list(getattr(self.core, "nodes", []) or (cached.get("nodes", []) if isinstance(cached, dict) else []))
                    except Exception:
                        candidate_pool = []
                if dead_keys and candidate_pool:
                    existing_keys = {node_key(n) for n in current_nodes}
                    # 优先取已标记可达的节点，若无则从候选池挑选
                    alive_pool = [n for n in candidate_pool if isinstance(n, dict) and node_key(n) not in existing_keys]
                    alive_pool.sort(key=lambda n: (0 if n.get("is_alive") or n.get("conn_type") in ("direct", "relayed") else 1,
                                                   int(n.get("ping_ms") or 9999), -float(n.get("speed_mbps") or 0)))
                    replaced = []
                    p_idx = 0
                    for n in current_nodes:
                        nk = node_key(n)
                        if nk in dead_keys and p_idx < len(alive_pool):
                            rep = alive_pool[p_idx]
                            p_idx += 1
                            self._log(f"[订阅] 🔄 节点 {n.get('country_name_cn','')} | {nk} 暂不可达, 已自动替补为优质节点: {rep.get('country_name_cn','')} | {node_key(rep)}")
                            replaced.append(rep)
                        else:
                            replaced.append(n)
                    current_nodes = replaced
                    self.sub_nodes = list(current_nodes)
                    self._save_subscription_list()
                    # 立即同步刷新界面表格，替换掉死节点行，保证界面完全与实际启动的节点一致
                    self._marshal(self._refresh_sub_table)

                eng.on_failover = self._on_engine_failover
                res = eng.start(current_nodes, relay_nodes=relays,
                                relay_enabled=relay_on, precheck=False,
                                relay_probe_proxy=relay_ep,
                                candidate_pool=candidate_pool)

                def _done():
                    self.btn_sub_start.configure(state="normal", text="▶ 启动订阅服务")
                    self._sub_runtime = eng.runtime_snapshot()
                    pc = res.get("precheck") or {}
                    ok_n = sum(1 for v in pc.values() if v.get("ok"))
                    # 死亡印章 + 双向同步 (与 _on_sub_precheck 同源收口):
                    # 启动实检的结论同样联动「可用 (N)」Tab。
                    stamped = self._sync_probe_stamp(pc)
                    if stamped:
                        self._log(f"[订阅] 已同步测活快照: {stamped} 个节点分类已更新")
                    reach = (f"; 实检 {ok_n}/{len(pc)} 可达" if pc else "")
                    relay_word = "中转" if res.get("relay") else "直连"
                    self._log(f"[订阅] 内核已下发 {res['started']} 个 socks 入站 "
                              f"(失败/不支持 {res['failed']}, 跳过 {res['skipped']}, "
                              f"{relay_word}{reach}); {self._sub_url()}")
                    # v3.4.8: 订阅只暴露真出网节点 —— 明确告知用户判据与等待口径,
                    # 否则「入站全 up 却 v2rayN 0/5」无法解释。
                    self._log("[订阅] 仅「启动状态 ✓ 成功」(隧道真出网验证通过) 的节点会进订阅; "
                              "正在后台逐个预热, 等启动状态列出现 ✓ 后在 v2rayN 刷新订阅")
                    if pc and ok_n == 0:
                        self._log("[订阅] ⚠ 当前订阅里没有任何可达节点 —— 客户端测速将全是 -1。"
                                  "请回节点列表「⚡ 测活」后重新暴露订阅 (VPN Gate 节点变动极快)")
                    self._refresh_sub_table()
                self._marshal(_done)
            except Exception as e:
                self._log(f"[错误] 订阅服务启动失败: {e}")
                self._marshal(lambda: self.btn_sub_start.configure(
                    state="normal", text="▶ 启动订阅服务"))

        threading.Thread(target=_task, daemon=True, name="sub-start").start()

    def _on_engine_failover(self, port: int, old_node: Dict[str, Any], new_node: Dict[str, Any]):
        """槽位自愈替补回调: 更新 sub_nodes 并刷新 UI 表格与持久化。"""
        from .mihomo_engine import node_key
        old_k = node_key(old_node) if old_node else ""
        replaced = False
        for idx, n in enumerate(self.sub_nodes):
            if node_key(n) == old_k or sub_entry_key(n) == old_k:
                self.sub_nodes[idx] = new_node
                replaced = True
                break
        if not replaced:
            slot_idx = port - 30001
            if 0 <= slot_idx < len(self.sub_nodes):
                self.sub_nodes[slot_idx] = new_node
        self._save_subscription_list()
        self._marshal(self._refresh_sub_table)

    def _on_sub_precheck(self):
        """手动实检: 不启动内核, 只按 core 同源判据复查每个订阅节点当前可达性。

        存在的理由: 订阅条目的 probe_level/tcp_ms 来自抓取快照, 一小时后基本失真;
        而内核 openvpn 出站是按需拨号, `/proxies` 里 alive=True 也只代表静态标记,
        不代表隧道可用。唯一可信的是当场拨一次硬重置握手。
        """
        if not self.sub_nodes:
            self._marshal(lambda: messagebox.showinfo("订阅列表为空", "先加入节点再实检。"))
            return
        # v3.4.5 关键修复: 重入保护 —— 旧代码按钮只 disable 不防重入, 且
        # 「加入订阅自动实检」可与手动点击并发; 多个 precheck 线程 × 24 workers
        # 全握手并发 = 网络风暴, 加剧 GIL 争用 (卡死帮凶之一)。
        if getattr(self, "_sub_precheck_running", False):
            self._log("[订阅] 实检正在进行中, 请等当前一轮完成 (⏳ 实检中...)")
            return
        self._sub_precheck_running = True
        from .mihomo_engine import precheck_nodes, sub_status_text

        snapshot = [dict(n) for n in self.sub_nodes]
        self._marshal(lambda: self.btn_sub_check.configure(state="disabled",
                                                           text="⏳ 实检中..."))

        def _task():
            try:
                # v3.4.4: 测活判 relayed (需中转可达) 的节点用中转通路复检,
                # 不再被纯直连实检冤死; v3.4.6: 中转开关默认开启 —— 开着且就绪
                # 就用中转通路实检 (与暴露形态一致: 订阅本来就经中转暴露)。
                relay_ep = None
                try:
                    if self.sub_relay_enabled.get():
                        if not (self.core.relay and self.core.relay.is_ready):
                            self.core.relay.ensure_healthy()
                        if self.core.relay and self.core.relay.is_ready:
                            relay_ep = self.core.relay.socks()
                    if not relay_ep and self.sub_relay_enabled.get():
                        import socket
                        try:
                            _s = socket.create_connection(('127.0.0.1', 10808), timeout=0.3)
                            _s.close()
                            relay_ep = '127.0.0.1:10808'
                        except Exception:
                            pass
                except Exception:
                    relay_ep = None
                _ordered, results = precheck_nodes(snapshot, timeout=4.0,
                                                   on_log=self._log,
                                                   relay_proxy=relay_ep)
                # 存独立字段: _poll_sub_status 每 2 秒会用 runtime_snapshot() 整体覆盖
                # _sub_runtime, 手动实检结果若只写那里会立刻被冲掉
                self._sub_manual = {k: {"reachable": bool(r.get("ok")),
                                        "precheck": sub_status_text(r)}
                                    for k, r in results.items()}
                # 持久化: 可达结论写回订阅条目本身, 随 _save_subscription_list 落盘,
                # 重启后订阅行的实检状态保留 (用户未重新实检/移除则不清除)
                for e in self.sub_nodes:
                    k = sub_entry_key(e)
                    r = results.get(k)
                    if r is not None:
                        e["last_probe_ok"] = bool(r.get("ok"))
                        e["last_probe_at"] = time.time()
                        # v3.4.4: 仅中转可达单独标记 (持久化 + 回退显示区分 ⚠/✗)
                        e["last_probe_relayed"] = bool(
                            (not r.get("ok")) and r.get("relayed_only"))

                # 死亡印章 + 双向同步 (2026-11-25 bugfix): 实检 timeout 的节点把
                # 快照里 2 天前的旧「可用」记录盖成 dead (「可用 (N)」Tab 不再
                # 收录实测已死的节点); 实检通过但被旧 dead 章误伤的反向复通。
                stamped = self._sync_probe_stamp(results)
                if stamped:
                    self._log(f"[订阅] 已同步测活快照: {stamped} 个节点分类已更新 "
                              f"(失败不再显示「可用」, 重测通过即恢复)")

                self._save_subscription_list()

                def _done():
                    self.btn_sub_check.configure(state="normal", text="🔍 实检可达性")
                    self._refresh_sub_table()
                    # 同步主列表 (「可用 (N)」Tab 计数与成员随实检结论当场增减)
                    try:
                        self._refresh_tables()
                    except Exception:
                        pass
                    ok_n = sum(1 for v in results.values() if v.get("ok"))
                    if not results:
                        self._log("[订阅] 实检未产生结果")
                    elif ok_n == 0:
                        self._log(f"[订阅] 实检完成: 0/{len(results)} 可达 —— 节点已全部下线, "
                                  f"请刷新节点列表后重新暴露订阅")
                    else:
                        self._log(f"[订阅] 实检完成: {ok_n}/{len(results)} 个节点当前可达")
                self._marshal(_done)
            except Exception as e:
                self._log(f"[订阅] 实检失败: {e!r}")
                self._marshal(lambda: self.btn_sub_check.configure(
                    state="normal", text="🔍 实检可达性"))
            finally:
                # v3.4.5: 无论成功/失败/异常, 重入标志必须复位 (绝不让按钮永久锁死)
                self._sub_precheck_running = False

        threading.Thread(target=_task, daemon=True, name="sub-precheck").start()

    def _on_sub_start(self):
        self._launch_engine()

    def _on_sub_stop(self):
        self._stop_expose()
        self._sub_runtime = {}
        self._marshal(self._refresh_sub_table)

    def _on_sub_copy_url(self):
        """复制订阅地址 (单个 URL; v2rayN「添加订阅」直接粘贴即可整体导入)。"""
        text = self._sub_link_text()
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        if text.startswith("http"):
            n = len([l for l in self._mihomo.subscription_text().splitlines()
                     if l.startswith("socks://") or l.startswith("vless://")]) if getattr(self, "_mihomo", None) else 0
            self._log(f"[订阅] 已复制订阅地址 {text} (内含 {n} 个节点, v2rayN 自行解析)")
        elif text.startswith("socks://") or text.startswith("vless://"):
            n = len([l for l in text.splitlines() if l.startswith("socks://") or l.startswith("vless://")])
            self._log(f"[订阅] 订阅端点未就绪, 已退化为复制 {n} 条 socks:// 链接")
        else:
            self._log("[订阅] 服务未启动, 复制的是提示文本")

    def _on_sub_remove(self):
        keys = self.table_sub.get_selected_keys()
        if not keys:
            messagebox.showinfo("提示", "请在订阅列表中选中要移除的节点 (可 Ctrl/Shift 多选 1-N 个)")
            return
        eng = getattr(self, "_mihomo", None)
        if eng and eng.is_running():
            self._stop_expose()  # 运行中改动列表会与内核入站不一致, 先整体停止
        keyset = set(keys)
        before = len(self.sub_nodes)
        self.sub_nodes = [e for e in self.sub_nodes if sub_entry_key(e) not in keyset]
        removed = before - len(self.sub_nodes)
        self._save_subscription_list()  # 持久化同步: 移除后立即落盘
        self._sub_runtime = {}
        self._sub_manual = {k: v for k, v in self._sub_manual.items() if k not in keyset}

        # 移除后保留剩余选中行 (2026-11-25 bugfix): 之前刷新表格后 selection
        # 清空, 用户连删第二个节点时 get_selected_keys() 为空 → 弹「请先选中」
        # → 体感就是「不能移除」。剩余行 key = sub_nodes 里仍存在的选中键。
        keyset_all = {sub_entry_key(e) for e in self.sub_nodes}
        remaining = [k for k in keys if k in keyset_all]

        def _refresh_keep_sel():
            self._refresh_sub_table()
            tbl = self.table_sub
            for k in remaining:
                if tbl.tree.exists(k):
                    tbl.tree.selection_add(k)
            if remaining:
                try:
                    tbl.tree.see(remaining[0])
                except Exception:
                    pass
        self._marshal(_refresh_keep_sel)
        self._log(f"[订阅] 已移除 {removed} 个节点并保存: {', '.join(keys[:5])}"
                  + (f" 等 {removed} 个" if removed > 5 else ""))

    def _on_sub_clear(self):
        if not self.sub_nodes:
            return
        if getattr(self, "_mihomo", None) and self._mihomo.is_running():
            self._stop_expose()
        n = len(self.sub_nodes)
        self.sub_nodes = []
        self._sub_runtime = {}
        self._save_subscription_list()
        self._marshal(self._refresh_sub_table)
        self._log(f"[订阅] 已清空订阅列表 ({n} 个节点)")

    def _run_startup_doctor(self):
        def _task():
            try:
                from .doctor import format_report, run_full_check
                proxy = self.core.upstream_proxy if self.core.use_upstream_proxy else None
                results = run_full_check(include_proxy=proxy)
                text = format_report(results)
                self.root.after(0, lambda: self._log(t("doctor.log.header", report=text)))
                # v3.3: 已彻底移除 openvpn.exe/TAP 依赖 (mihomo 内核用户态隧道),
                # 不再弹「缺少 OpenVPN 核心」下载引导; 剩余体检项 (数据目录/
                # PySocks/上游代理) 失败仅记日志, 不打断启动。
            except Exception:
                pass  # 体检本身绝不阻塞启动
        threading.Thread(target=_task, daemon=True).start()

    def _on_nodes_loaded(self, data, from_cache: bool = False):
        nodes, countries = self.core.nodes, self.core.countries
        # 测活结果持久化恢复: 无论节点来自缓存还是网络刷新, 都按快照回填
        # conn_type/real_ping_ms (手动刷新节点列表 ≠ 清除测活结果);
        # 官方源后台合并完成后再回填一次 (_on_official_merged)
        restored = self.core.restore_probe_results()
        if restored:
            self._log(f"[持久化] 已恢复上次测活结果: {restored} 个节点保留分类 "
                      f"(重启/刷新不清除, 重新测活后更新)")
        if from_cache:
            self._log(t("fetch.log.cache"))
        else:
            self._log(t("fetch.log.success", n=len(nodes), c=len(countries)))
        if data.get("official_source_failed"):
            if self.core.relay.is_ready:
                self._log(t("fetch.log.official_fail"))
            else:
                self._log(t("fetch.log.official_skip"))
        self._update_status("disconnected", t("status.ready", n=len(nodes)))
        self._hide_loading()

        options = [t("toolbar.country_all")]
        for c in countries:
            flag = c.get("country_flag", "🌐")
            cn = c.get("country_name_cn", c.get("country_name", ""))
            code = c.get("country_code", "")
            cnt = c.get("alive_count", 0)
            options.append(f"{flag} {cn} ({code}) [{cnt}]")
        self.cb_country.configure(values=options)
        self.cb_country.set(t("toolbar.country_all"))
        self._filter_nodes()

        # 官方源节点始终后台刷新合并 (每次拉取后都重新拉官方实时快照,
        # 替换旧官方节点避免已下线节点残留); 失败不影响订阅节点使用。
        self._async_merge_official()  # 单飞标记防重复 (刷新路径已触发, 这里兼告缓存路径)

    # ------------------------------------------------------------------
    # VPN Gate 官方节点: 后台多轮重试 + 静默合并
    # ------------------------------------------------------------------
    def _async_merge_official(self):
        if self._official_merging:
            return
        self._official_merging = True
        self._log(t("official.bg.start"))
        self._set_progress(0.4, "[2/2] 正在经中转拉取官方 6 端点 (CSV+HTML)...")

        def _progress(msg):
            self._set_progress(0.6, f"[2/2] {msg}")

        def _task():
            try:
                nodes = self.core.fetch_official_nodes_blocking(
                    max_rounds=3, wait_relay_secs=30, progress_cb=_progress)
                added = self.core.merge_official_nodes(nodes) if nodes else 0
                self._marshal(lambda: self._on_official_merged(added))
            except Exception as e:
                self._log(t("fetch.log.error", err=e))
                self._set_progress(None, "")
            finally:
                self._official_merging = False

        threading.Thread(target=_task, daemon=True).start()

    def _on_official_merged(self, added: int):
        # 官方源是实时快照: 合并会整体换掉旧官方节点, 新节点不带测活分类;
        # 按快照回填仍在列节点的分类, 避免「可用」列表因后台刷新无声缩水
        restored = self.core.restore_probe_results()
        if restored:
            self._log(f"[持久化] 官方源合并后回填测活分类: {restored} 个节点")
        total = len(self.core.nodes)
        if added > 0:
            self._log(t("official.bg.merged", n=added, total=total))
            self._filter_nodes()
            self._set_progress(1.0, f"✓ 拉取完成: 官方新增/更新 {added} 个, 总量 {total} 个")
        else:
            self._log(t("official.bg.failed"))
            self._set_progress(None, f"官方源已同步 (总量 {total} 个)")
        self.root.after(4000, lambda: self._set_progress(None, ""))

    def _filter_nodes(self):
        selected = self.cb_country.get()
        keyword = self.entry_search.get().strip().lower()
        filtered = []
        for n in self.core.nodes:
            if selected and not selected.startswith("全部国家"):
                if f"({n.get('country_code', '')})" not in selected:
                    continue
            if keyword:
                hay = " ".join([n.get("ip", ""), str(n.get("port", "")),
                                n.get("country_name_cn", ""), n.get("country_name", ""),
                                n.get("operator", "")]).lower()
                if keyword not in hay:
                    continue
            filtered.append(n)
        self.displayed_nodes = filtered
        self._refresh_tables()
        self.lbl_stats.configure(text=t("toolbar.stats", shown=len(filtered),
                                        total=len(self.core.nodes)))
        # 自动同步当前选中节点 (确保所筛选即所选):
        # v3.4.1: 优先选「分类最优」节点 (direct > relayed > 未探测 > 不可用),
        # 让表格滚动定位到可用节点, 而不是滚到未测活的缓存首行 (源数据 ping_ms=1
        # 会正好入镜, 看起来像"可用列表混入了未测活节点"造成误读)。
        # 无任何测活数据时 min 结果与缓存首行一致, 行为不变。
        if self.displayed_nodes:
            first_node = min(self.displayed_nodes, key=self._classify_key)
            self.current_selected_node = first_node
            first_key = str(first_node.get("node_id") or f"{first_node.get('ip')}:{first_node.get('port')}")
            for table in getattr(self, "_tables", ()):
                table.select_key(first_key)

    # 直连/中转分类: 可直连优先, 其次需中转, 不可达最后
    _CONN_ORDER = {"direct": 0, "relayed": 1, "unreachable": 2}

    @staticmethod
    def _conn_label(n: Dict[str, Any]) -> str:
        ct = n.get("conn_type")
        if ct == "direct":
            return t("conn.direct")
        if ct == "relayed":
            return t("conn.relay")
        if ct == "unreachable":
            return t("conn.unreachable")
        return t("conn.none")

    def _classify_key(self, n: Dict[str, Any]):
        ct = n.get("conn_type")
        if ct == "direct":
            group = 0
        elif ct == "relayed":
            group = 1
        elif ct is None:
            group = 2  # 尚未探测
        else:
            group = 3  # 不可用
        ping = n.get("real_ping_ms", n.get("ping_ms", 999))
        return (group, ping if ping < 9999 else 99999, -float(n.get("speed_mbps", 0) or 0))

    def _refresh_tables(self):
        """展示层把 direct+relayed 合并为「✅ 可用」; 三态内核与统计日志不变。"""
        displayed = list(self.displayed_nodes)
        if any(n.get("conn_type") for n in displayed):
            displayed.sort(key=self._classify_key)

        direct_nodes = [n for n in displayed if n.get("conn_type") == "direct"]
        relayed_nodes = [n for n in displayed if n.get("conn_type") == "relayed"]
        unreach_nodes = [n for n in displayed if n.get("conn_type") == "unreachable"]

        groups = (
            (self.table_all, displayed, True),
            (self.table_direct, direct_nodes + relayed_nodes, False),  # 合并为「可用」
            (self.table_relay, relayed_nodes, False),  # 隐藏的第 4 张表, 仅维持 _tables 契约
            (self.table_unreach, unreach_nodes, False),
        )
        for table, nodes, show_conn in groups:
            table.set_rows([self._node_row(n, show_conn) for n in nodes])

        nd = len(direct_nodes)
        nr = len(relayed_nodes)
        nu = len(unreach_nodes)
        self._rename_tab(0, t("tab.all_n", n=len(displayed)))
        self._rename_tab(1, TAB_AVAILABLE.format(n=nd + nr))
        # Tab 2 文案由订阅视图 _refresh_sub_table 管理, 此处不再覆盖成「需中转」
        self._rename_tab(3, t("tab.unreachable", n=nu))

    def _rename_tab(self, index: int, text: str):
        """使用 CTkTabview 官方 rename() API 同步内部状态。

        关键: 必须用 tv._name_list[index] 取 old 名字, 而不是 list(_tab_dict.keys())[index]。
        因为 rename() 内部执行 _tab_dict[new] = _tab_dict.pop(old), pop 后再赋值
        会让新 key 加到字典末尾, 破坏 _tab_dict 的 key 顺序; 而 _name_list 是
        rename() 内部原地维护的 (_name_list[i] = new_name), 顺序始终正确。

        若用 _tab_dict.keys()[index] 取 old, 第二次 _rename_tab 会取到错位的 old,
        改错 tab, 导致 tab 名字与 frame 对应关系错乱 (例如 "可直连 (10)" 实际
        指向 table_relay, "需中转 (0)" 实际指向 table_direct), 用户看到三个 tab
        内容与标题计数完全不符。
        """
        try:
            tv = self.notebook
            old = tv._name_list[index]
            if old == text:
                return
            tv.rename(old, text)
        except Exception:
            pass  # 内部结构变化时静默降级 (仅影响计数显示)

    @staticmethod
    def _node_ping(n: Dict[str, Any]) -> int:
        p = n.get("real_ping_ms", n.get("ping_ms", 9999))
        try:
            return int(p)
        except (TypeError, ValueError):
            return 9999

    def _node_row(self, n: Dict[str, Any], show_conn: bool) -> Dict[str, Any]:
        flag_c = f"{n.get('country_flag', '🌐')} {n.get('country_name_cn', '')}"
        ip_port = f"{n.get('ip')}:{n.get('port')}"
        proto = str(n.get("protocol", "tcp")).upper()
        conn_str = self._conn_label(n)
        ping_val = self._node_ping(n)
        ping_str = f"{ping_val} ms" if ping_val < 9999 else t("col.ping_timeout")
        speed_mbps = float(n.get("speed_mbps", 0) or 0)
        speed_str = self._speed_meter(speed_mbps)
        uptime_str = f"{float(n.get('uptime_hours', 0) or 0):.1f} h"
        sessions = int(n.get("sessions", 0) or 0)
        sessions_str = str(sessions)
        operator_str = n.get("operator", "") or "-"

        state = "dead"
        if ping_val < 150:
            state = "fast"
        elif ping_val < 350:
            state = "medium"
        elif ping_val < 9999:
            state = "slow"
        if self.core.active_node and self.core.active_node.get("node_id") == n.get("node_id"):
            state = "connected"

        key = str(n.get("node_id") or f"{n.get('ip')}:{n.get('port')}")
        head = (flag_c, ip_port, proto)
        if show_conn:
            head = head + (conn_str,)
        values = head + (ping_str, speed_str, uptime_str, sessions_str, operator_str)
        # 供表头点击排序的数值向量 (与列一一对应)
        sortv_head = (flag_c, ip_port, proto)
        if show_conn:
            sortv_head = sortv_head + (self._CONN_ORDER.get(n.get("conn_type"), 3),)
        sortv = sortv_head + (ping_val, speed_mbps,
                              float(n.get("uptime_hours", 0) or 0), sessions, operator_str)
        return {"key": key, "values": values, "state": state, "sortv": sortv}

    @staticmethod
    def _speed_meter(mbps: float) -> str:
        if mbps <= 0:
            return "▱" * 8 + "  -"
        fill = max(1, min(8, int(round(mbps / 12.5))))
        return "▰" * fill + "▱" * (8 - fill) + f" {mbps:.1f}"

    def _on_tree_select_key(self, key: Optional[str]):
        if not key:
            return
        # 优先在全量节点池与当前展示列表中查找匹配节点
        pool = list(self.core.nodes) + list(self.displayed_nodes)
        for n in pool:
            if str(n.get("node_id") or f"{n.get('ip')}:{n.get('port')}") == key:
                self.current_selected_node = n
                return

    def _sort_by_ping(self):
        for table in self._tables:
            table.sort_by("ping", desc=False)

    def _sort_by_speed(self):
        for table in self._tables:
            table.sort_by("speed", desc=True)

    # ==================================================================
    # 测活全部节点 (用户点击触发, 科学严谨直连优先+中转兜底)
    # ==================================================================
    def _on_probe_all_nodes(self):
        """用户点击「测活全部节点」: 单轮中转测活 (UDP 回退直连)。"""
        if getattr(self, "_probing_in_progress", False):
            return
        targets = list(self.core.nodes)
        if not targets:
            messagebox.showinfo(t("dialog.title"), "当前节点列表为空，请先点击「刷新节点」拉取节点！")
            return

        self._probing_in_progress = True
        self.btn_probe_all.configure(state="disabled", text="⏳ 正在测活...")
        self._set_progress(0.01, f"正在启动全量节点单轮中转测活 (0/{len(targets)})...")

        last_ui_time = 0.0
        def _progress(frac: float, msg: str, _node: Optional[Dict[str, Any]]):
            nonlocal last_ui_time
            now = time.time()
            if now - last_ui_time >= 0.08 or frac >= 1.0 or frac <= 0.02:
                last_ui_time = now
                self._marshal(lambda: self._set_progress(frac, msg))

        def _worker():
            try:
                stats = self.core.classify_nodes(
                    targets,
                    progress_callback=_progress,
                    max_workers=16,
                    log_callback=self._log,
                    force=True
                )
                def _done():
                    nd = stats.get("direct", 0)
                    nr = stats.get("relayed", 0)
                    nu = stats.get("unreachable", 0)
                    total = stats.get("total", len(targets))
                    self._log(f"[测活] 单轮中转测活完成! 经中转 {nr} + UDP直连回退 {nd} "
                              f"+ 不可用 {nu} = 全部 {total}")
                    self._set_progress(1.0, f"✓ 单轮中转测活完成: 经中转 {nr} + UDP直连回退 {nd} "
                                           f"+ 不可用 {nu} = 全部 {total}")
                    self.btn_probe_all.configure(state="normal", text="⚡ 测活全部节点")
                    self._probing_in_progress = False
                    self._filter_nodes()
                    # 6秒后清除进度条提示文字
                    self.root.after(6000, lambda: self._set_progress(None, ""))
                self._marshal(_done)
            except Exception as e:
                self._log(f"[错误] 测活过程异常: {e}")
                def _fail():
                    self.btn_probe_all.configure(state="normal", text="⚡ 测活全部节点")
                    self._probing_in_progress = False
                    self._set_progress(None, "")
                self._marshal(_fail)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_classify(self, auto: bool = False):
        self._on_probe_all_nodes()

    # ==================================================================
    # 探活 / 测速
    # ==================================================================
    _ping_ui_pending = False

    def _schedule_ping_ui(self, done: int, total: int):
        """批量测延迟进度: 进度条实时, 表格 200ms 节流重绘。"""
        def _ui():
            try:
                self._set_progress(done / max(total, 1), f"{done}/{total}")
            except Exception:
                pass
        self._marshal(_ui)
        if self._ping_ui_pending:
            return
        self._ping_ui_pending = True
        def _fire():
            self._ping_ui_pending = False
            self._refresh_tables()
        try:
            self.root.after(200, _fire)
        except RuntimeError:
            self._ping_ui_pending = False

    def _on_batch_ping(self):
        targets = list(self.displayed_nodes)
        if not targets:
            messagebox.showinfo(t("dialog.title"), t("dialog.no_ping_target"))
            return
        proxy_desc = (t("classify.proxy.upstream", proxy=self.core.upstream_proxy)
                      if self.core.use_upstream_proxy else t("ping.log.proxy_direct"))
        self._log(t("ping.log.start", proxy=proxy_desc, n=len(targets)))
        self.btn_ping_all.configure(state="disabled")
        self._set_progress(0.0, "0/0")

        def _progress(done, total, node):
            self._schedule_ping_ui(done, total)

        def _worker():
            try:
                self.core.batch_ping(targets, progress_callback=_progress, max_workers=25)
            finally:
                def _done():
                    try:
                        self._log(t("ping.log.done"))
                        self.btn_ping_all.configure(state="normal")
                        self._set_progress(None, t("ping.progress.done"))
                        self._refresh_tables()
                        self._sort_by_ping()
                    except Exception:
                        pass
                try:
                    self.root.after(0, _done)
                except RuntimeError:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

    def _get_active_selected_node(self) -> Optional[Dict[str, Any]]:
        """获取当前激活 Tab 的选中节点; 若表格中选了行, 优先采用该行节点"""
        try:
            curr_tab = self.notebook.get()
            active_table = self.table_all
            if hasattr(self, "table_direct") and curr_tab.startswith("✅"):
                active_table = self.table_direct
            # tab_relay 现在是「📡 订阅列表」而非节点表, 不参与节点选中;
            # 「📡」前缀不会撞 ⚡/🔁/⛔ 的旧分支, 落回 table_all 后由
            # current_selected_node 兜底 (订阅表选行不写节点选中态)。
            elif hasattr(self, "table_unreach") and curr_tab.startswith(t("tab.unreachable")[:3]):
                active_table = self.table_unreach
            sel_key = active_table.get_selected_key()
            if sel_key:
                pool = list(self.displayed_nodes) + list(self.core.nodes)
                for n in pool:
                    if str(n.get("node_id") or f"{n.get('ip')}:{n.get('port')}") == sel_key:
                        self.current_selected_node = n
                        return n
        except Exception:
            pass
        if self.current_selected_node and self.current_selected_node in self.displayed_nodes:
            return self.current_selected_node
        if self.displayed_nodes:
            self.current_selected_node = self.displayed_nodes[0]
            return self.current_selected_node
        return self.current_selected_node

    def _on_single_ping(self):
        node = self._get_active_selected_node()
        if not node:
            messagebox.showinfo(t("dialog.title"), t("dialog.no_selected"))
            return
        self._log(t("ping.log.one_start", ip=node["ip"], port=node["port"]))

        def _task():
            eff = self.core.relay.socks() if self.core.relay.is_ready else None
            p = self.core.ping_node(node["ip"], int(node["port"]), proxy=eff)
            node["real_ping_ms"] = p
            def _ui():
                self._log(t("ping.log.one_result", ip=node["ip"], port=node["port"], ping=p))
                self._refresh_tables()
            self._marshal(_ui)

        threading.Thread(target=_task, daemon=True).start()

    def _on_speed_test(self):
        if self.core.connection_status == "connected" and self.core.active_node:
            node_desc = f"{self.core.active_node.get('country_flag', '')} {self.core.active_node.get('country_name_cn', '')} ({self.core.active_node.get('ip')})"
            mode_desc = "TUN 全局隧道" if self.proxy_mode.get() == "tun" else "系统代理隧道 (127.0.0.1:18119)"
            self._log(f"[测速] 正在启动住宅节点出口带宽吞吐量实测 [{node_desc} 经 {mode_desc}] (5秒下行采样)...")
        else:
            proxy_desc = (t("classify.proxy.upstream", proxy=self.core.upstream_proxy)
                          if self.core.use_upstream_proxy else t("ping.log.proxy_direct"))
            self._log(t("speed.log.start", proxy=proxy_desc))
        self.btn_speed_test.configure(state="disabled")
        self._set_progress(0.0, t("speed.text.running"))

        def _progress(mbps, elapsed):
            frac = min(elapsed / 5.0, 1.0)
            try:
                self.root.after(0, lambda m=mbps, e=elapsed, f=frac:
                                self._set_progress(f, t("speed.log.progress",
                                                        mbps=f"{m:.2f}", secs=f"{e:.1f}")))
            except RuntimeError:
                pass

        def _worker():
            try:
                node = self._get_active_selected_node() or (self.displayed_nodes[0] if self.displayed_nodes else {})
                if self.core.connection_status == "connected":
                    test_proxy = "http://127.0.0.1:18119" if self.proxy_mode.get() == "system" else None
                else:
                    test_proxy = "_AUTO_"
                mbps = self.core.test_node_speed(node, duration_secs=5, progress_callback=_progress, proxy=test_proxy)
                self._log(t("speed.log.done", mbps=f"{mbps:.2f}"))
                if mbps < 0.01:
                    self._log(t("speed.log.no_data"))
            except Exception as e:
                self._log(t("speed.log.error", err=e))
            finally:
                def _done():
                    try:
                        self.btn_speed_test.configure(state="normal")
                        self._set_progress(None, "")
                    except Exception:
                        pass
                try:
                    self.root.after(0, _done)
                except RuntimeError:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

    # ==================================================================
    # 连接控制
    # ==================================================================
    def _on_connect(self):
        if self._connecting:
            messagebox.showinfo(t("dialog.title"), t("dialog.connecting"))
            return
        mode = self.proxy_mode.get()
        node = self._get_active_selected_node()
        if not node:
            messagebox.showinfo(t("dialog.title"), t("dialog.pick_to_connect"))
            return

        use_relay = bool(self.relay_enabled.get())
        self._connecting = True
        self.btn_connect.configure(state="disabled")

        mode_name = "TUN 全局" if mode == "tun" else "系统代理"
        self._log(t("connect.log.prepare", mode=mode_name,
                    flag=node.get("country_flag", "🌐"),
                    country=node.get("country_name_cn", "未知"),
                    ip=node["ip"], port=node["port"]))
        self._log(t("connect.log.relay_on" if use_relay else "connect.log.relay_off"))

        def _task():
            try:
                if use_relay and not self.core.relay.is_ready:
                    url = self.entry_relay_url.get().strip() or DEFAULT_UPSTREAM_SUB_URL
                    self._log("[中转] 正在后台启动并就绪中转内核...")
                    if not self.core.relay.ensure_boot(url):
                        self._log("[错误] 中转节点启动失败或尚未就绪，请检查中转订阅")
                        def _show_warn():
                            messagebox.showwarning(
                                t("dialog.title"),
                                "中转节点尚未就绪 (请等待中转节点启动完毕或关闭『启用中转』开关直连)。"
                            )
                        self._marshal(_show_warn)
                        return

                self._teardown_tunnel()

                relay_desc = "经中转" if use_relay else "本机直连"
                self._log(f"[连接] 正在{relay_desc}拉起 mihomo 内核隧道至目标住宅节点 {node.get('country_flag', '🌐')} {node.get('country_name_cn', '')} ({node['ip']}:{node['port']})...")
                success = self.core.connect_node(node, log_callback=self._log,
                                                 status_callback=self._update_status,
                                                 use_relay=use_relay)
                if not success:
                    self._log("[错误] 内核隧道建立失败，已恢复网络")
                    self._teardown_tunnel()
                    return

                if mode == "tun":
                    # TUN 全局模式: 内核方案不写系统路由; 全局性由系统代理+内核 mixed 出口承担
                    set_system_proxy_disabled()
                    self._log(f"[TUN 全局] 隧道已建立，所有系统流量经 {node.get('country_flag', '🌐')} {node.get('country_name_cn', '')} ({node['ip']}) 出口出站")
                    self._update_status("connected", f"已连接: {node.get('country_flag', '🌐')} {node.get('country_name_cn', '')} ({node['ip']}) [TUN 全局]")
                else:
                    # 系统代理模式: 直接用内核 mixed 入站作为系统代理出口
                    # (旧方案绑定 TAP 网卡 IP 的 LocalHTTPProxy 已废弃 —— 无 TAP)
                    mixed_port = getattr(self.core, "conn_mixed_port", None)
                    if not mixed_port:
                        self._log("[错误] 内核 mixed 入站端口未知，系统代理无法设置。已断开并恢复网络")
                        self._teardown_tunnel()
                        return
                    ok, msg = set_system_proxy("127.0.0.1", mixed_port)
                    self._log(f"[系统代理] {msg} (内核 mixed 入站: 127.0.0.1:{mixed_port} -> 住宅节点: {node.get('country_flag', '🌐')} {node.get('country_name_cn', '')} {node['ip']})")
                    self._update_status("connected", f"已连接: {node.get('country_flag', '🌐')} {node.get('country_name_cn', '')} ({node['ip']}) [系统代理]")
            except Exception as e:
                logger.exception("连接异常")
                self._log(f"[错误] 连接异常: {e}")
                self._teardown_tunnel()
            finally:
                def _reset():
                    try:
                        if self.core.connection_status != "connected":
                            self.btn_connect.configure(state="normal")
                            self.btn_disconnect.configure(state="disabled")
                        else:
                            self.btn_connect.configure(state="disabled")
                            self.btn_disconnect.configure(state="normal")
                        self._connecting = False
                    except Exception:
                        pass
                try:
                    self.root.after(0, _reset)
                except RuntimeError:
                    pass

        threading.Thread(target=_task, daemon=True).start()

    def _teardown_tunnel(self):
        """断开内核隧道并恢复系统代理"""
        try:
            clear_system_proxy()
        except Exception:
            pass
        try:
            self.tun.stop_global(log_callback=self._log,
                                 status_callback=self._update_status)
        except Exception:
            try:
                self.core.disconnect(log_callback=self._log,
                                     status_callback=self._update_status)
            except Exception:
                pass

    def _on_disconnect(self):
        self._log(t("connect.log.disconnect"))

        def _task():
            try:
                self._teardown_tunnel()
                self._update_status("disconnected", t("status.not_connected"))
            except Exception:
                logger.exception("断开失败")
            finally:
                try:
                    self.root.after(0, self._refresh_tables)
                except RuntimeError:
                    pass

        threading.Thread(target=_task, daemon=True).start()

    def _on_elevate(self):
        if messagebox.askyesno(t("dialog.elevate_title"), t("dialog.elevate_msg")):
            if not run_as_admin(_frozen_relaunch_params()):
                messagebox.showwarning(t("dialog.title"), t("dialog.elevate_fail"))

    # ==================================================================
    # 退出
    # ==================================================================
    def _on_close(self):
        def _do_close():
            try:
                clear_system_proxy()
            except Exception:
                pass
            # 连接隧道 (mihomo 单节点内核) 清理
            eng = getattr(self.core, "_conn_engine", None)
            if eng is not None:
                try:
                    eng.disconnect_proxy()
                except Exception:
                    pass
            # mihomo 内核 (vless 入站) 清理: 停进程 + 删工作目录 + 撤防火墙规则
            if getattr(self, "_mihomo", None):
                try:
                    self._mihomo.stop_all(silent=True)
                except Exception:
                    pass
            try:
                self.core.shutdown_upstream()  # 停止内置 xray 中转内核
            except Exception:
                logger.exception("xray 清理失败")
            self.root.destroy()

        if self.core.active_process:
            if messagebox.askyesno(t("dialog.close_title"), t("dialog.close_msg")):
                try:
                    self._teardown_tunnel()
                except Exception:
                    logger.exception("退出清理失败")
                _do_close()
        else:
            _do_close()


def _frozen_relaunch_params() -> str:
    if IS_FROZEN:
        return ""
    import os
    return f'"{os.path.abspath(sys.argv[0])}"'


def run_gui():
    # 启动不再自动弹 UAC 提权 (2026-11-24 用户确认):
    #   📡 订阅列表走 mihomo 用户态内核, 不需要管理员; 系统代理模式也不需要。
    #   仅主 App 的 TUN 全局接管 / 路由残留修复才要提权 —— 由顶栏「⬆ 提权重启」
    #   按钮按需触发 (_refresh_admin_badge 在非管理员时会显示该按钮)。
    # 因此这里直接以普通权限启动, 避免每次双击都强制过一次 UAC。
    root = ctk.CTk()
    # 启动闪烁修复: 窗口先彻底隐藏 (withdraw), 同步应用 DWM 深色标题栏后再显示。
    try:
        root.withdraw()
    except Exception:
        pass
    app = VpnGateClientGUI(root)

    def _show_with_dark_titlebar():
        _dark_titlebar(root)
        try:
            root.deiconify()
            root.lift()
            root.focus_force()
        except Exception:
            pass
    root.after(30, _show_with_dark_titlebar)
    root.mainloop()
    return 0


def _dark_titlebar(root):
    """Win10/11 深色标题栏 (DWM), 失败静默跳过"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        value = ctypes.c_int(1)
        for attr in (20, 19):
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(value), 4) == 0:
                break
    except Exception:
        pass


if __name__ == "__main__":
    run_gui()
