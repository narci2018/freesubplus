# `core.py` / `upstream_nodes.py` 只读调研报告

> 目标：为「暴露为订阅」简化设计（直连/中转合并为「可用」、全部节点经中转测活、中转亚太优先、订阅列表可手动更换中转、桥接使用独立中转）提供代码级事实与最小改动契约。
>
> 性质：**只读调研**。产品代码未做任何修改。行号基于当前工作区源码（`vpngateclient/vpngate_client/`）。

---

## 0. 结论速览

1. **`conn_type` 目前只是展示/排序/统计字段，不是连接决策字段。** 真正决定连不连中转的是 GUI 的 `use_relay` 手动开关；主连接前会 `pause_sweep()` 再取 `relay.socks()`，避免 sweep 换端口掐断握手（`core.py:2236-2258`）。因此「合并可用」优先是展示层改造，不应重写三态数据模型。
2. **`classify_nodes()` 返回三态**：`direct/relayed/unreachable`，外加 `total/trustworthy`（`core.py:1907-1913`）。GUI 的 `_alive_nodes()` **已经**把 `direct + relayed` 合并为一个集合并按 `real_ping_ms` 排序（`gui.py:1453-1458`），所以「需求 1：合并为可用」的最小实现是 Tab/文案与表格展示层，不是探测内核。
3. **「全部节点经中转测活」要分两层理解**：
   - 展示层全量可用：现状已具备数据基础（上条）。
   - 真的把所有节点都经中转探测：`classify_nodes()` 第一轮直连（`core.py:1714-1768`）要改成先取中转代理再统一探测，但这对 **UDP 节点不可行**——`ENABLE_UDP_ASSOCIATE_PROBE=False`（`core.py:230`），UDP + 代理在 `_probe_once()` 直接拒绝（`core.py:1243-1250`）。UDP 只能保留直连降级/诊断，或明确排除出订阅。
4. **中转订阅数据源没有结构化国家字段**：分享链接解析只产出 `name/address/port/protocol/net/tls/sni` 等（`upstream_nodes.py:150-259`），没有 `country_code/country`。现只有按 `name` 识别香港的正则 `_HK_RE` / `is_hk_node()`（`upstream_nodes.py:790-796`）与 `node_score()` 给 HK `+50`（`upstream_nodes.py:803-810`）。亚太优先需要在预排序层新增「香港/台湾/其他亚太」判定，不能依赖现有字段。
5. **测活中转与桥接中转已经隔离**：正式链路 `LOCAL_SOCKS_PORT`（默认 28080，见 `XrayManager.start()` 的 `base_port` 逻辑 `upstream_nodes.py:396-405`）；测活 worker 28110/28120（`upstream_nodes.py:1225`）、gate 28190（`upstream_nodes.py:1273`）；桥接专用 28150（`bridge.py:501`）。`BridgeRelay` 明确不能用 `core.relay`，因为 sweep 会重启 xray/RST 掐断隧道握手（`bridge.py:419-426`）。因此订阅列表手动换中转**绝不能**复用 `core.relay.select_manual()`。
6. **桥接侧已过滤 UDP**：`is_udp_node()` 以 `ovpn_config` 的 `proto` 指令为准（`bridge.py:186-197`），`BridgeManager.start()` 跳过 UDP 节点（`bridge.py:901-905`）。所以「测活可用」与「可加入订阅」是两个集合，加入订阅时必须显式过滤/标注 UDP。

---

## 1. `core.py` 探测层事实

### 1.1 可用性判据：`ProbeResult` 只认 OpenVPN 硬重置

- 质量等级常量：`LV_OVPN, LV_TLS, LV_TCP, LV_DEAD = "ovpn", "tls", "tcp", "dead"`（`core.py:209`）。
- `ProbeResult` 定义于 `core.py:242-270`；`ok` 属性仅在 `level == LV_OVPN` 时为真（`core.py:263-265`，注释亦见 `core.py:245`）。`tls/tcp` 只是诊断标签，不是可用判据。
- 统一判据 `_probe_once()`（`core.py:1219-1340`）：构造 14 字节 `P_CONTROL_HARD_RESET_CLIENT_V2` 包（构造说明 `core.py:1186-1195`），收到 `0x40`（`P_CONTROL_HARD_RESET_SERVER_V2`）才算可用（`core.py:1223-1224`）。
- 协议差异：TCP 的 opcode 在第 3 字节（`core.py:1337` 附近），UDP 的 opcode 在首字节（`core.py:1266` 附近）。
- UDP + 代理默认拒绝：`ENABLE_UDP_ASSOCIATE_PROBE = False`（`core.py:230`），`_probe_once()` 代理分支在 UDP 时直接拒绝（`core.py:1243-1250`）。
- 有界重试：`probe_node()`（`core.py:1342-1361`）在 `_probe_once()` 之上做失败分类与有限次数重试。
- 前置检查：中转金丝雀 `_relay_canary()`（`core.py:1364-1411`）、黑洞自检 `_self_test()`（`core.py:1414-1463`）。
- 指纹视角：`_effective_proto()` 与 `_node_transport()` 都以 `ovpn_config` 内的 `proto` 指令为准（`core.py:1596-1609`）；订阅源的 `protocol` 字段不可信（存在标 `tcp` 实际 `proto udp` 的节点）。

### 1.2 `classify_nodes()` 流程与 `conn_type` 写入点

- 主流程 `classify_nodes()`：`core.py:1650-1913`。
- 快照复用：`core.py:1706` 附近读取探测缓存，避免重复探测。
- 第一轮直连：`core.py:1714-1768`，成功写 `conn_type="direct"`（`core.py:1742/1746`），并标记 `probe_level=LV_OVPN`（`core.py:1708`）。
- 取中转代理：`core.py:1780-1792`；无中转时的处理：`core.py:1794-1813`，写 `unreachable`（`core.py:1801`）。
- 金丝雀失败：`core.py:1815-1835`，写 `unreachable`（`core.py:1823`）。
- 中转轮：`core.py:1844-1890`；成功默认写 `conn_type="relayed"`（`core.py:1870-1875`），其中 UDP 回退直连写 `conn_type="direct"`（`core.py:1856` 与 `1870-1875`）；失败写 `unreachable`（`core.py:1878`）。
- 返回值统计：`direct/relayed/unreachable/total/trustworthy`（`core.py:1907-1913`）。
- 主连接保护：连接前 `pause_sweep()`，再读 `relay.socks()`（`core.py:2236-2258`），防止 sweep 重启 xray 使 SOCKS 端口变化、掐断 OpenVPN 握手。

**判定**：`conn_type` 的消费者是 GUI 的分组、排序与统计；连接路径由 `use_relay` 开关与 `core.connect()` 决定，二者不是同一数据源。合并展示不应改三态内核。

---

## 2. GUI 统计、排序与展示字段

- 四个 Tab 创建：`gui.py:614-623`；表格工厂 `_make_table(show_conn)`：`gui.py:730-747`（`show_conn` 控制是否显示连接类型列）。
- 已合并的可用集合：`_alive_nodes()`（`gui.py:1453-1458`）取 `direct + relayed`，按 `real_ping_ms` 排序。
- 暴露弹窗仍按直连/中转分组显示：`gui.py:1501-1507` 附近。
- 排序辅助：`_CONN_ORDER`（`gui.py:1709` 附近），`_conn_label()`（`gui.py:1712-1720`），`_classify_key()`（`gui.py:1722-1733`）。
- 表格刷新：`_refresh_tables()`（`gui.py:1735-1760`）。
- 行数据：`_node_row(n, show_conn)`（`gui.py:1792-1827`）。
- 测活统计日志：`gui.py:1880-1892`。
- 手选中转对话框 `_open_relay_node_dialog()`：`gui.py:1192`，内部会调用 `core.relay.select_manual()`，**会污染正式链路中转**，订阅列表不要复用。

**判定**：需求 1「合并可用」可以只改 Tab 文案/表格与统计展示，保留 `classify_nodes()` 三态；需求 3「订阅列表」建议复用 `tab_relay` 容器但使用独立表格，**不要**把订阅表加入 `_tables`（`_filter_nodes`、`_sort_by_ping`、`_sort_by_speed`、`_schedule_ping_ui` 都会遍历 `_tables`，会把订阅表当节点表刷掉）。

---

## 3. 中转数据源：国家信息与亚太优先

- 中转订阅解析：`upstream_nodes.py:150-259` 产出节点字典字段为 `name/address/port/protocol/net/tls/sni` 等，**无 `country_code/country/region`**。
- 现成的地域识别只有香港：`_HK_RE`（`upstream_nodes.py:790`）、`is_hk_node()`（`upstream_nodes.py:795-796`，按 `name` 搜索）。
- 现成评分：`node_score()`（`upstream_nodes.py:803-810`），HK `+50`。
- `RelayManager.nodes_sorted()`（`upstream_nodes.py:949-956`）当前是 HK 优先；`quick_pick()`（`upstream_nodes.py:958-976`）、`_switch_active()`（`upstream_nodes.py:979-991`）、`select_manual()`（`upstream_nodes.py:993-1006`）、`set_auto_mode()`（`upstream_nodes.py:1008-1018`）构成中转选择 API。
- sweep 链路：`start_sweep()`（`upstream_nodes.py:1129-1153`）、`_sweep_worker()`（`upstream_nodes.py:1177-1302`）、`pause_sweep()/resume_sweep()`（`upstream_nodes.py:1305-1313`）。

**判定与建议**：

- 「香港/台湾/其他亚太」不能靠现有结构化字段，需要在传给桥接前做**预排序判定**：`name` 关键词（香港/HK/Hong Kong、台湾/TW/Taiwan 等）→ 其他亚太关键词或 IP 归属兜底 → `ping_ms` → `speed`。
- 手选中转置顶：订阅列表用独立 `sub_relay_key`，预排序时把用户选中的节点提到首位；不要写 `core.relay.select_manual()`。
- 不建议改 `BridgeRelay.ensure()` 的排序（`bridge.py:479` 目前仅按 `ping_ms`），因为它服务于 AUTH_FAILED 轮换语义；亚太优先级应放在 GUI → `bridge.start(relay_nodes=...)` 之前。

---

## 4. 测活中转 vs 桥接中转：隔离证据

- `XrayManager`：`upstream_nodes.py:306` 起；`start(node, base_port=None)`（`upstream_nodes.py:396-405`），`base_port` 优先，probe tag 用 28100，否则用 `LOCAL_SOCKS_PORT`（正式链路，默认 28080）。
- 测活 worker：`upstream_nodes.py:1225`，`base_port=28100 + wid * 10`，即 28110/28120。
- gate：`upstream_nodes.py:1273`，`base_port=28190`。
- 桥接：`bridge.py:501`，`self._mgr.start(node, base_port=28150)`。
- `BridgeRelay`（`bridge.py:419-426`）注释明确不能用 `core.relay`：sweep 会重启 xray、RST 断隧道握手；锁为 `RLock`（`bridge.py:434`）以支持 `rotate()` 内调用 `ensure()`。
- `rotate()`：`bridge.py:440-460`；`ensure()`：`bridge.py:462-522`，三重过滤（TCP 预筛 1.2s、xray 就绪、8.8.8.8:443 TLS 金丝雀），最多 10 候选；`socks()`：`bridge.py:524-528`。
- `BridgeManager.start(nodes, relay_nodes=...)`：`bridge.py:877-929`，同时给 `relay_socks` 与 `relay_nodes` 时优先后者（`bridge.py:882-883/893-896`）。
- AUTH_FAILED 后轮换中转并两阶段重建全部隧道：`bridge.py:931-974`。
- UDP 跳过：`is_udp_node()`（`bridge.py:186-197`）在 `BridgeManager.start()` 中被调用（`bridge.py:901-905`）。

**判定**：端口与实例隔离已存在，订阅列表换中转只需在 GUI 侧维护候选列表并整体传给 `bridge.start(relay_nodes=...)`；不能改动/复用测活中转实例。

---

## 5. 「全量经中转测活」的可行性与改动点

若严格按需求让所有节点都经中转测活，最小核心改动点是 `classify_nodes()`：

1. `core.py:1714-1768` 的第一轮直连改为：先取中转代理（`core.py:1780-1792` 的逻辑前移），对所有 TCP 节点走代理路径；不再以直连成功作为首选分类。
2. `core.py:1844-1890` 的中转轮成为主路径；`conn_type` 语义简化为 `relayed/unreachable`，或保留 `direct` 仅表示 UDP 降级诊断。
3. `core.py:1243-1250` 的 UDP+代理拒绝无法绕过，除非重新实现 UDP ASSOCIATE 判据（当前明确关闭）。因此要么保留 UDP 直连降级（`core.py:1856`），要么在订阅加入时按 `is_udp_node()` 排除。
4. GUI 统计（`gui.py:1880-1892`）和 Tab 文案（`texts.py:78-80`，conn 文案 `91-94`）随之改为「可用/不可用」，不要再展示「可直连/需中转」二分。

**更稳妥的路线**：保持 `classify_nodes()` 三态与现有判活链不动，只在 GUI 展示层合并（`_alive_nodes()` 已具备），并在「加入订阅列表」时做两件事：① 过滤 UDP；② 按亚太优先预排序中转候选。这样既满足「可用」展示，又不冒 UDP 判据与三态统计回归的风险。

---

## 6. 最小改动方案与接口契约（建议）

### 6.1 数据与状态

- `core.config["subscription_nodes"]`：订阅列表条目数组，每项保存完整节点快照，key 用 `ip:port`，**必须带 `ovpn_config`**（桥接建隧道直接消费）。
- `core.config["sub_relay_key"]`：订阅列表当前手选中转的 key，独立于正式链路 `core.relay`。
- 运行时：`sub_tunnels` 状态映射（由 `BridgeManager.status_lines()` / `tunnels` 刷新），不持久化。

### 6.2 GUI 结构

- 把 `tab_direct` 改为「✅ 可用」承接 `direct + relayed`（复用 `_alive_nodes()`）。
- 复用 `tab_relay` 容器做「📡 订阅列表」：独立 `FancyTable` + 启动/停止/更换中转/复制地址/移除/清空按钮，**不加入 `_tables`**。
- 暴露弹窗 `_start()` 改为「只加入订阅列表」并持久化；启动订阅服务由订阅视图统一调用 `bridge.start()`（后台线程，回调走 `_marshal`）。

### 6.3 中转预排序契约

```
sort_key(node, sub_relay_key):
    region_priority = 0 if key == sub_relay_key else (
        1 if is_hk(name) else 2 if is_tw(name) else 3 if is_other_apac(name) else 4)
    return (region_priority, ping_ms, speed)
```

- `relay_nodes = sorted(candidates, key=sort_key)`，整体传给 `bridge.start(nodes, relay_nodes=relay_nodes)`。
- 不修改 `BridgeRelay.ensure()` 的 `ping_ms` 排序与 AUTH_FAILED `rotate()` 语义。

### 6.4 手动更换中转契约

- 订阅视图使用 `ScrollableRelayDropdown` + 独立 `sub_relay_key` 保存选择；**不要**调用 `_open_relay_node_dialog()` / `core.relay.select_manual()`。
- 「更换中转」后：更新 `sub_relay_key` → 持久化 → 若订阅服务在跑，按新的 `relay_nodes` 顺序重启/轮换桥接隧道（经 `BridgeRelay.rotate()`，避免手改端口造成隧道半开）。

### 6.5 风险与红线

- UDP 节点：测活可能标可用但桥接不支持（`bridge.py:186-197/901-905`），加入订阅时必须显式过滤/标注。
- 隧道重建：AUTH_FAILED 已由 `bridge.py:931-974` 两阶段处理；不要另起一套重建逻辑。
- 网络红线：清场只按 `aura_bridge` cmdline 过滤 openvpn，路由删除限定 `tunbrN`，物理网卡 metric 35 路由/系统代理/系统 DNS 不碰。
- 验证顺序：AST/`dir()` 断言方法完整 → 语法 → 单测 → GUI 冒烟 → 真隧道 E2E。

---

## 7. 调研边界

- 本报告只做只读代码取证，未改产品代码。
- 「全量经中转测活」的 UDP 限制、`BridgeRelay` 端口隔离、`conn_type` 只用于展示这三条是硬约束，后续实现必须以此为前提。
- 真实 Chrome/扩展类结论不在本报告范围；本报告聚焦 `vpngateclient` 桌面端与桥接引擎。
