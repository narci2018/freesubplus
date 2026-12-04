# GUI 改造只读调研报告（vpngateclient / gui.py）

> 调研目标：为用户已确认的 5 点简化设计（直连/中转合并为「可用」、全量经中转测活 + 亚太优先中转、暴露弹窗只加入订阅列表、主界面新增订阅列表视图、逻辑清爽）提供代码级改造依据。
> 本报告仅调研，未修改任何代码。所有行号基于当前工作区 `vpngateclient/vpngate_client/gui.py`（2321 行）及相关模块。

---

## 1. GUI 框架与主窗口组织

### 1.1 框架
- **CustomTkinter 6**（`import customtkinter as ctk`，gui.py:18），配合原生 `tkinter.ttk.Treeview`（经 `FancyTable` 封装，gui.py:28 导入，`fancy_table.py:44-119`）。
- 全局主题在模块导入时设定：深色 + blue（gui.py:87-88）；配色常量 gui.py:90-102；CJK 字体 `Microsoft YaHei UI` / 等宽 `Consolas`（gui.py:79-85）。
- 入口 `run_gui()`（gui.py:2275-2301）：Windows 下先尝试 UAC 提权重启（2278-2282），创建 `ctk.CTk()`（2283），`withdraw()` 避免闪烁（2284-2288），构造 `VpnGateClientGUI`（2289），30ms 后设深色标题栏并 `deiconify`（2291-2299），`mainloop()`（2300）。
- 主类 `VpnGateClientGUI`（gui.py:363-2265），标题 `t("app.title")`、几何 1240x800、最小 1040x680（gui.py:366-369）。

### 1.2 `_build_ui()` 布局（gui.py:419-727）
层级（全部 `pack`，**pack 顺序即 Z 序/空间分配关键**）：

| 区域 | 行号 | 组件 |
|---|---|---|
| `main` 根容器 | 420-421 | `CTkFrame`，fill=both expand=True，padx16 pady12 |
| `_top_holder` 顶部固定区容器 | 424-427 | header+mode+relay+toolbar，可由 `_sash_top` 拖动改高度（566-570），拖拽处理 755-780 |
| header 卡片 | 430-480 | 品牌、`status_badge`(442-446)、`admin_badge`(448-450)、`btn_elevate`(452-455)、订阅 URL 输入 `entry_sub_url`(460-464)、`btn_refresh`(465-469)、`btn_load_local`(476-480) |
| mode_bar | 483-507 | `tun`/`system` 模式按钮(493-501)、`lbl_mode_tip`(503-506) |
| relay_bar | 510-557 | `entry_relay_url`(519-524)、`btn_relay_update`(525-529)、`btn_relay_mode`(530-534)、`cb_relay_node = ScrollableRelayDropdown`(540-548)、`btn_relay_list`(549-554)、`lbl_relay_status`(555-557) |
| toolbar | 559-602 | 国家下拉 `cb_country`(574-580)、搜索 `entry_search`(584-589)、排序按钮(591-598)、`lbl_stats`(600-602) |
| `_sash_top` 拖动条 | 566-570 | 高度区分割 |
| `notebook = ctk.CTkTabview` | 605-617 | **4 个 Tab**：`tab_all`/`tab_direct`/`tab_relay`/`tab_unreach` |
| 4 张 FancyTable | 619-623 | `table_all/table_direct/table_relay/table_unreach`，`_tables` 元组固定为这 4 张 |
| `lbl_loading` 加载占位 | 625-629 | `place(in_=self.notebook)` 覆盖表格区（936-950） |
| `_log_sash` | 637-640 | 日志区上方拖动条 |
| action 动作条 | 643-696 | 连接/断开/测活/单节点测延迟/测速/`sw_relay` 开关/`btn_expose_sub`/进度条 |
| log_card | 700-716 | 日志标题 + 清空按钮 + `txt_log` CTkTextbox |
| **notebook.pack(最后)** | 718 | 吃剩余空间；注释 612-613、717 明确「日志与动作条先 pack 锁高，表格最后 pack」 |

> ⚠️ 布局红线：新增顶层组件必须插在 718 行 `notebook.pack()` **之前**；最稳妥是把订阅列表做成 notebook 内的一个 Tab，完全不碰 pack 顺序。

### 1.3 自定义下拉组件 `ScrollableRelayDropdown`（gui.py:105-360）
- 继承 `CTkFrame`，通过 `CTkToplevel` 弹出浮层 + `ttk.Treeview`（258-271）+ 搜索框（240-245），支持滚轮（274-280）、过滤（285-315）、单选回调（320-338）、点击外部/Esc 关闭（339-355）。
- 构造参数（117-122）：`get_nodes_fn` / `on_select_fn` / `selected_key_fn` —— **可直接复用于订阅列表视图里的「更换中转」选择器**，不必再写一套弹窗。

---

## 2. `_show_expose_dialog()` 完整结构（gui.py:1471-1580）

### 2.1 入口与数据来源
- 触发按钮：`btn_expose_sub`（gui.py:684-689，文字 `⇲ 暴露为订阅`，`command=self._on_expose_subscription`）。
- `_on_expose_subscription()`（1460-1469）：
  - 1461-1463：懒加载 `from .bridge import BridgeManager`；`if not hasattr(self, "_bridge"): self._bridge = BridgeManager(on_log=self._log)`。
  - 1464：`alive = self._alive_nodes()`。
  - 1465-1468：无判活节点 → messagebox 提示先测活。
  - 1469：`self._show_expose_dialog(alive)`。
- `_alive_nodes()`（1453-1458）：从 `self.core.nodes` 过滤 `conn_type in ("direct","relayed")`，按 `real_ping_ms` 升序（默认 9999）。
  - **这正是需求 1「合并为可用」的数据口径**：两种 conn_type 已被当成一个集合使用，UI 改文案/分组即可，无需改判活算法。

### 2.2 弹窗结构
| 元素 | 行号 | 说明 |
|---|---|---|
| `CTkToplevel dlg` | 1472-1477 | 780x560，`transient(self.root)` + `grab_set()`（模态）；`self._expose_dlg = dlg`（1483） |
| 标题 + 提示 | 1479-1490 | 标题含判活节点数；长文本解释隧道/订阅原理 |
| `list_wrap = CTkScrollableFrame` | 1493-1494 | 节点复选列表容器 |
| `vars_ = []` | 1495-1511 | 每个节点 `ctk.BooleanVar(value=False)`；每行一个 `CTkCheckBox`，文本 = 国旗+国家+`ip:port`+`[直连/中转]`+ping；`ct_txt` 由 `conn_type` 映射（1501-1502） |
| `btns` 按钮条 | 1513-1514 | — |
| `_sel_nodes()` | 1516-1517 | `[n for v, n in vars_ if v.get()]` |
| `_toggle_all()` | 1519-1522 | 全选/反全选 |
| 「全选 / 反全选」按钮 | 1524-1528 | — |
| 「停止暴露」按钮 | 1529-1532 | `command=lambda: self._stop_expose(dlg)` |
| `status_lbl` | 1533-1534 | 行内状态文本 |
| `_start()` | 1536-1561 | **当前直接启动订阅**（详见 2.3） |
| 「⚡ 启动订阅并解析节点」按钮 | 1563-1567 | `btn_start`，`command=_start` |
| `_copy_url()` | 1569-1574 | `f"http://{primary_lan_ip()}:18169/sub"` → 剪贴板 |
| 「复制订阅地址」按钮 | 1576-1580 | `btn_copy`，初始 `state="disabled"`，由 `_start` 成功后启用 |

### 2.3 `_start()` 内部（1536-1561）——改造重点
```
1537  sel = _sel_nodes()                      # 勾选节点 dict 列表
1538-1540  空选 -> messagebox 返回
1543  relay_nodes = None
1544  relay = getattr(self.core, "relay", None)
1545  if self.relay_enabled.get() and relay and getattr(relay, "nodes", None):
1546      relay_nodes = [n for n in relay.nodes if int(n.get("ping_ms", 9999)) < 9999]
1547  btn_start.configure(state="disabled")
1548  status_lbl.configure(text=f"启动中: {len(sel)} 条隧道...")
1550-1561  def _task():
1551      res = self._bridge.start(sel, relay_nodes=relay_nodes)   # ← 同步阻塞，放线程
1552-1553  lan = primary_lan_ip()
1554-1559  def _done(): 更新 status_lbl、btn_copy 解锁；经 self._marshal(_done) 回 UI 线程
1561  threading.Thread(target=_task, daemon=True).start()
```
- **`relay_nodes` 来源**：`core.relay.nodes`（中转订阅的全量节点 dict），仅过滤 `ping_ms < 9999`，**全量传入**（未选单条、未做亚太排序）。
- **`BridgeManager.start` 契约**（bridge.py:877-929）：`start(nodes, relay_socks=None, relay_nodes=None) -> {"started", "failed", "skipped"}`；内部 `stop_all` → `purge_bridge_state` → 预建网卡 → `BridgeRelay.ensure(relay_nodes)`（894-897）→ 逐节点建隧道（900-917）→ 启动订阅服务 + 防火墙（919-921）→ 常驻 `_refresh_loop`（923-924）。返回 dict 还有 `skipped`（UDP 节点，bridge.py:901-905）。
- `_stop_expose()`（1582-1592）：`self._bridge.stop_all()`（静默吞异常）、可选销毁弹窗、`_log("[订阅] 已停止...")`。
- 订阅 URL 常量：`bridge.py:34-35` `SUB_HOST, SUB_PORT = "0.0.0.0", 18169`、`SOCKS_PORT_BASE = 18190`；`primary_lan_ip()` 在 bridge.py:43-67。

---

## 3. Tab / 视图切换机制与「订阅列表」挂载点

### 3.1 机制
- 创建：`self.tab_x = self.notebook.add(t("tab.x"))`（gui.py:614-617），`CTkTabview.add()` 返回该 Tab 的 `CTkFrame` 容器，所有子控件 pack 到这个 frame。
- 切换：`self.notebook.get()` 返回当前 Tab **显示文本**（用于 gui.py:1973 `_get_active_selected_node`）；没有 `set()` 调用，用户点击切换。
- 动态改名：`_rename_tab(index, text)`（gui.py:1762-1782），必须用 `tv._name_list[index]` 取旧名（注释 1765-1774：CTkTabview.rename 内部会把 `_tab_dict` 的新 key 移到末尾，用 `_tab_dict.keys()[index]` 会改错 Tab）。当前调用点固定 `_rename_tab(0..3)`（1757-1760）。
- 文案集中：`texts.py:75-94` 的 `tab.*` / `conn.*` 键，`t()` 缺失键回退默认（texts.py:1-8），新增键安全。

### 3.2 挂载方案比较
| 方案 | 做法 | 影响面 | 建议 |
|---|---|---|---|
| A. 新增第 5 个 Tab | 在 617 行后 `add(t("tab.subscribe"))`，`_rename_tab(4, ...)` | `_get_active_selected_node` 的 3 个 `startswith` 前缀判断（1973-1980）不受影响（新 Tab 前缀 📡 与现有 🌐/⚡/🔁/⛔ 不同，落到 `table_all` 兜底）；`_top_natural_height` 只看 `_fixed_widgets[:4]`（763），Tab 区不在固定区，无影响 | 最安全，但 Tab 数量变成 5 个，且「需中转」Tab 与合并后的「可用」语义重复 |
| B. 复用 `tab_relay` 改造成订阅列表 | `tab_direct` 显示 direct+relayed 并改名「✅ 可用」；`tab_relay` 容器改放订阅表格 + 操作条，改名「📡 订阅列表」 | `_refresh_tables` 分组(1741-1752)、`_rename_tab(1/2)`(1758-1759)、`_get_active_selected_node` 中 `t("tab.relay")[:3]` 分支(1977-1978)自动失效并回退 `table_all`（可接受）。**无需动 `_tables` 元组、无需新增 Tab、不碰 pack 顺序** | **推荐**：同时满足需求 1（合并）与需求 4（订阅列表入口），改动最小、UI 最清爽 |

> 方案 B 关键：`_tables` 仍保持 4 张节点表的语义（table_all / 可用 / **原 table_relay 不再渲染节点** / 不可用）；订阅表 `table_sub` **绝不能加入 `_tables`**，因为 `_filter_nodes`（1705-1706）、`_sort_by_ping`（1846-1848）、`_sort_by_speed`（1850-1852）、`_schedule_ping_ui`（1930）都会遍历 `_tables`，会把订阅表当节点表刷掉。

---

## 4. 节点列表数据来源与刷新机制

| 来源 | 代码 | 机制 |
|---|---|---|
| 本地缓存（启动秒开） | `_async_bootstrap` 965-1014 → `_load_nodes` 983-997 | `core.load_cached_nodes(sub_url)`（985）；命中 → `_on_nodes_loaded(data, from_cache=True)`；未命中 → `_async_refresh_nodes` |
| 订阅源拉取 | `_async_refresh_nodes` 1354-1379 | `core.fetch_nodes(url, wait_official_secs=0)`（1368）→ `_on_nodes_loaded` + `_async_merge_official`（1370） |
| 本地 Hub 直读 | `_async_load_local_hub` 1381-1448 | `GET http://127.0.0.1:18168/api/residential/nodes.json`（1398）；去重(1413-1421)→写 `core.nodes/countries/metadata`(1422-1434)→`core._save_nodes_cache`(1437)→`_on_nodes_loaded`(1438)；失败回退订阅源(1440-1444) |
| 官方源合并 | `_async_merge_official` 1646-1668 / `_on_official_merged` 1670-1679 | `core.fetch_official_nodes_blocking` + `core.merge_official_nodes`，单飞标记 `_official_merging` |
| 测活结果 | `_on_probe_all_nodes` 1857-1907 → `core.classify_nodes` | 后台线程，写回每个 node dict：`conn_type` / `real_ping_ms` / `probe_level` / `probe_reason` / `tcp_ms`（core.py:1738-1748, 1864-1879）；完成后 `_filter_nodes()`(1895) 重绘 |
| 快照增量 | core.py:1694-1712 | `PROBE_SNAPSHOT_TTL=600s`，TTL 内复用判活结果，不重复探测 |
| 过滤/渲染 | `_filter_nodes` 1681-1706 → `_refresh_tables` 1735-1760 | 按国家+关键字过滤到 `self.displayed_nodes`，4 张表分别填 `FancyTable.set_rows`，`_rename_tab` 更新计数 |

- **线程安全范式**：后台线程只调 `self._marshal(fn)`（1016-1026）把 UI 回调投进 `queue.Queue`，主线程 `_drain_ui_queue`（1028-1043，每 150ms 最多消化 60 个）执行；`_safe`（1045-1050）吞异常。新增订阅列表的所有后台回调必须走 `_marshal`。
- 另有少量路径直接用 `self.root.after(0, ...)`（如 `_on_probe_all_nodes` 1898、`_async_load_local_hub` 等），属历史写法，新代码建议统一 `_marshal`。

---

## 5. 可复用组件清单

| 组件 | 位置 | 订阅列表可复用途 |
|---|---|---|
| `self._log(text)` | 857-884 | 线程安全日志，自动时间戳 + 错误/成功着色 + 800 行裁剪；桥接 `on_log=self._log` 已在用 |
| `_set_progress(frac,text)` / `lbl_progress` / `progressbar` | 918-931 / 691-696 | 启动订阅时的进度提示（也可仅用状态标签） |
| `_update_status(status,text)` / `status_badge` | 889-916 / 442-446 | 全局状态；可增加「订阅中」文案 |
| `FancyTable` | fancy_table.py:44-155 | `set_rows` / `clear` / `get_selected_key` / `select_key` / `sort_by` 完整可用；`state` 支持 fast/medium/slow/dead/connected/even/odd/hover/connected_node（108-114）。行契约见 gui.py:1792-1827：`{"key","values","state","sortv"}` |
| `ScrollableRelayDropdown` | gui.py:105-360 | 订阅视图内「更换中转」选择器（传 `core.relay.nodes_sorted()` / `on_select_fn=self._on_sub_relay_selected`） |
| `_open_relay_node_dialog` | 1192-1299 | **不要直接复用**：其 `_pick`（1278-1287）调用 `core.relay.select_manual(k)`，会改正式链路的全局中转；订阅中转需要独立选择状态 |
| `_wire_relay_ui_hooks` / `_refresh_relay_ui` / `_on_relay_nodes_changed` | 1055-1121 / 1074-1085 | 中转指标变动时同步刷新订阅视图的中转标签（订阅视图可注册一次轻量刷新） |
| `BridgeManager.status_lines()` | bridge.py:1045-1052 | 每条隧道 `✓/…/✗ state ip=... socks=127.0.0.1:1819x`，可直接喂订阅表/日志做状态展示 |
| `core.config` + `save_client_config` | core.py:115-134，CONFIG_FILE=constants.py:50 | 订阅列表持久化（新增 `subscription_nodes` / `sub_relay_key` 键，`DEFAULT_CONFIG` 合并逻辑 `{**DEFAULT_CONFIG, **data}` 保证旧配置兼容） |

---

## 6. 最小改动方案与接口契约

### 6.1 数据契约（建议）
```python
# 订阅列表条目 = 节点 dict 的快照副本（bridge 直接消费 ovpn_config/ip/port/country 字段）
SubscriptionEntry = {
    "node_id": str,            # f"{ip}:{port}"，作为 FancyTable 的 key / 去重键
    "ip": str, "port": int,
    "protocol": str,           # 仅展示；bridge.is_udp_node() 以 ovpn_config 的 proto 为准
    "ovpn_config": str,        # 必带，桥接建隧道用
    "country_flag": str, "country_name_cn": str,
    "real_ping_ms": float, "speed_mbps": float,  # 加入时刻的指标快照（展示用）
    "added_at": float,         # time.time()
}
# 持久化：core.config["subscription_nodes"] = List[SubscriptionEntry]
#         core.config["sub_relay_key"] = Optional[str]   # 用户手选中转（address:port，node_key）
# 运行时（不持久化）：self._sub_runtime[key] = {"state":..., "socks_port":..., "tunnel_ip":...}
```
- 与 `bridge.start()` 的接口：直接传 `list(self.sub_nodes)`（完整节点 dict），bridge 只需 `ip/port/ovpn_config/country_*`（bridge.py:181-197, 900-917）。
- 与 `node_key`（upstream_nodes.py:799-800，用 `address:port`）不同，住宅节点无 `address` 字段，统一用 `ip:port` 作 key（与 core.py:1699、gui.py:1704/1842 一致）。

### 6.2 需要新增的方法（建议放 gui.py:1582 `_stop_expose` 附近）
| 方法 | 职责 / 关键调用 |
|---|---|
| `_load_subscription_list()` | 从 `self.core.config.get("subscription_nodes", [])` 恢复 `self.sub_nodes`，`_marshal(self._refresh_sub_table)` |
| `_save_subscription_list()` | 写 `core.config["subscription_nodes"/"sub_relay_key"]` → `save_client_config(core.config)` |
| `_refresh_sub_table()` | 用 `self.sub_nodes` + `self._sub_runtime` 生成行，`self.table_sub.set_rows(...)`；更新 Tab 计数与订阅地址输入框 |
| `_sub_url()` | `f"http://{primary_lan_ip()}:18169/sub"`（与 1570-1571 同源） |
| `_relay_candidates_for_sub()` | 需求 2 核心：`core.relay.nodes` 过滤 `ping_ms<9999`，排序 `(0 if 香港/台湾/亚太 else 1, ping_ms, -speed_mbps)`；若 `sub_relay_key` 命中则提到首位；返回 list |
| `_on_sub_relay_selected(key)` | 记录 `self.sub_relay_key`、保存配置、更新标签；**不调用** `core.relay.select_manual`（避免污染主链路） |
| `_on_sub_start()` | 校验非空 → 后台线程：`res = self._bridge.start(list(self.sub_nodes), relay_nodes=self._relay_candidates_for_sub())` → `_marshal` 回写状态/日志 |
| `_on_sub_stop()` | 复用 `_stop_expose` 的 `bridge.stop_all()` 逻辑，刷新状态 |
| `_on_sub_remove()` | 删除选中 key（运行中执行先 stop_all 再删，避免列表与隧道不一致）→ 保存 → 刷新 |
| `_on_sub_clear()` | 清空列表（同上停止）→ 保存 → 刷新 |
| `_on_sub_copy_url()` | 与 1569-1574 同逻辑，服务视图的地址输入框/按钮 |
| `_poll_sub_status()` | 可选：`root.after(2000, ...)`，只要 `bridge.is_running()` 就从 `_bridge.tunnels`（state/socks_port/tunnel_ip）刷新 `_sub_runtime`；窗口关闭自动停 |

### 6.3 既有方法改动清单（按文件顺序）
1. **gui.py `__init__`（363-390）**：新增 `self.sub_nodes: List[Dict[str,Any]] = []`、`self.sub_relay_key: Optional[str] = None`、`self._sub_runtime: Dict[str,Dict] = {}`；在 `_build_ui()` 之后（390 后）调用 `_load_subscription_list()`；`after` 启动轮询（可选）。
2. **gui.py `_build_ui`（604-623）**：按方案 B 把 `tab_direct` 文案改「✅ 可用」，把 `tab_relay` 容器改造成订阅视图：
   - 新建 `self.table_sub = FancyTable(self.tab_relay, columns=[国家/地址/协议/延迟/状态/Socks 端口], on_select=self._on_sub_tree_select, font_family=_FONT)`（`pack(fill="both", expand=True)`），**不加入 `_tables`**。
   - 在 `table_sub` 上方 pack 操作条：`启动订阅 / 停止订阅 / 更换中转 / 复制订阅地址 / 移除 / 清空` + 中转标签 + 订阅地址只读 Entry。
   - 复用 `ScrollableRelayDropdown` 做「更换中转」。
3. **gui.py `_refresh_tables`（1735-1760）**：`direct+relayed` 合并喂 `table_direct`；`table_relay` 不再由节点表填充（改由 `_refresh_sub_table` 管理）；`_rename_tab(1, t("tab.available", n=nd+nr))`、`_rename_tab(2, t("tab.subscribe", n=len(self.sub_nodes)))`；索引 0/3 不变。
4. **gui.py `_show_expose_dialog`（1471-1580）**：`_start()`（1536-1561）改为 `_add_to_list()`：把 `sel` 逐条 `dict(n)` 追加到 `self.sub_nodes`（按 `ip:port` 去重）→ `_save_subscription_list()` → `_marshal(self._refresh_sub_table)` → `_log("[订阅] 已加入订阅列表 N 个（未启动）")` → `dlg.destroy()` + 提示去订阅列表页。**删除** `self._bridge.start(...)` 调用、`relay_nodes` 计算（1543-1546）、`btn_copy` 启用逻辑；「停止暴露」按钮（1529-1532）改为「关闭」（或移除，`_stop_expose` 方法保留给订阅视图）。
5. **gui.py `_get_active_selected_node`（1970-1995）**：无需改逻辑；建议把 `t("tab.relay")[:3]` 分支（1977-1978）删掉或改注释，避免与新 Tab 文案语义错配（删除后落到 table_all 兜底，行为安全）。
6. **gui.py `_on_close`（2228-2265）**：现有 `bridge.stop_all(silent=True)`（2241-2245）已覆盖订阅服务清理，**无需改动**；可在关闭前顺手 `_save_subscription_list()`（若每次变更已保存则非必需）。
7. **texts.py（75-104）**：新增 `tab.available` / `tab.subscribe` / `sub.*` 文案键；旧 `tab.direct`/`tab.relay` 键保留兼容（`t()` 回退安全）。
8. **bridge.py（bridge.py:479）**：`BridgeRelay.ensure` 当前仅 `sorted(relay_nodes, key=ping)`，**未做亚太优先**。两种落地方式：
   - **零风险（推荐）**：在 GUI 的 `_relay_candidates_for_sub()` 预排序，bridge 收到的 list 已按「香港/台湾/其他亚太 → ping → speed」排好；bridge 逻辑不动。
   - 或改 `bridge.py:479` 排序键并引入 `is_hk_node`（upstream_nodes.py:795）/ 新增 TW/APAC 正则；影响 AUTH_FAILED 轮换顺序，需重跑桥接测试。
9. **core.py `classify_nodes`（1650-1909）**：需求 2「全部节点经中转测活」属于另一调研范围；GUI 侧契约不变——仍读 `conn_type`/`real_ping_ms`。提示：core.py:1848-1856 对 UDP 节点有回退直连逻辑，桥接侧 `is_udp_node`（bridge.py:186-197）会跳过 UDP 节点，「测活可用」与「可加入订阅」可能是两个不同集合，订阅视图需标注/过滤（加入弹窗可只列 TCP 节点）。

### 6.4 与 bridge 的交互契约（保证不踩历史坑）
- `bridge.start()` **必须在后台线程调用**（gui.py:1550-1561 现有范式）；返回 `{"started","failed","skipped"}`（bridge.py:929）。
- 删除节点 / 停止订阅时调用 `stop_all()`（bridge.py:1032-1043）会停专用中转 xray（28150）；下次 `start()` 用 `relay_nodes` 重新选线，属预期行为。
- 订阅地址只用 `primary_lan_ip()`（bridge.py:43）+ 18169，**绝不写 127.0.0.1**（用户红线）。
- 不新增任何 `taskkill /IM`、路由删除、防火墙规则代码；桥接内部清场已限定 `aura_bridge` cmdline + tunbrN（bridge.py:137-174）。
- `core.relay`（正式链路，sweep 每 ~6s 换 xray）**不得**直接传给 `bridge.start(relay_socks=...)`；必须走 `relay_nodes=` 让 `BridgeRelay` 起独立静态实例（bridge.py:420-426, 894-897）。

---

## 7. 风险控制：不破坏现有测活 Tab

1. **保持 `_tables` 元组不变**（gui.py:623）；订阅表独立变量。否则 `_filter_nodes`/`_sort_by_ping`/`_sort_by_speed` 会污染订阅表，且测活表格的选中同步（1705-1706）会失效。
2. **保持 `_rename_tab` 索引 0..3 的含义**（gui.py:1757-1760）；方案 B 只换文案，不换索引；若必须新增第 5 Tab，严格用 `_name_list[index]`（1762-1782 的注释是历史 bug 教训）。
3. **不修改 `core.classify_nodes` 与 `_on_probe_all_nodes`**（gui.py:1857-1907）的执行链；需求 1 只是展示层合并，判活数据模型（`conn_type` 三态）继续保留，统计日志（1891-1892）仍输出三分类，避免掩盖真实探测语义。
4. **`_get_active_selected_node`（1970-1995）的前缀匹配**：新 Tab 文案若以 `⚡`/`🔁`/`⛔` 开头会误判 active table；用 `📡`/`✅` 等独立 emoji。
5. **pack 顺序**：不新增顶层 pack 调用；订阅 UI 全在 Tab frame 内。
6. **结构性编辑后自检**：项目历史多次出现「编辑方法块截断相邻方法」事故（bridge.py 的 `running` property / `_refresh_loop`），改完 gui.py 后建议 `dir(VpnGateClientGUI)` 断言 `_on_probe_all_nodes`/`_refresh_tables`/`_show_expose_dialog`/`_on_close` 等关键方法齐全，再跑 `py -3 -m py_compile gui.py` 与 GUI 冒烟。
7. **验证边界**：静态/单元验证只能覆盖算法与契约；真实 GUI 行为（新 Tab 渲染、按钮可点、桥接启动、订阅地址可拉取）必须在用户本机确认（与既有「未打包扩展/GUI 需用户实测」结论一致）。

---

## 8. 一句话总结
GUI 是 CustomTkinter 单类结构，`_build_ui()` 一次性 pack 出「顶部卡片 + 4 Tab FancyTable + 动作条 + 日志」；暴露弹窗目前**直接**调 `BridgeManager.start(sel, relay_nodes=core.relay.nodes 全量过滤)`。最小改造是：把 `tab_direct` 改为「可用」承接 direct+relayed、把 `tab_relay` 容器改造成订阅列表（内含独立 FancyTable + 启动/停止/换中转/复制/删除按钮），弹窗 `_start()` 改为「加入列表」，由订阅视图统一调用 `bridge.start()` 并传入 GUI 预排序的亚太优先中转候选；全程保持 `_tables` 与 pack 顺序不变，测活 Tab 零改动。
