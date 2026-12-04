# mihomo (Clash Meta) 内核化改造 — 实施报告

日期: 2026-11-24 · 环境: Windows 11 x64 / Python 3.x · 内核: Mihomo Meta **v1.19.30** `with_gvisor`

指令: 「不要再手搓 SOCKS5 和订阅服务，用新版 Clash Meta / Mihomo 内核支持 OpenVPN 协议，节点用 vless 协议暴露」

---

## 0. 结果一览

| 项 | 状态 |
|---|---|
| `vpngate_client/mihomo_engine.py`（新，唯一新增模块） | **1151 行，已落地** |
| `vpngate_client/gui.py` 接线 | **35 处 hunk / +102 −76 行**（备份 `gui.py.bak_mihomo`） |
| `build_installer.py` 随包内核 | 已加 `--add-binary mihomo.exe;resources/mihomo` + `--hidden-import` |
| `requirements.txt` | 加 `PyYAML>=6.0`（缺失时引擎自动退化为 JSON 渲染） |
| 静态配置测试 `_tmp_mihomo_conf_test.py` | **83 PASS / 0 FAIL** |
| GUI 静态完整性 `_tmp_mihomo_gui_check.py` | **FAILS: none**（20/20 方法、`eng.*` 全部存在） |
| GUI 冒烟 `_tmp_mihomo_gui_smoke.py` | OK（真实建窗，防火墙桩掉） |
| **GUI+内核全链路** `_tmp_mihomo_gui_live.py` | **OK（6 入站真上线，切中转自动重启，停止零残留）** |
| 引擎裸生命周期 `_tmp_mihomo_live.py` | OK（0.7s 启动、`started 6 / failed 0`、`proxies 20`） |
| `py_compile` | `mihomo_engine.py` / `gui.py` / `bridge.py` / `build_installer.py` 全通过 |
| 红线自检 | 无 `taskkill`；无系统路由/代理/DNS/TAP 写入；未触碰 v2rayN / Clash Verge 配置；无孤儿进程、无残留防火墙规则、`%TEMP%\aura_mihomo` 已清空 |

旧的 `bridge.py`（1052 行，openvpn.exe + tapctl + 手写 SOCKS5/HTTP 订阅）**按约定保留在磁盘，但 `gui.py` 已零引用**（grep `_bridge|BridgeManager|from .bridge` → 无命中）。

---

## 1. 架构变更

```
旧: gui → bridge.py → openvpn.exe + tapctl TAP + 系统路由 + 手写 SOCKS5(18120) + 手写 HTTP 订阅(18169)
新: gui → mihomo_engine.py → 单个 mihomo.exe 进程
        ├─ proxies[]:  type: openvpn   (.ovpn 直接编译, 每节点一个)
        ├─ proxy-groups: SUBRELAY      (中转下沉为内核原生出站, dialer-proxy 挂接)
        ├─ listeners[]: type: vless    0.0.0.0:30001..30016, 每个 pin 一个 proxy
        └─ external-controller: 127.0.0.1:30100 (仅状态查询)
输出: vless://<uuid>@<局域网IP>:3000i?encryption=none#<名称>  → v2rayN 剪贴板批量导入
```

不再需要：`openvpn.exe`、`tapctl.exe`、TAP/TUN 网卡、`route add/delete`、管理员权限、任何手写协议服务器。
`wintun.dll` 不需要：`with_gvisor` 标签 = 内核用户态协议栈，`dev tun` 由 gvisor netstack 承载，不创建真实网卡。

## 2. 落地文件与关键位置

| 文件 | 位置 | 内容 |
|---|---|---|
| `mihomo_engine.py` | 常量 51–76 | `LISTENER_PORT_BASE=30001`、`MAX_LISTENERS=16`、`CONTROLLER_PORT=30100`、`RELAY_GROUP=SUBRELAY`、`RESERVED_PORTS`、`SUPPORTED_CIPHERS/AUTHS` |
| | 122 `primary_lan_ip()` | 按默认路由 metric 取局域网 IPv4，**绝不返回 127.0.0.1** |
| | 171 `find_mihomo_binary()` | `RESOURCE_DIR/resources/mihomo` → `tools/bundle/mihomo` → `APP_DIR/mihomo` → PATH（与 `XrayManager` 同源口径） |
| | 226 `_port_acceptable` / 239 `_new_uuid` / 251 `is_uuid_v4` | 端口范围 + 保留段 + 实测空闲；UUID 严格 RFC4122 v4 + 变体位 |
| | 267 `parse_ovpn()` | 保序拆顶层指令 + `<block>`，不做语义猜测 |
| | 302 `build_proxy_from_ovpn()` | 硬性支持面校验，见 §3 |
| | 459/543 `build_relay_proxy(s)` | 中转节点 → 内核原生出站（vless/trojan/ss/reality/grpc…），上限 12 |
| | 567 `build_subscription_config()` | 组装 dict，无 `mixed-port`/`socks-port`、`profile.store: false`、`rules: [MATCH,DIRECT]` |
| | 609 `validate_config()` | 补 `-t` 查不出的一切，见 §5 |
| | 690 `MihomoEngine` | `start/_make_listeners/_validate/_controller/health/_await_ready/_listener_errors/_watchdog_loop/stop_all/subscription_text/endpoint_summary/write_subscription_file` |
| `gui.py` | 371–372 | `SUB_VLESS_PORT_BASE/SUB_MAX_NODES` |
| | 397 | `_sub_default_is_udp` → `mihomo_engine.is_udp_node`（同一 `proto` 口径） |
| | 907–961 | 订阅视图：文案改「vless 端点:」「复制订阅」「入站状态」 |
| | **1675 `_engine()`** | 懒建单例，取代 `BridgeManager` |
| | **1682 `_sub_link_text()`** | 就绪节点 vless 链接 |
| | 1698–1809 | 暴露弹窗：原理说明 + 「＋加入订阅列表」+「复制订阅内容」 |
| | **1811 `_stop_expose()`** | `eng.stop_all()` |
| | **1828 `_sub_url()`** | 运行中 → `endpoint_summary()`；未启动 → `vless://<ip>:30001..30016 (未启动)` |
| | 1865–1907 | `_refresh_sub_table` 状态列：`✓ vless 入站 :30001` / `… 内核下发中` / `✗ <原因>` |
| | **1909 `_poll_sub_status()`** | 2s 轮询 `runtime_snapshot()`（仅内存，不落盘） |
| | **1938 `_launch_engine()`** | 后台线程 `eng.start(nodes, relay_nodes=…)`；中转候选 GUI 侧亚太预排序 |
| | 1986 `_on_sub_copy_url()` | 复制 vless 链接正文（不是 http 地址），并播报条数 |
| | **2658 `_on_close()`** | 保留 `clear_system_proxy` / `_local_proxy.stop` / `core.shutdown_upstream`；**删除** `_cleanup_stale_routes`；`_bridge` → `_mihomo.stop_all(silent=True)` |

## 3. .ovpn → `type: openvpn` 支持面（判定顺序即拒绝顺序）

**直取字段**：`remote` host/port（取最后一条）、`proto`（`tcp/tcp4/tcp-client→tcp`，`udp/udp4→udp`）、`dev`、`cipher`、`auth`、`data-ciphers`/`ncp-ciphers`、`<ca>` `<cert>` `<key>` `<tls-auth>` `<tls-crypt>`、`key-direction`、`comp-lzo`（`no` 视为关）、`auth-user-pass`（可带文件名参数）。

**固定注入**：`ip-stack: {mode: auto}`（内核要求 map，标量会被拒）、`udp: true`。

**必须拒绝（抛 `OvpnUnsupported`，GUI 行内显示原因）**：
`dev tap`（二层桥接内核不支持）· `proto` 缺失或非 tcp/udp（如 `sic`）· 无 `remote` 或端口非法/越界 · cipher 不在白名单（`BF-CBC`/`DES-CBC`/`RC2-CBC`/`ARC4`…）· `auth` 不在白名单（`SHA`/`SHA224`/`RMD160`…）· 缺内联 `<ca>` PEM · `<cert>`/`<key>` 不成对 · `tls-auth`+`tls-crypt`+`tls-crypt-v2` 同时出现 · `tls-auth`/`tls-crypt` 静态密钥不是正好 256 字节 · `tls-crypt-v2`（需同时提供 key+keks）· 无证书又无凭证。
`AES-CBC` → 归一为 `AES-128-CBC`；`SHA-1` → `SHA1`；`data-ciphers` 过滤后把 `cipher` 置顶；`key-direction` 只允许 0/1。

**绝不伪造 dummy cert/key**（内核 `ValidateInstallScriptSubset` 对 PEM 是硬校验）；仅在「无客户端证书」时才兜底 VPN Gate 公共账号 `vpn/vpn`，有 `<cert>` 时不越权注入 `username`。

**`proto` 以 .ovpn 文本为准**，不信订阅源的 `protocol` 字段。

**真实语料结果**：`cache/residential_nodes.json` **198/198 全部转换成功，零拒绝**（全 `dev tun` + 内联 `<ca>/<cert>/<key>`、`cipher AES-128-CBC`、`auth SHA1`、`data-ciphers AES-128-CBC`；TCP 163 / UDP 35）。`test_vpn.ovpn`（SoftEther 样例）同样通过。

## 4. 中转（Relay）策略

mihomo 的 `type: openvpn` **没有 `transport: wss`**，无法自己走 WebSocket 到中转，因此中转下沉为内核原生出站：

- `build_relay_proxies()` 把中转缓存（`cache/relay_subscription.json`，实测全为 `vless + ws + tls`）转成 12 个原生代理 `AURA-RELAY-01..NN`；
- 生成 `proxy-groups: [{name: SUBRELAY, type: select, ...}]`，`interval: 600 + lazy: true` = 静态选线不漂移；
- 每个 openvpn 出站挂 `dialer-proxy: "SUBRELAY"`；
- 中转关闭 / 候选全部无法表达 → 摘掉 `dialer-proxy` 直连，并在日志说明；
- **从不使用** OpenVPN 原生 `socks-proxy` 指令（与内核模型冲突，且会绕过内核连接管理）。

## 5. 内核 `mihomo -t` 查不出、必须自己断言的东西（血泪）

| 陷阱 | 证据 | 处置 |
|---|---|---|
| **明文 VLESS 必须有 `allow-insecure: true`**，否则进程正常启动但**一个 listener 都不监听** | `listener/sing_vless/server.go:275`：`decryption == nil && !AllowInsecure` → 报错；`-t` 完全不报（本仓库用反例实测 `-t` rc=0） | listener 恒写 `allow-insecure: true`；`validate_config` 缺失即抛错 |
| 顶层 `uuid:` 无效 | `listener/inbound/vless.go` `VlessOption` 只有 `users []VlessUser` | 用 `users: [{uuid: …}]` |
| `decryption: auto` / `none` 会被拒 | `invaild vless decryption value: auto`（内核原文拼写如此） | 不写 `decryption` |
| `ip-stack` 必须是 map | 标量解析失败 | `ip-stack: {mode: auto}`（`mode: system` 也不接受） |
| listener 无 `udp` 字段 | `VlessOption` 未定义 → 静默忽略 | 不写 |
| `listen: "*"` 被拒 | `netip.ParseAddr("*"): unable to parse IP` | `listen: 0.0.0.0` + 顶层 `bind-address: "*"` + `allow-lan: true` |
| 非法 UUID **不报错而是变形** | `common/utils/uuid.go` `UUIDMap` 解析失败时回退 V5(namespace) | `is_uuid_v4` 严格正则自校（历史 `invalid uuid` 根因） |
| `listeners[].proxy` / `dialer-proxy` 名称引用不校验 | 实测 `-t` rc=0 | 校验存在性，悬空即抛 |
| 端口重复 / 越界 / 保留段 / listener 数量 | `-t` 不查 | 全查，并额外实测 bind 空闲 |

## 6. 就绪判定与生命周期

- 就绪 = **真实 `127.0.0.1:<port>` TCP connect 成功** + 解析内核日志 `Listener <name> listen err:` 作为失败原因。netstat 的 PID 列对 mihomo 不可信（按接口 `IP_UNICAST_IF` 绑定），不作为依据。
- 控制器查询：`/version`、`/proxies`（返回形状是 `{"proxies": {"<name>": {...}}}`，**dict 不是 list**），带 `Authorization: Bearer <secret>`。
- watchdog（10s）**绝不主动拨号**：mihomo 的 openvpn 出站是按需握手，主动探测会真的去连 VPN Gate。它只做：进程存活 → 意外退出整排标 failed；`starting` 行端口上线后提为 `up`；内核日志 `listen err` → 写行内原因；`/proxies` 历史错误同步进 detail。
- 工作目录 `%TEMP%\aura_mihomo\<YYYYmmdd-HHMMSS>`（`config.yaml` + `kernel.log` + `geodata/`），`stop_all` 删规则、删目录、`terminate(pid)` —— **只 terminate 自己 spawn 的那个 pid，绝不 `taskkill /IM`**。
- 防火墙：`netsh advfirewall` 先删后加规则 `AuraApp VLESS Listeners`（TCP，仅本功能端口），失败只警告不致命（非管理员场景）。

## 7. 实测证据

`_tmp_mihomo_gui_live.py`（真实 Tk 主循环 + UI 队列 + 2s 轮询 + 真内核进程）：

```
LOG [内核] 中转下沉内核: SUBRELAY <- AURA-RELAY-01..06
LOG [内核] 配置通过内核校验 (mihomo -t)
LOG [内核] 进程已启动 pid=18552
LOG [内核] 订阅就绪 6 个入站 (失败 0, 不支持 0); 中转 启用
is_running: True  ready: 6
snapshot: {'106.174.18.41:1694': ('up', 30001), ... 6 个全 up}
table rows: [('106.174.18.41:1694','connected','✓ vless 入站 :30001'), ...]
entry: vless://192.168.11.42:{30001,30002,30003,30004,30005,30006} (6 节点)
clipboard lines: 6 | all vless: True | no loopback: True
health: {'ok': True, 'version': 'v1.19.30', 'meta': True, 'proxies': 20}
切中转 -> 自动重启: ready 6, kernel 'proxy listening' count: 6, listen err count: 0
after stop: running=False ready=0 workdir exists=False
on_close done: True | subprocess 调用: [['clear_system_proxy'], ['shutdown_upstream']]
on_close 未碰 route/tapctl/netsh/taskkill: True []
```

裸引擎 `_tmp_mihomo_live.py`：`start` 0.7s，`{'started': 6, 'failed': 0, 'skipped': 0}`；内核日志逐条 `Vless[aura-sub-3000N] proxy listening at: [::]:3000N`；6 个 OpenVPN 出站 `dialer-proxy='SUBRELAY'`；`SUBRELAY` Selector `now='AURA-RELAY-01'` `all=[AURA-RELAY-01..06]`；停止后 pid 死、端口不可连、目录消失。

全量规模：16 openvpn + 16 listener（89,696 字节 YAML）`mihomo -t` **rc=0**。

## 8. 未覆盖 / 待真机验证

1. **真实隧道流量**：本机不对 VPN Gate 节点拨号（避免大量真实握手），因此「vless 入站 → openvpn 拨通 → 出口 IP 变成对应国家」这一段只有协议层证据，没有端到端 HTTP 证据。
2. **局域网另一台设备的 v2rayN 导入**：需要第二台机器/手机验证订阅粘贴与连通。
3. **非管理员场景下的防火墙规则**：`netsh add rule` 需 UAC，本轮按约定不申请提权，只做了失败软告警路径的代码走查（live 测试桩掉了 netsh）。
4. **`<ca>` 过期 / `remote-cert-tls` 严格性差异**：VPN Gate 公共节点证书轮换后，内核握手会失败并反映在行内 detail，但具体报错文案未采集。
5. **UDP 节点经 vless UDP 转发**：35 个 UDP 节点排在端口尾部（TCP 优先），实际 UDP 转发稳定性未在真机验证。

## 9. 遗留（本轮不做）

- `gui.py:48 tap_ip_hint_ok()` 与 `_teardown_tunnel()` 仍服务**主 App 的 openvpn.exe 直连路径**（`core.py:1943 _cleanup_stale_routes` 被 `core.py:2510` 调用）。订阅暴露已彻底不碰 TAP/路由，但若连直连路径也迁到内核，需要单独一轮（涉及 `core.py` + `tun_manager.py`，改动面远超本次「订阅暴露」范围）。
- `_tmp_mihomo_*` / `_tmp_step*` 等一次性脚本可按需清理（`_tmp_mihomo_conf_test.py`、`_tmp_mihomo_gui_live.py` 建议留作回归测试）。
