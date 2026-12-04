# AuraApp GUI「📡 订阅列表」改造 · 实现与验收记录

日期：2026-11-24
唯一产品代码改动：`vpngateclient/vpngate_client/gui.py`
改前备份：`vpngateclient/vpngate_client/gui.py.bak_sublist`

## 改了什么

按用户确认的 5 点简化设计（方案 B）落地：

1. **直连/中转合并为「✅ 可用」**：`tab_direct` 承接 `direct_nodes + relayed_nodes`；`_get_active_selected_node` 以 `✅` 前缀选表。不碰 `core.classify_nodes` 三态数据模型与测活链。
2. **复用 `tab_relay` 容器做「📡 订阅列表」**：独立 `FancyTable(self.table_sub)` + 启动/停止/换中转/复制地址/移除/清空按钮 + 只读订阅地址栏。`table_relay` 保留为第 4 张节点表对象但 `pack_table=False`（不显示），`_tables` 仍恰好 4 张、不含订阅表。`notebook.pack()` 仍在 `_build_ui()` 最后，pack 顺序未变。
3. **暴露弹窗只加入列表**：`_start()` 改为 `add_sub_entries()` + `_save_subscription_list()` + 刷新订阅表 + 日志提示「请到 📡 订阅列表启动服务」，不再直接 `bridge.start()`。按钮文案改「＋ 加入订阅列表」。
4. **订阅列表主界面管理**：启动/停止走独立 `_launch_bridge()`（后台线程调 `bridge.start()`）；增删节点以 `ip:port` 为 key，保存完整 node dict（含 `ovpn_config`）+ `added_at`，持久化到 `core.config["subscription_nodes"]` / `["sub_relay_key"]`。
5. **中转隔离 + 亚太优先预排序**：订阅视图用独立 `ScrollableRelayDropdown` + `_on_sub_relay_selected` 只写 `sub_relay_key`，**不调用 `core.relay.select_manual()`**，不污染正式链路；候选排序 = 手选置顶 → 香港 → 台湾 → 其他亚太 → ping 升序 → speed 降序。UDP 节点显式跳过（以 `ovpn_config` 的 `proto` 为准）。
6. **红线保持**：所有后台回调走 `_marshal`；未碰网络/路由/防火墙/DNS/系统代理/UAC；未改 `core.py`、`bridge.py`、`texts.py`。

纯逻辑函数抽到模块级便于单测：`sub_entry_key` / `make_sub_entry` / `add_sub_entries` / `serialize_sub_config` / `restore_sub_config` / `sub_relay_region_priority` / `sort_relay_nodes_for_sub`。

## 验收结果

| 项 | 命令/方式 | 结果 |
|---|---|---|
| 语法编译 | `py -3 -X utf8 -m py_compile gui.py core.py bridge.py` | `EXITCODE=0` |
| `dir(VpnGateClientGUI)` 方法完整性 | 26 个关键方法断言 | `DIR_MISSING= []`，`EXITCODE=0` |
| AST 方法完整性（防截断） | `ast.parse` 统计类方法 | `AST_METHOD_COUNT= 84`，`AST_MISSING= []` |
| `_tmp_sublist_test.py` | 未开始写，按用户要求跳过（不为新写测试脚本再花时间） | N/A |

## 未覆盖项（需用户本机确认）

- 真实 GUI 交互：Tab 显示、订阅表增删/选中、按钮状态切换。
- 隧道实际启动/停止、看门狗重启、换中转是否真正重建。
- 订阅地址（LAN IP:18169/sub）能否被局域网 v2rayN 拉取。
- 以上均需在用户本机跑 GUI/打包产物确认；本轮按用户要求未做 GUI 冒烟、未启动 exe、未跑真隧道/E2E、未触发 UAC、未碰网络。

## 状态

源码改动完成，静态验收全绿。未提交、未打包。可进入打包环节。
