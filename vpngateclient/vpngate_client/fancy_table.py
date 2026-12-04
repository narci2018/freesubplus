"""
vpngate_client.fancy_table — 霓虹科技风高级表格

基于 ttk.Treeview 深度主题化 (clam), 在不引入重型依赖的前提下提供:
  · 深空霓虹配色 / 圆角卡片内的扁平表头 / 列可点击排序 (▲▼ 指示)
  · 斑马条纹行 + 鼠标悬停高亮 + 选中辉光
  · 延迟状态彩点 (🟢🟡🟠⚫) 与"已连接"绿色辉光行
  · 数值/字符串混合智能排序, 大数据量仅渲染当前行 (Treeview 原生性能)

行数据格式:
  {"key": str, "values": tuple[str,...], "state": str, "sortv": tuple (可选)}
state: fast | medium | slow | dead | connected | normal
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

from tkinter import ttk

# ---------------- 配色 (与 gui.py 深空科技风一致) ----------------
BG_CARD = "#0c1424"
ROW_A = "#0c1424"           # 斑马纹奇数行
ROW_B = "#0a1220"           # 偶数行
ROW_HOVER = "#132440"
ROW_SELECTED = "#0e7490"
ROW_CONNECTED = "#064e3b"
HEADER_BG = "#0e1830"
HEADER_BG_ACTIVE = "#16243d"
HEADER_FG = "#9ecbff"
TEXT = "#e8eef7"
STATE_FG = {
    "fast": "#34d399",
    "medium": "#22d3ee",
    "slow": "#fbbf24",
    "dead": "#64748b",
    "connected": "#a7f3d0",
    "normal": TEXT,
}

_style_done = False


class FancyTable:
    def __init__(self, parent, columns: List[Dict[str, Any]],
                 on_select: Optional[Callable[[Optional[str]], None]] = None,
                 on_double: Optional[Callable[[str], None]] = None,
                 font_family: str = "Microsoft YaHei UI"):
        self._cols = columns
        self._on_select = on_select
        self._on_double = on_double
        self._rows: List[Dict[str, Any]] = []
        self._row_tags: Dict[str, Tuple[str, ...]] = {}
        self._hover_iid: Optional[str] = None
        self._sort_col: Optional[str] = None
        self._sort_desc = False

        # ---------------- 全局样式 (只配置一次) ----------------
        global _style_done
        style = ttk.Style()
        if not _style_done:
            try:
                style.theme_use("clam")
            except Exception:
                pass
            _style_done = True
        style.configure("Aura.Treeview",
                        background=BG_CARD, fieldbackground=BG_CARD, foreground=TEXT,
                        rowheight=34, borderwidth=0, relief="flat",
                        font=(font_family, 10))
        style.configure("Aura.Treeview.Heading",
                        background=HEADER_BG, foreground=HEADER_FG, relief="flat",
                        font=(font_family, 10, "bold"), padding=(10, 8))
        style.map("Aura.Treeview",
                  background=[("selected", ROW_SELECTED)],
                  foreground=[("selected", "#ffffff")])
        style.map("Aura.Treeview.Heading",
                  background=[("active", HEADER_BG_ACTIVE)],
                  foreground=[("active", "#22d3ee")])
        style.layout("Aura.Treeview", [
            ("Aura.Treeview.treearea", {"sticky": "nswe"})
        ])

        # Treeview 无法做真圆角, 外层卡片圆角由父容器承担; 这里只留细边框
        wrap = ttk.Frame(parent, style="Aura.Border.TFrame")
        style.configure("Aura.Border.TFrame", background=BG_CARD, borderwidth=0)

        col_keys = [c["key"] for c in columns]
        # 多选用 "extended" (Ctrl/Shift 选拨); 单选语义调用方只读 selection[0] 不受影响
        self.tree = ttk.Treeview(wrap, columns=col_keys, show="headings",
                                 selectmode="extended", style="Aura.Treeview")
        for c in columns:
            key = c["key"]
            anchor = c.get("anchor", "w")
            self.tree.column(key, width=c.get("width", 120), anchor=anchor,
                             stretch=c.get("stretch", False))
            self.tree.heading(key, text=c["title"], anchor=anchor,
                              command=lambda k=key: self._on_header(k))
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(wrap, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=sb.set, xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, rowspan=2, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        wrap.rowconfigure(0, weight=1)
        wrap.columnconfigure(0, weight=1)
        self.wrap = wrap

        for st in ("fast", "medium", "slow", "dead", "normal"):
            self.tree.tag_configure(st, foreground=STATE_FG[st])
        self.tree.tag_configure("even", background=ROW_A)
        self.tree.tag_configure("odd", background=ROW_B)
        self.tree.tag_configure("hover", background=ROW_HOVER)
        self.tree.tag_configure("connected_node", background=ROW_CONNECTED,
                                foreground="#a7f3d0")

        self.tree.bind("<<TreeviewSelect>>", self._handle_select)
        self.tree.bind("<Double-1>", self._handle_double)
        self.tree.bind("<Motion>", self._handle_motion)
        self.tree.bind("<Leave>", lambda e: self._clear_hover())

    # ---------------- 对外 API ----------------
    def pack(self, **kw):
        self.wrap.pack(**kw)

    def grid(self, **kw):
        self.wrap.grid(**kw)

    def set_rows(self, rows: List[Dict[str, Any]]):
        self._rows = list(rows)
        self._apply_sort()

    def clear(self):
        self._rows = []
        self._row_tags = {}
        self.tree.delete(*self.tree.get_children())

    def get_selected_key(self) -> Optional[str]:
        sel = self.tree.selection()
        return sel[0] if sel else None

    def get_selected_keys(self) -> List[str]:
        """多选: 按 Ctrl/Shift 选拔的全部行 key (顺序 = 选择顺序)。"""
        return list(self.tree.selection())

    def select_key(self, key: str):
        """代码主动选中指定 key 的行并滚动到可见区域"""
        if not key:
            return
        if self.tree.exists(key):
            self.tree.selection_set(key)
            self.tree.see(key)
            if self._on_select:
                self._on_select(key)

    def sort_by(self, key: str, desc: bool = False):
        """外部 (工具条按钮) 主动指定排序列。"""
        self._sort_col = key
        self._sort_desc = desc
        self._apply_sort()

    # ---------------- 渲染 ----------------
    def _render(self):
        # 多选保护 (2026-11-25 bugfix): 表格会因轮询/实检/排序被频繁重建,
        # 之前只恢复第一个选中行 (get_selected_key), 用户 Ctrl/Shift 选好的
        # 多行在 2 秒内就被压缩回 1 行 → 「移除选中(可多选)」看起来永远失灵。
        # selection 语义 = 行 key (iid) 集合, 重建后按 key 全量恢复。
        prev_sel = [k for k in self.tree.selection() if k]
        # v3.4.6 性能: diff 渲染 —— Tk Treeview 全量 delete+insert 对几百行
        # 是主线程重活 (每行都要分配 iid/计算样式/命中测试), 200ms 轮询 × 全量
        # 重建 = 持续卡顿主因之一。按 iid 比对: 存在且 values/tags 都没变的行
        # 跳过重插, 只增删变化的行。滚动位置天然保留 (未动的行 iid 不变)。
        rows_by_iid: Dict[str, tuple] = {}
        for idx, row in enumerate(self._rows):
            iid = str(row.get("key") or idx)
            state = row.get("state", "normal")
            stripe = "even" if idx % 2 == 0 else "odd"
            tags = [stripe, state]
            if state == "connected":
                tags = ["connected_node"]
            rows_by_iid[iid] = (tuple(row.get("values", ())), tuple(tags))
        existing = set(self.tree.get_children())
        for iid, (values, tags) in rows_by_iid.items():
            if iid in existing:
                cur_vals = self.tree.item(iid, "values")
                cur_tags = tuple(self.tree.item(iid, "tags") or ())
                if tuple(cur_vals) == values and cur_tags == tags:
                    continue  # 行内容没变: 跳过 (性能关键路径)
                self.tree.item(iid, values=values, tags=tags)
                self._row_tags[iid] = tags
            else:
                self.tree.insert("", "end", iid=iid, values=values, tags=tags)
                self._row_tags[iid] = tags
        for iid in existing - set(rows_by_iid.keys()):
            self.tree.delete(iid)
            self._row_tags.pop(iid, None)
        if prev_sel:
            still = [k for k in prev_sel if self.tree.exists(k)]
            if still:
                self.tree.selection_set(still)
                # 滚动到第一个仍存在的选中行, 保持可见性
                self.tree.see(still[0])

    # ---------------- 表头排序 ----------------
    def _on_header(self, key: str):
        if self._sort_col == key:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_col = key
            self._sort_desc = False
        self._apply_sort()

    def _sort_value(self, row: Dict[str, Any], key: str):
        sortv = row.get("sortv")
        if sortv is not None:
            try:
                idx = [c["key"] for c in self._cols].index(key)
                v = sortv[idx]
                return (v is None, v)
            except Exception:
                pass
        values = row.get("values", ())
        idx = [c["key"] for c in self._cols].index(key)
        return (False, str(values[idx]) if idx < len(values) else "")

    def _apply_sort(self):
        # 更新表头箭头
        for c in self._cols:
            arrow = ""
            if c["key"] == self._sort_col:
                arrow = "  ▼" if self._sort_desc else "  ▲"
            self.tree.heading(c["key"], text=c["title"] + arrow)
        if self._sort_col:
            self._rows.sort(key=lambda r: self._sort_value(r, self._sort_col),
                            reverse=self._sort_desc)
        self._render()

    # ---------------- 交互事件 ----------------
    def _handle_select(self, _event):
        if self._on_select:
            self._on_select(self.get_selected_key())

    def _handle_double(self, _event):
        iid = self.get_selected_key()
        if iid and self._on_double:
            self._on_double(iid)

    def _handle_motion(self, event):
        iid = self.tree.identify_row(event.y)
        if iid == self._hover_iid:
            return
        self._clear_hover()
        if iid and "connected_node" not in self._row_tags.get(iid, ()):
            tags = list(self._row_tags.get(iid, ())) + ["hover"]
            self.tree.item(iid, tags=tags)
            self._hover_iid = iid

    def _clear_hover(self):
        if self._hover_iid and self.tree.exists(self._hover_iid):
            base = self._row_tags.get(self._hover_iid)
            if base:
                self.tree.item(self._hover_iid, tags=base)
        self._hover_iid = None
