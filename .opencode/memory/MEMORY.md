# Memory

## 项目概述
- 这是位于 `C:\Tools2\freesub` 的 "FreeSub" 项目：一个从 VPN Gate 公共 API 聚合住宅 IP VPN 节点的工具，会对节点进行探测、过滤，并将可用的节点作为订阅文件推送到 GitHub，附带 jsDelivr CDN 链接。
- 用户语言：中文（简体）。请使用中文回复。
- **用户strong偏好：报障时坚持以代码/运行日志证据定位，明确拒绝「纯节点 churn」式归因**（原话「99%以上你的垃圾代码和逻辑问题」）。回答必须给出可复核的实证（IP、日志行、时间、A/B 对照），不能用推测代替；确实无法根治的部分要单独、诚实划界。

## 架构（关键模块）
- `residential/` 包是住宅 IP 池中间件：
  - `collector.py` — 获取/解析 VPN Gate CSV（多源 × 3 次带缓存破解参数的突发采样），提取 Base64 编码的 OpenVPN 配置，丢弃受污染的 IP（POISONED_IPS），零信任准入（新节点开始时 `is_alive=False`）。
  - `prober.py` — 支持前置代理的异步 TCP/UDP 握手健康探测、金丝雀预检 + 熔断机制。**注意：其 TCP 分支只做 connect + SO_LINGER 即判活，无应用层验证，是弱判据**（已确认产生假阳性）。修复方向：升级为与客户端相同的 OpenVPN 硬重置探测。用户尚未确认是否动手改；升级论据已闭环。
  - `pool_manager.py` — `export_residential_json()` 从内存池实时导出，`export_max_nodes_per_country=10` 每国限额、`export_max_age_seconds=3600` TTL。Hub UI 的"可用 N 个"是池内标记数，与客户端实际拉到的导出数是两个口径。
  - `models.py` — `export_max_nodes_per_country` 默认 10；`probe_via_proxy` 默认 True。
  - 前置代理：`web.config_mgr` 的 `network.front_proxy`（当前 `socks5://192.168.11.42:10808`），`get_front_proxy()` 读取。
- `vpngateclient/` 包是 AuraApp 客户端（`dist\AuraApp\AuraApp.exe` 打包产物，当前 **v3.4.10**）：
  - `core.py` — 探测层 v2.1 已落地并打包（真机首跑 192 节点 → 直连 23 + 中转 52 + 不可用 117；churn 裁决：总数波动是节点 churn 非算法回归）。构成：`ProbeResult` 对象化、`_probe_once` 统一判据（14 字节 OpenVPN 硬重置包 + 0x40 opcode 校验）、失败分类 + 有界重试、金丝雀、黑洞自检、快照增量、`trustworthy` 标记。`ProbeResult.ok` 仅当 `level == LV_OVPN`；`LV_TLS/LV_TCP` 只是诊断标签，不能判活。三项修复：UDP 中转轮回退直连（回退判活标 conn_type=direct）、CANARY_TARGETS 三元组带 SNI、`ENABLE_UDP_ASSOCIATE_PROBE=False`。含 `_effective_proto()`：订阅源的 `protocol` 字段不可靠，判协议必须以 `ovpn_config` 中的 `proto` 指令为准。`is_admin()` 在 core.py。
  - **测活单轮制（v3.4.6 落地，用户指令「测活不搞2轮，直接中转测活」）**：`classify_nodes` 直连轮整体删除，全量节点一律经中转探测（TCP 经 SOCKS5 中转；UDP 保留回退直连——xray UDP ASSOCIATE 对 OpenVPN 必死的实测判决不变，回退直连成功按真实通路标 direct）。金丝雀预检、快照 TTL 复用跳探测、恒等式 total=direct+relayed+unreachable 全部保留。中转不可用（未启动/金丝雀失败）→ 剩余节点标 unreachable（probe_reason=no_relay/relay_unhealthy）+ `trustworthy=False`，不伪装成节点全死。真机验证：dev 机 ensure_boot 后经 SG 中转 47ms 并发探测 17 节点 31.6s，日志「单轮中转测活」无旧两轮日志。**勿恢复直连轮。**
  - **测活结果持久化（v3.4 落地）**：`probe_snapshot.json`（`{node_id: {ts, level, conn_type, probe_ms, tcp_ms}}`）落盘于 CACHE_DIR；`restore_probe_results()` 按 node_id（`ip:port`）回填 conn_type/real_ping_ms/probe_level=LV_OVPN/probe_reason="restored"/tcp_ms，**7 天软上限过滤在 restore 端也要做**（v3.4.1 补：否则快照文件长期不被重写时过期条目被无限恢复）。`classify_nodes` 完成时 `_save_probe_snapshot` + `_persist_nodes_cache()`；快照合并时只保留 7 天内旧条目。**两个 TTL 口径**：`PROBE_SNAPSHOT_TTL`（10 分钟）只约束 classify 的「快照复用跳探测」，落盘保留期是 7*86400。`load_cached_nodes(max_age_secs=0)` 跳过 30 分钟过期检查（重启保留节点列表）；默认 1800 语义保留给显式调用。恢复路径只读不重写快照文件，过期清理只发生在下次 `_save_probe_snapshot` 合并时。
  - **快照双向同步（v3.4.3 落地，v3.4.4 补豁免，GUI 侧 `_sync_probe_stamp`）**：快照历史上只存成功结果（classify 两轮都只在 `r.ok` 时写 `snapshot_updated`）→ 死节点的旧「可用」记录 7 天内一直被 restore → 「可用 (N)」Tab 收录实测已死节点 → 用户全加入订阅实检 0/5 报「节点为何无法连接」。修复语义：实检失败且快照仍是 LV_OVPN → 盖 LV_DEAD 章（restore 只认 LV_OVPN，盖章即掉出可用 Tab）；实检成功且快照缺失/为 dead → 写回 LV_OVPN，**conn_type 按实际通路写 direct/relayed（v3.4.4：经中转复检通过的保持 relayed，标 direct 会让下次直连实检再次冤枉它）**；条目 ts 刷新。**不盖章豁免两类**：① no_relay/金丝雀失败路径（结果不可信 ≠ 节点死）；② `relayed_only: True` 的失败（测活判「需中转可达」的节点直连失败是订阅默认直连的预期行为，盖章=抹掉「刚测可用」证据）。内存 `core.nodes` conn_type 同步更新（relayed_only 失败保持 relayed + probe_reason="sub_precheck_relayed_only"，复检通过 probe_reason="sub_precheck_relayed_ok"，不降级 unreachable），Tab 计数当场增减。
  - `core.py connect_node` — **v3.3 走 mihomo 内核（`_conn_engine.connect_proxy`）**：1 个 openvpn 出站 + 1 个 mixed 入站（`conn_mixed_port`），`generate_204` 出网验证通过才算 connected；中转经 relay nodes 下沉为内核 `dialer-proxy: SUBRELAY`。`use_relay=True` 时 `pause_sweep()` 防换端口。`disconnect` → `_disconnect_locked` → `eng.disconnect_proxy()`，不再调 `_cleanup_stale_routes`。
  - **`merge_official_nodes` 分类清空陷阱（v3.4.1 修复）**：官方源是实时快照，合并会先剔除全部 `source=vpngate_official` 旧节点再并入新节点 → 新节点不带测活分类，「可用」列表无声缩水（实测 5→1）。修复：persist 前先 `restore_probe_results(self.nodes)` 回填再落盘；GUI `_on_official_merged` 也回填一次。官方源新节点未测活是常态，回填只覆盖快照里已有的 node_id。
  - `win_proxy.py` — 系统代理所有权保护已修复（v2rayN 共存），26 项回归通过。**安全语义（用户确认过）**：不选节点/不点连接时对系统代理纯旁观（只自愈指向本程序死端口的孤儿）；`clear_system_proxy` 在 `owned=0` 时观望不改写；唯一互斥点 = 连接成功后系统代理切到 `127.0.0.1:<mixed>`，切前快照、断开原样恢复。
  - `gui.py` — 「⚡ 直读本地测活」+ 回退订阅源；动作条含『启用中转』开关 + 「⇲ 暴露为订阅」按钮。订阅列表：`tab_direct`→「✅ 可用」承接 direct+relayed，复用 `tab_relay` 容器做「📡 订阅列表」。**持久化恢复收口统一在 `_on_nodes_loaded`**（缓存/网络两条路径都覆盖，bootstrap 不直接 restore），官方合并路径在 `_on_official_merged`。**`_filter_nodes` 自动选中 = `min(displayed_nodes, key=self._classify_key)`（分类最优）而非缓存首行**——否则表格滚到未测活节点入镜造成「可用列表混入未测活节点」的视觉误读。`_classify_key` 排序：direct=0 → relayed=1 → 未探测(None)=2 → 不可用=3，组内按 ping 升序。订阅栏有「🔍 实检可达性」按钮；`_sub_reach_info(key, entry)` 内存两处（`_sub_manual`/`_sub_runtime`）都无时回退条目持久化字段 `last_probe_ok`/`last_probe_at`（v3.4.4 增加 `last_probe_relayed`：回退显示「⚠ 仅中转可达 (MM-DD HH:MM)」而非 ✗）。`_on_sub_remove` 多选移除（keyset 过滤 + `_sub_manual` 同步清理 + 立即落盘 + **v3.4.3 移除后恢复剩余选中行**）。v3.4.3/v3.4.4：`_on_sub_precheck` 与 `_launch_engine._done` 两条实检路径都调 `_sync_probe_stamp`；「加入订阅列表」成功后自动触发 `_on_sub_precheck()`。**v3.4.5：`_on_sub_precheck` 重入保护 `_sub_precheck_running` 标志（入口拒绝 + `_task` finally 复位，异常也复位）**。**v3.4.6：`sub_relay_enabled` 默认 True（`ctk.BooleanVar(value=True)` + `restore_sub_config` 缺键回退 True）——用户指令「暴露订阅默认开中转，全部通过默认最优中转暴露」；`sub_relay_key` 留空 = 自动优选 HK→TW→亚太；实检随中转开关走中转通路（`sub_relay_enabled.get() and core.relay.is_ready` 即用 `relay.socks()`，实检验证的就是暴露形态本身）**；启动日志文案反转（「中转模式 (默认)」/「直连模式 (已手动关闭)」）。**v3.4.6 性能三处：日志滚动防抖 `_flush_log_scroll`（150ms 批次一次 `see("end")`，测活日志风暴热点消除）、订阅 URL 输入框 `_sub_url_shown` 缓存只在值变化时重建（轮询每 2s configure/delete/insert 白工消除）**。**v3.4.7：订阅表扩为 6 列，末列「启动状态」（110px stretch）显示隧道预热结论；行 values/sortv 同步 6 元组**。**v3.4.8：`_launch_engine._done` 明确告知「仅启动状态 ✓ 成功的节点进订阅、等 ✓ 出现再刷新 v2rayN」；启动状态列注释标注 ✓ = 唯一订阅准入条件**。**默认模式硬编码 `"system"`（不读 config 键，用户强制要求）**。后台线程必须走 `_marshal` 队列；`_rename_tab` 用 `_name_list[index]`；`_get_active_selected_node` 依赖 Tab 文案前 3 字符。GUI 类名是 `VpnGateClientGUI`（无 App 类）。
  - `fancy_table.py` — **`selectmode="extended"` 多选（v3.4）**：`get_selected_keys()` 返回全部选中 key（顺序 = 选择顺序），`get_selected_key()` 仍取首个；单选语义调用方不受影响。**v3.4.3 修复 `_render` 多选压缩 bug**：按 key 集合全量恢复选中 + `see()` 滚到首个选中行。**v3.4.6 性能：`_render` 改 diff 渲染（`rows_by_iid` 按 iid 比对 values+tags，未变行跳过重插、只增删变化行）——200ms 轮询 × 全量 delete+insert 几百行是主线程卡顿主因；未动行 iid 不变 → 滚动位置天然保留**。列定义 dict 的键是 `title`（不是 `label`）。`tree` 属性直接暴露 ttk.Treeview。**表头排序按 `sortv` 元组下标取列值（`_sort_value` 用 `[c["key"] for c in _cols].index(key)`），扩列必须同步扩 sortv，否则排序越界。**
  - `mihomo_engine.py` — 「暴露为订阅」+「一键连接」双引擎：`.ovpn → type: openvpn` 转换器 + `listeners: type: vless` 配置生成 + 单内核生命周期 + 订阅输出（单 URL HTTP 端点）+ 自校验。server=节点真实 IP 铁律两条路径都已落地。v3.4.2：`PROBE_HOST_PIN_IPS` hosts 钉扎 + `dns` 模块 + `PROBE_URL` + 启动自动预热 `_warm_tunnels()`（**钉扎方案 v3.4.9 已证伪并移除，见「v3.4.9」节**）。`node_key` = `ip:port` 与快照键/`sub_entry_key` 同口径。**v3.4.4 实检判据大修**：`precheck_nodes(nodes, timeout=4.0, ..., relay_proxy=None)` 走 `VpnGateClientCore.probe_node` 有界重试（RETRYABLE_REASONS 才重试，共 2 次尝试）；结果条目带 `relayed_only` 标记；`sub_status_text` 区分「✓ 可达 Xms (经中转)」/「⚠ 仅中转可达 (直连 reason)」；`start()` 新参 `relay_probe_proxy` 透传。**v3.4.5 UI 卡死修复三件套（见「UI 卡死机制」节）**。**v3.4.6 CMD 闪窗修复：`_fw_open`（delete+add）与 `_fw_clean` 的 3 处 netsh 补 `CREATE_NO_WINDOW`——启动/停止订阅必闪 3 个黑框的元凶；门禁用括号配平扫描强制断言 mihomo_engine 所有 subprocess 调用带 creationflags（Linux-only `ss` 分支白名单）**。**v3.4.7：TCP 实检一律直接经中转；预热失败重试 + warm_state 透出；UDP 暴露脱挂 dialer-proxy（详见「v3.4.7」节）**。**v3.4.8：`subscription_text()` / `endpoint_summary()` 只输出 `warm_state=="ok"`（真出网成功）节点——见「v3.4.8」节**。**v3.4.9：DNS 改走 Cloudflare DoH 经隧道 + 顶层关 IPv6 + 预热后切 DNS 出口——见「v3.4.9」节**。**v3.4.10：DoH 改多节点 nameserver 并发冗余、删除 `_select_dns_via` PUT 钉死——见「v3.4.10」节**。
  - `bridge.py` — 旧手搓桥接引擎，**已弃用、保留在磁盘、零引用、不再打入 exe**。
  - `upstream_nodes.py` — xray 本地端口 28080 专用段，避免与 v2rayN 10808/10809 冲突。**`RelayManager`（中转管理器）就在这个模块**：`ensure_boot(url)` 必须传订阅 URL（没有 `ensure_ready`）；还有 `ensure_healthy/start_from_cache/refresh/select_manual/socks/is_ready` 等。
  - `local_proxy.py` — 本地 HTTP 代理网关（18119），v3.3 起 gui.py 不再 import。
  - `tun_manager.py` — v3.3 降级为兼容外壳：`start_global/stop_global` 直通 `core.connect_node/disconnect`，全零 UAC。
  - `doctor.py` — `run_full_check` 只剩 PySocks + 数据目录 (+可选上游代理)。
  - `cli.py` — 命令行入口经 TunManager 兼容壳走内核（自动免提权）。

## mihomo 内核化（已落地）
- 指令原话：「你不要手搓sock5和订阅服务了，用新版 Clash Meta / Mihomo 内核支持 OpenVPN 协议，我们节点不用sock，用vless协议暴露」。
- 订阅架构：单 mihomo 进程 = `proxies[] type: openvpn` + `proxy-groups: SUBRELAY`（中转下沉）+ `listeners[] type: vless` 每 listener pin 一个节点 → 单订阅 URL。**订阅中转默认开启（v3.4.6 用户指令「暴露订阅默认开中转，全部通过默认最优中转进行中转暴露」，覆盖了旧实测「中转净效果为负」的结论；直连模式降级为手动关闭选项）**。
- **一键连接架构（已验证）**：`connect_proxy()` = 1 个 openvpn 出站 + `mixed-port: 30111` 入站 + controller 30101。就绪后经 mixed 入站发 `generate_204` 真拨一次隧道验证出网，非 204 即断开并报错。
- **server 强制用节点真实 IP 是两条路径的共同铁律**：`.ovpn` 的 remote 是 DDNS 域名，本机 DNS 被污染时必死。教训：修一条路径的坑时要全量 grep 同模式的其他路径。
- **隧道内目标 DNS 解析演进（v3.4.2 → v3.4.10，后者为当前有效方案）**：mihomo 无 dns 配置时用系统 DNS 解析出站目标——本机系统 DNS 是中国移动 → `www.gstatic.com` 解到国内移动 CDN `120.232.233.162` → 海外隧道出口拨国内 CDN 必死（内核日志铁证：`dial tcp 10.211.1.29->120.232.233.162:80 context deadline exceeded`，10.211.x = 隧道虚拟 IP）。v3.4.2 曾用 `hosts` 钉扎探测域名到 Google 边缘 IP + 国内 UDP DNS，**该方案已被 v3.4.9 实证证伪并移除**（详见「v3.4.9」节）。当前方案 = Cloudflare DoH 经隧道 + 顶层关 IPv6 + **多节点 nameserver 并发冗余**（v3.4.10）。
- **dns 模块设计约束（v3.4.10 更新）**：不用 fake-ip（会把 vless 客户端带来的域名变 fake-ip，破坏 listener→固定 proxy 绑定语义），保持 `redir-host`；**DoH 必须经隧道**（本机直连 `1.1.1.1`/`8.8.8.8` DoH 实测全超时，国内 DoH 可用但答案被污染）；`proxy-server-nameserver` / `default-nameserver` 仍用国内 DNS，但**只用于解析中转代理域名，绝不解析出站目标**。**DoH nameserver 必须铺到全部节点（列表），不能钉死单节点**（v3.4.10 铁律，见下）。`dns.ipv6` 与顶层 `ipv6` 是「与」关系，**两处都必须显式 false**，只关一段无效。
- **预热（v3.4.2 落地，v3.4.7 加固，v3.4.8 成为订阅准入）**：core 实检只发 14 字节硬重置（74~300ms）≠ 内核全握手（TLS+auth+push，1~8 秒）。`start()` 后台预热线程 `_warm_tunnels`：顺序逐个经 controller delay API（timeout 参数 11000ms，单节点预算 12s）真拨隧道。**v3.4.7**：首轮失败节点隔 `WARM_RETRY_GAP_SECS=6.0` 秒重试一轮（用 `_stop_evt.wait` 而非 `time.sleep`，停止可立即中断），日志「重试挽回 N 个」；warm_state/warm_ms 全程写回 rows 供 UI「启动状态」列。**v3.4.8：预热结果从「诊断信息」升级为「订阅唯一准入」——只有 `warm_state=="ok"` 的节点进 /sub**。**耗时事实：6 节点 × 12s 预算 × 2 轮 > 140s，调试脚本只等 75s 会过早收工**。**用户使用口径：启动订阅服务后等预热日志/启动状态 ✓ 再在 v2rayN 测延迟**；实测 mihomo 对 UDP OpenVPN 全握手更慢更脆 → 建议订阅优先 TCP 节点。
- 内核二进制：`tools\bundle\mihomo\mihomo.exe` = Mihomo Meta v1.19.34。`wintun.dll` 不需要（gvisor 用户态栈）。
- 端口规划：**30001..30016** = vless 入站；**30100** = 订阅 controller；**30110** = 订阅 URL 端点；**30101/30111** = 连接引擎段。`RESERVED_PORTS` = {7890,7897,7898,10808,10809,18119,18120,18168,18169,28080,28110,28120,28150,28190}。
- **订阅输出以单 URL 为主**（用户明确要求）：`http://<局域网IP>:30110/sub`；端点起不来时 GUI 退化逐条链接。**HTTP handler `do_GET` 每次请求都动态调 `subscription_b64() → subscription_text()` 遍历 `self.rows`**——所以预热推进时订阅内容实时增减，无需重启服务。
- **UDP 节点不拦截**（用户纠正）：换架构后要回头清理旧架构遗留的防御性过滤。**v3.4.7 进一步：UDP 节点暴露时不挂 dialer-proxy（只有 TCP 挂 SUBRELAY），因 vless UDP 转发 / xray ASSOCIATE 经中转不可靠。v3.4.10 未改此决策，UDP 中转 A/B 仍待定（见「v3.4.9」节）。**
- .ovpn 支持面：`dev` 必须 tun；`proto` 只认 .ovpn 文本；cipher/auth 白名单；必须内联 `<ca>` PEM；tls-auth/tls-crypt/tls-crypt-v2 互斥；tls-crypt-v2 拒。**绝不伪造 dummy cert/key**；仅「无客户端证书」时兜底 `vpn/vpn`。
- **真实语料：`cache/residential_nodes.json` 全部转换成功、零拒绝**。

## 启动零 UAC（已彻底达成）
- v3.3 起全程序（订阅+一键连接）零 openvpn.exe/TAP/管理员/UAC 依赖。`build_installer.py:58 PrivilegesRequired=admin` 只属于 Inno 安装器（`--no-iso` 跳过）。
- 真机实证（v3.3/v3.4/v3.4.1/v3.4.2/v3.4.3/v3.4.4/v3.4.5/v3.4.6/v3.4.7/v3.4.8/v3.4.9/v3.4.10 十二轮冒烟）：`$$$Secure UAP Dummy Window Class` = NONE。

## 版本号约定
- 窗口标题版本串只有一处定义：`texts.py "app.title"`（当前 **v3.4.10**）。改版本号只需动 `texts.py`。架构级变更与成组行为修订都应 bump。
- **改行为必须连带核对 `texts.py` 描述该行为的提示文案**（历史多次过时）。
- **版本号 bump 时，门禁里硬编码版本串的断言必须同步改**：`_tmp_v347_test.py`、`_tmp_v348_test.py`、`_tmp_persist_test.py`、`_tmp_v349_test.py` 都断言 `app.title` 版本，漏改会假失败（v3.4.10 已同步）。

## UI 卡死机制（v3.4.5 钉死 + 修复）
- **「第二次实检后 app 卡死（标题未响应）」根因 = UI 主线程阻塞**，三层叠加：① **头号：`start()` 全程 `with self._lock` 且锁内跑 `precheck_nodes`**——v3.4.4 实检变慢（4s×2 重试 + 中转复检）后锁可被持有 1-2 分钟，期间 UI 线程任何走 `eng.stop_all()` 的操作（点停止/重启/移除订阅）都在主线程阻塞等锁几十秒；② **实检按钮无重入保护**——「加入订阅自动实检」与手动点击并发，多个 precheck 线程 × 24 workers 全握手 = 网络风暴加剧 GIL 争用；③ `stop_all` 阻塞式 `with self._lock` 死等。
- **排查时的排除法结论（勿重复排查）**：`runtime_snapshot()`/`is_running()`/`ready_count()` 不持引擎锁；`_log` 走 `root.after` 队列；`_marshal` 是线程安全队列 + `_drain_ui_queue` 主线程批量消化（每次最多 60 个）——这三处都不是卡死源。
- **修复语义（v3.4.5）**：实检绝不能在引擎锁内跑（纯网络探测不触碰引擎状态，锁外完全安全）；`stop_all` 绝不让调用方线程等锁（非阻塞 try-acquire，拿不到就 terminate 内核进程让启动流程中断收尾）；重入标志必须 finally 复位（绝不让按钮永久锁死）。
- **并发行为门禁 `_tmp_freeze_fix_test.py`（8 项）**：源码断言 precheck 在锁前 + stop_all 非阻塞 + 重入保护；行为测试：外部线程持锁期间 stop_all 实测 0ms 返回（旧实现死等）；打桩慢 precheck + 并发 stop_all → start 中止（started=0）。

## v3.4.7 三问题（用户 11-26 02:16 报障，已全部修复、打包并冒烟交付 12:01:36）
1. **①「可直连 2 + 需中转 56」误读**：单轮制下 `direct` 只来自 UDP 回退直连（分类语义正确，**勿恢复直连轮**，把 UDP 标 relayed 会撒谎），错在文案。已改 core.py `classify_nodes` 完成日志/progress + gui.py `_done` 两处 + 启动进度文案为「单轮中转测活完成: 经中转 N + UDP直连回退 N + 不可用 N」；gui.py docstring 从「两阶段测活」改为单轮；texts.py `classify.log.done` 死键同步（当前无代码引用）。
2. **②「(经中转)」标记不一致**：`precheck_nodes._one` 改为 `via_relay = bool(relay_proxy) and transport == "tcp"` —— TCP 实检一律直接经中转（与暴露形态一致；成功写 `res["relayed_only"] = True`，UI 全部带「(经中转)」），UDP 保持直连。**失败结果的 relayed_only 仍按 `ct == "relayed"`（测活分类）标注，与本次探测通路无关** → `_sync_probe_stamp` 免章语义与 `_tmp_relayed_test.py` 全部断言保持兼容（**该门禁无需重构**，之前"需同步重构"的判断是错的）。旧「直连失败后中转复检」路径（`ok_relayed`）已删除。
3. **②+ 新列「启动状态」**（用户明确要求，入站状态右边）：订阅表 6 列（country/addr/proto/added/status「入站状态」220/warm「启动状态」110 stretch）。行 values/sortv 同步扩 6 元组（`warm_text` 在末位；fancy_table 按 sortv 下标排序，扩列必须同步）。映射 `warm_state`：ok→✓成功 / starting→⟳启动中 / retry→⟳重试中 / failed→✗失败 / 空→—。数据源 `runtime_snapshot()` 透出 `warm_state` + `warm_ms`。
4. **③ 8 个刚测活节点暴露后 v2rayN 仅 4 个非 -1**：`_warm_tunnels` 新增 `WARM_RETRY_GAP_SECS=6.0`，首轮失败入 pending、隔 6s 重试一轮（`_stop_evt.wait` 可中断），warm_state/warm_ms 全程写回 rows。**UDP 暴露脱挂 dialer-proxy**：`start()` 改 `relay_for_node = RELAY_GROUP if (use_relay and is_tcp_node(node)) else None`，只有 TCP 挂 SUBRELAY。**`_tmp_mihomo_conf_test.py:272`「openvpn 节点全部挂 SUBRELAY」断言无需改**（它直接调 `build_proxy_from_ovpn` 传 RELAY_GROUP，绕过 start()；之前"需同步改"的判断是错的）。**当时的验收期望「启动状态多数 ✓、v2rayN 非 -1 ≥ 预热成功数」被用户实测推翻（3 成功 → 0/5），真因与最终修法见「v3.4.8」节。**
5. 已钉代码事实：`_await_ready` 对「端口既不报错也不通」的行保持 state=starting（detail=「端口 N 未确认」）由 watchdog（10s 轮）经 `_port_accepting` 提升 up；`build_relay_proxy` 产物一律 `"udp": True`，SUBRELAY 组 `disable-udp: False`；`sub_status_text` 三态文案（✓ 可达/⚠ 仅中转可达/✗ 暂不可达）。

## v3.4.8 订阅准入 = 真实出网验证（用户拍板 + 完整根因链，已交付 14:19:58）
- **报障**：用户实测「刚测活 5 节点暴露为订阅后 v2rayN 0/5」，强烈不满，要求证据链不靠猜；红线：别把本机搞得上不了网、不无差别 taskkill、只按路径/命令行精确清本项目进程、不碰系统路由/代理/DNS/TAP、不碰 v2rayN 的 xray。
- **用户拍板方向（question 工具）**：「暴露前真实出网验证」——启动订阅时复用预热机制，只把「真实出网成功」节点写进 /sub；节点数会减少但成功率显著提升；**不动测活判据、不碰「单轮测活」红线**。
- **根因**：VPN Gate 公共节点秒级 churn + 判据落差。14 字节硬重置（74~300ms）只证明「节点当时能回一个握手包」，不等于能完成 OpenVPN 全握手、更不等于能持续转发真实流量；等暴露成订阅、v2rayN 用 HTTPS 测速时（几十秒后）节点已下线 → 0/5。**不是代码 bug。**
- **证据链（本轮实测铁证，勿重复排查）**：
  - VLESS 通路完全正常：内核 **debug** 级别日志有 `[TCP] 127.0.0.1:56615 --> www.gstatic.com:80 using 219.100.37.97:443`（**info 级别不打 `[TCP]` 行，必须 debug 才看得到转发证据**）。
  - controller delay 非假成功：hosts 钉扎改成黑洞 `1.2.3.4` → 10/10 delay 全 None；正常 IP `142.250.72.196` → 有 432ms 成功。
  - 同节点矛盾：`219.100.37.97` controller delay 成功 257ms，紧接着 VLESS 真实请求 `dial tcp 10.239.122.217:53643->142.250.72.196:80: context deadline exceeded`，几秒内节点死。
  - 目标可达矩阵 10 节点：仅 `219.100.37.15` google=205/cf_edge=84/cf_dns=73 通，其余 9 节点五项全 X；baidu/qq 全 X。内核日志满屏 `error reading packet from OpenVPN link: wsarecv ... connected party did not properly respond`。
- **已排除（勿重复）**：xray 本地 DNS 污染（atype=2 域名透传、钉扎有效）；钉扎 IP HTTPS 不通（curl --resolve 返回 204）；VLESS listener 不工作（debug 日志证实转发正常）；预热 delay 假成功（黑洞 1.2.3.4 对照全失败）。**注意：v3.4.9/v3.4.10 新证据进一步推翻了「钉扎有效」这一旧结论——见「v3.4.9」节。**
- **实现**：`subscription_text()` / `endpoint_summary()` 同源只输出 `warm_state=="ok"` 节点；预热后台异步，订阅内容随预热推进动态增减（无需重启）；预热完成播报订阅实际条数、全部失败则明确告警「没有任何节点真出网，请重新测活」；GUI `_done` 文案 + 启动状态列注释同步。
- **边界（诚实告知）**：churn 无法根治——真出网验证通过的节点仍可能几十秒后下线；节点数明显减少（实测 10 节点仅 1 个当场能出网）是用户接受的代价。真机 v2rayN 成功率仍需用户本地确认（本环境 churn 太剧烈，e2e 数据不稳定）。
- **门禁同步**：`_tmp_v347_test.py`/`_tmp_persist_test.py` 版本断言改 v3.4.8（v3.4.9 又改为 v3.4.9、v3.4.10 再改为 v3.4.10）；`_tmp_mihomo_conf_test.py` rows 加 warm_state 并新增过滤断言；`_tmp_sub_url_test.py` 禁后台预热 + 模拟 warm_state=ok（隔离预热语义）；新增 `_tmp_v348_test.py`（18 项，行为级过滤/空订阅/动态收敛/不碰测活判据）。

## v3.4.9 DNS 经隧道根治（用户 11-26 报障「2 UDP 全挂 + 5 TCP 时好时坏」，已交付 16:19:20）
- **用户报障与要求**：2 个通过测活的 UDP 全挂、5 个 TCP 时好时坏；用户坚持要代码/逻辑证据，不接受单纯 churn 归因；红线同 v3.4.8（不碰系统路由/代理/DNS/TAP、不无差别 taskkill、按路径精确清进程、不碰 v2rayN 的 xray）。官方 vpngate 客户端稳定是因走 OpenVPN push DNS（日志 `dns=[10.211.254.254 8.8.8.8]`），没有我们这层 VLESS + 国内 DNS 解析路径——这是实现差异，不是节点质量差。
- **MTU 假设证伪**：`_tmp_ovpn_mtu_scan.py` 扫 dist 191/193 节点，`mssfix/tun-mtu/link-mtu/fragment/ifconfig` 全为 0 —— 转换器丢 MTU 指令不是本轮原因。**勿重复排查。**
- **DNS 污染实证**：`223.5.5.5` 把 `www.gstatic.com` 解到 `120.233.71.226`（移动 CDN）、`119.29.29.29` 解到 `120.232.234.34`；`www.google.com` 解到 `31.13.92.37`（Facebook IP）/ `185.45.5.35`；内核 debug 日志 `www.google.com --> [2001::1] AAAA / 69.171.235.22 A`。
- **硬编码钉扎 IP 证伪（最重要，推翻 v3.4.2/v3.4.8 的「钉扎有效」结论）**：同一隧道出口 `60.92.3.220:1324` 上，钉死的 `www.gstatic.com→142.250.72.196` HTTP/HTTPS 全 504，而未钉扎的 `daily-cloudcode-pa.sandbox.googleapis.com→74.125.204.81` 240ms 成功 —— 本机直连验证过的 Google 边缘 IP 对某些隧道出口根本不通。「时好时坏」= 域名是否命中钉扎 + 出口对该 IP 连通性的组合。
- **DoH 经隧道方案实证**：本机直连 `1.1.1.1`/`8.8.8.8` DoH 全超时，`223.5.5.5` DoH 可用但污染；mihomo 支持 nameserver `#策略组` 后缀指定 DoH 出站（官方文档 `wiki.metacubex.one/en/config/dns`）。改 `https://1.1.1.1/dns-query#AURA_DNS_VIA` 后 debug 日志 `www.gstatic.com --> [142.251.156.120 ...] A` + `[TCP] mihomo --> 1.1.1.1:443 using AURA_DNS_VIA[...]` —— DNS 修复本身生效。
- **实现（v3.4.9 原始形态，其单节点 PUT 钉死已被 v3.4.10 推翻，勿照抄）**：移除 `PROBE_HOST_PIN_IPS`；新增 `DNS_GROUP="AURA_DNS_VIA"`、`DNS_OVER_HTTPS`、`DNS_BOOTSTRAP_SERVERS`、`build_dns_config(via)`（顶层与 dns 段**都** `ipv6: False`；`redir-host` 保留；bootstrap DNS 只解析中转域名）；订阅配置加 DNS 组（含全部节点、`lazy: True`）+ 顶层 `ipv6: False`；`validate_config` 自校 `#引用`（`-t` 不查）；`_select_dns_via()` 在预热定论后把出口 PUT 切到首个 `warm_state=="ok"` 节点；`connect_proxy` 同源 `build_dns_config(proxy["name"])`。保留 v3.4.8 真出网准入与单 URL。**测活判据/单轮中转制一律未动。**
- **门禁**：新增 `_tmp_v349_test.py`（16 项）；`_tmp_persist_test.py` 的 hosts 钉扎断言改为 DoH 经隧道断言，`_tmp_persist_test.py`/`_tmp_v347_test.py`/`_tmp_v348_test.py` 版本断言改 v3.4.9。全套 **15 套**全绿。
- **生产真机验收（`_tmp_v349_live_verify.py`）**：`CFG_DOH_VIA_GROUP/NO_HOSTS/IPV6_FALSE` 全 True、预热 2 节点成功、DNS 出口切换日志出现；但随后 delay 仍 504/503 —— 内核日志铁证是节点在 handshake 后约 35s 掉线（`error reading packet from OpenVPN link ... did not properly respond`）且 DNS 出口随之失效（`dial AURA_DNS_VIA ... operation was canceled`）。**这正是 v3.4.10 要根治的单点故障。**
- **UDP 中转现状（未改，待决）**：暴露 `relay_for_node = RELAY_GROUP if (use_relay and is_tcp_node(node)) else None`、实检 `via_relay = bool(relay_proxy) and transport == "tcp"` —— UDP 从 v3.4.7 起暴露与实检都不走中转（vless/xray UDP 经中转不可靠的既有决策）。本次未做 UDP 中转 A/B、未恢复。若用户用 v3.4.10 后 UDP 仍全挂，做同节点「不挂 vs 挂 SUBRELAY」行为 A/B 再定，**勿凭推测改回**。
- **给用户的验证口径**：新 exe → 启动订阅 → 等「启动状态 ✓」→ v2rayN **刷新订阅**（别用旧缓存）→ 再测速；若仍挂，要 v2rayN 测速日志 + Aura「启动状态」列截图继续查，不猜。

## v3.4.10 DoH 多节点冗余根治（用户报障「8 节点 7 个 -1」，已交付 18:02:47）
- **用户报障**：测活通过 9 节点、Aura 显示 8 个「启动成功」，v2rayN 测延迟经常 -1、有时 7+ 个 -1；用户强烈坚持是代码逻辑问题（原话「vraycore 和 mihomo 内核都很成熟，肯定是你的代码逻辑问题」），拒绝 churn 归因。**结论：用户是对的，确是代码放大器。**
- **证伪「v2rayN 本地 DNS 污染」假设（决定性，勿重复排查）**：用项目自带 `tools\bundle\xray\xray.exe` + 复刻 v2rayN 测速配置（`C:\tools\v2rayN-windows-64\binConfigs\configTest*.json`：8 个 VLESS 出站、**无 dns 段**、`routing.domainStrategy=IPIfNonMatch`、规则只有 inboundTag→outboundTag；测速 URL 来自 `guiConfigs\guiNConfig.json:SpeedPingTestUrl`=`https://www.gstatic.com/generate_204`）+ Python 手写 VLESS 服务端本地复现。RAW hex `00 [uuid] 00 01 00 50 **02 0f** 7777772e677374617469632e636f6d`（`0x02`=domain、`0x0f`=长度 15、`www.gstatic.com`）+ xray 日志 `tunneling request to tcp:www.gstatic.com:80`。**xray 发的是域名 atype=2，不是污染 IP**。系统 DNS 确实污染（`socket.getaddrinfo("www.gstatic.com")` → `['120.232.233.162']` 移动 CDN），但 xray 未用它。本机实验端口避开 18080（被占用），用 51430/51431。
- **真凶 = v3.4.9 的 DoH 单节点故障（放大器，非 churn）**：`AURA_DNS_VIA` 是 `select` 组且预热后 PUT 钉死单节点。铁证日志 `_tmp_v349_live_kernel.log`：`16:21:49 [TCP] mihomo --> 1.1.1.1:443 using AURA_DNS_VIA[218.153.195.94:1687]` → `16:22:24 [OpenVPN](218.153.195.94:1687) error reading packet ... did not properly respond` → `16:23:04 dial AURA_DNS_VIA ... dial tcp 218.153.195.94:1687: operation was canceled`。节点死后**全场域名解析崩，8 个隧道还活着却全部 -1**。
- **修法**：`build_dns_config(via)` 接受 str 或节点名列表（空列表抛 ValueError），`nameserver=[f"{DNS_OVER_HTTPS}#{n}" for n in names]`；`build_subscription_config` 传 `[p["name"] for p in proxies]` 铺到全部节点并发冗余；删除 `DNS_GROUP` select 组、`_select_dns_via()` 方法及其 PUT 调用；`connect_proxy` 仍传单 str（一键连接兼容）。`DNS_GROUP="AURA_DNS_VIA"` 常量保留为历史兼容（仅一处定义）；`validate_config` 逐条自校多 nameserver 的 `#引用`。测活判据/单轮中转制/真出网准入一律未动。
- **核心假设双重实证**：① 官方文档确认 mihomo 多 nameserver "queried in parallel with the fastest response winning"；② 针对 GitHub issue #2870（挂起 DoQ 上游阻塞健康应答的风险）做真实内核 A/B（`_tmp_doh_hang_ab.py`）：一个 DoH 上游永不返回、另一个健康，mihomo **6~7ms 即返回健康上游 A 记录**——**DoH 不受该 bug 影响，冗余在最坏场景成立**。实验踩坑：DoH 带 `#http代理` 出站会先发 `CONNECT`（本地实验须直连无后缀）；mihomo DoH 请求是 `GET /dns-query?dns=<base64url>`，查询在 URL 不在 body；配置里 `DIRECT` 是内置保留名不可重复声明（`-t` 会失败）。
- **门禁**：新增 `_tmp_v3410_test.py`（19 项：多节点生成/单节点 churn 仍可解析/零 PUT/逐条自校）；`_tmp_v349_test.py` 重定义为多节点语义（16 项）；`_tmp_v347_test.py`/`_tmp_v348_test.py`/`_tmp_persist_test.py` 版本断言同步 v3.4.10。**全套 16 套全绿**。`_tmp_doh_hang_ab.py` 属内核级 A/B（约 10s，不计入快速门禁）。
- **边界（诚实告知）**：churn 无法根治——真出网验证通过的节点仍可能几十秒后下线，个别 -1 仍会出现。本次修掉的是「一个节点死拖垮全场 DNS 解析」的代码放大器。真机 v2rayN 成功率仍需用户本地确认（本环境 churn 太剧烈，`ALIVE 0/152`，做不了稳定端到端对照）。
- **给用户的验证口径**：新 exe → 启动订阅 → 等「启动状态 ✓」→ v2rayN **刷新订阅**（别用旧缓存）→ 测速；若仍大面积 -1，要 v2rayN 测速日志 + Aura「启动状态」列截图继续按证据查，不猜。

## mihomo 配置层陷阱（`-t` 查不出，必须引擎自校）
- **明文 VLESS 恒需 `allow-insecure: true`**，否则内核正常启动但一个 listener 都不 Listen；`-t` 照样 rc=0 → 只能真实起进程+连端口算就绪。
- listener 必须用 `users: [{uuid}]`；无 `udp` 字段；`listen` 用 `0.0.0.0`（`"*"` 拒）；`ip-stack` 必须 map；非法 UUID 静默变形 → `is_uuid_v4` 严格自校；`-t` 不校验引用/端口 → `validate_config()` 全自校。
- **DNS `nameserver` 的 `#策略组/节点` 出站后缀 `-t` 也不校验** → v3.4.9 起 `validate_config()` 一并自校该引用（v3.4.10 起逐条自校多 nameserver）。
- `/proxies` 返回 `{"proxies": {name: {...}}}`（dict）。就绪判定：真实 TCP connect + 内核日志；netstat PID 对 mihomo 不可信。
- watchdog 绝不主动拨节点（按需握手会真连 VPN Gate）；预热拨号是唯一例外且只在 `start()` 后跑一轮。
- **控制器 API 坑：`timeout=35000` 会让内核返回 HTTP400 `Body invalid`；25000 及以下正常。200=`{"delay":N}`=可用、503=探测失败、504 body `{"message":"Timeout"}`=超时。**
- **订阅 HTTP 端点首次响应有冷启动延迟，测试 urlopen timeout 至少 15s**。
- mihomo CLI：`-d` `-f` `-t` `-v`；**`-h` 退出码是 1**（正常）。
- **引擎工作目录（`%TEMP%\aura_mihomo*`）在 `stop_all`/`disconnect_proxy` 时被删除**——要抓内核日志必须在停止前读。
- **`DIRECT` 是 mihomo 内置保留代理名**，配置 `proxies` 里再声明同名会 `-t` 失败（`proxy DIRECT is the duplicate name`）。

## 打包/交付与冒烟验证（教训汇总）
- **PyInstaller 无 `-y`**：必须先 `Remove-Item -Recurse -Force dist\AuraApp` 再构建；失败时 exe 已被删，陷阱链是构建失败 → `_restore_runtime.py` 又写缓存 → 更删不掉。构建前先查残留进程。构建命令：`py -3 -X utf8 -m PyInstaller --noconfirm AuraApp.spec`（在 `vpngateclient\` 目录）。**PowerShell 5.1 不支持 `&&`**（`&&` 会 ParserError），用 `;` + `$LASTEXITCODE` 判断。
- **`_restore_runtime.py` 实际在 `vpngateclient\_restore_runtime.py`，不在仓库根**（在 `C:\Tools2\freesub` 下直接跑会 `can't open file`）。打包后必须在其所在目录跑它还原缓存。
- **`_restore_runtime.py` 节点缓存陷阱（v3.4.8 修复）**：原无条件优先根 `cache\residential_nodes.json`（运行中的 app 会把它清空成 0 节点）→ 打包后把 dist 的真机 191 节点缓存冲成 0，用户打开 app 订阅列表直接空。已改为**选节点数最多的源**（root 0 / `_dist_backup` 191 → 选 191）。打包后务必核对 `dist\AuraApp\cache\residential_nodes.json` 节点数 > 0。
- **dist 删除失败的锁源不止 mihomo**：本 app 孤儿 **xray**（主进程 + probe1/probe2 探测进程）也会锁住 `dist\AuraApp\xray\`/`logs\`/`_internal\resources\xray\`。清理判据：`Win32_Process` 过滤 `Name='xray.exe'` 且 `ExecutablePath -like '*freesub\vpngateclient\dist\AuraApp*'` 才 kill；**v2rayN 的 xray（`C:\tools\v2rayN-windows-64\bin\`）绝不碰**。
- **冒烟必须优雅关闭（`CloseMainWindow`），不能 `Stop-Process`**：强杀会把自带 xray 变孤儿锁住 dist。孤儿清理**按 PID + CommandLine/ExecutablePath 路径**精确处理：含 `vpngateclient\dist\AuraApp` = 本项目可清；`.agent2api\` 与 v2rayN 派生的 xray **绝不碰**。**崩溃脚本留下的孤儿 mihomo（CommandLine 含 `aura_mihomo`）会占住 30001 段**，内核日志表现 `bind: Only one usage of each socket address`——按 CommandLine 精确清后再测。
- **优雅关闭后进程退出可能慢于 6s**（v3.4.10 冒烟：`CloseMainWindow=True` 后等 6s 仍 `STILL_RUNNING`，再等即 `ALREADY_GONE`）——属正常收尾，勿误判为卡死。探针 `_tmp_win_probe.py` 空等窗口 15×4s=60s，窗口不存在时会超时，不是失败信号。
- **下载 mihomo 资产的坑**：标准构建名 `mihomo-windows-amd64-<tag>.zip`（无 `-v1`/`-goXXX` 后缀）。
- **GUI 冒烟「进程活着但无窗口」≠ 卡死**；判 GUI 已起：类名 `TkTopLevel` + 标题前缀 `Aura `。探针 `_tmp_win_probe.py`、`_tmp_shot.py` 保留复用。EnumWindows 回调里不能用外层变量赋值（闭包陷阱）。
- **PowerShell 内联 Python 多行带引号必翻车**（再次验证）；超过一两行一律写临时 `.py` 再跑。PowerShell 对中文 pattern 的 `Select-String` 也因 GBK 全落空——日志匹配用 `py -3 -X utf8` 临时脚本读。**PowerShell `-f` 格式串里写 `$d.fetched_at` 这类带点变量会因 `:` 解析报错，一律写临时脚本。**
- **交付一致性铁律**：核对 `AuraApp.exe` mtime 晚于 gui.py/core.py/mihomo_engine.py/texts.py。
- **回归门禁（改 gui/引擎后必跑，全绿才打包，当前 16 套）**：`_tmp_mihomo_conf_test.py`（84 项）、`_tmp_mihomo_gui_check.py`（AST+eng.* 调用+红线扫描）、`_tmp_precheck_test.py`、`_tmp_sub_url_test.py`、`_tmp_conn_gate_test.py`、`_tmp_conn_engine_test.py`、**`_tmp_persist_test.py`（v3.4~v3.4.10 全部断言 + 版本/TCP 经中转标 relayed_only + 单轮测活/订阅默认中转/netsh 无闪窗/表格 diff/日志防抖/URL 缓存 + DoH 多节点冗余断言）**、`_tmp_multisel_test.py`、`_tmp_stamp_test.py`、`_tmp_relayed_test.py`（v3.4.7 语义变更后无需改）、`_tmp_freeze_fix_test.py`、`_tmp_v346_test.py`、`_tmp_v347_test.py`、`_tmp_v348_test.py`、**`_tmp_v349_test.py`（v3.4.10 重定义 16 项：多节点 nameserver/无单节点组/零 PUT/逐条自校）**、**`_tmp_v3410_test.py`（v3.4.10 专项 19 项：多节点生成/单节点 churn 仍可解析/零 PUT/逐条引用自校/日志文案）**。内核级 A/B `_tmp_doh_hang_ab.py`（挂起上游不拖垮健康上游，约 10s）单独跑、不计入快速门禁。
- **门禁里禁止硬编码行号做白名单**：`_tmp_v346_test.py` 原用行号 `1314` 豁免 Linux-only `ss` 分支，任何插入代码都会使行号平移导致伪失败；已改为按调用内容判定。同理源码断言要盯语义标识串——**v3.4.10 踩坑：断言 `"_select_dns_via" not in ENG` 因注释里保留该字样而假失败，必须改为方法定义级 `"def _select_dns_via" not in ENG` + 调用级 `"_select_dns_via(chosen)" not in ENG`**。
- `cache/residential_nodes.json` 顶层 dict，节点在 `data['nodes']`；`source=None` = freesubplus 订阅源（CDN，自带静态 ping_ms 且按 ping 预排序，存在 ping_ms=1 的行），`source=vpngate_official` = 官方源。**仓库根 `cache\residential_nodes.json` 可能是 0 节点**——数据源类门禁一律读 `dist\AuraApp\cache\residential_nodes.json`（真机 **191** 节点）；`_tmp_sub_url_test.py`/`_tmp_conn_engine_test.py`/`_tmp_mihomo_conf_test.py` 已 patch 到 dist 路径。
- **当前交付产物（v3.4.10）**：`dist\AuraApp\AuraApp.exe` 2026-11-26 18:02:47（8,871,648 bytes）；16 套门禁全绿；冒烟标题 `Aura · 住宅节点客户端 v3.4.10`、`UAC: NONE`、`CloseMainWindow` 优雅退出零残留（AuraApp/mihomo/xray 按路径复查）、30001-30120 无监听；dist 缓存 191 节点（restore 选 `_dist_backup` 191，构建前 dist 190、root 0）。v3.4.9 产物 16:19:20 已被覆盖。
- **vpngateclient/ 整体仍 untracked，v3.4.7/v3.4.8/v3.4.9/v3.4.10 均未提交/未推送**；是否提交等用户指示，勿擅自 commit/push。
