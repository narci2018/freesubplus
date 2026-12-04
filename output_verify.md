# bridge.py 既有源码修复验证报告

- 验证时间：2026-11-24
- 工作区：`C:\Tools2\freesub`，客户端 `vpngateclient\`
- 任务性质：只验证既有源码修复，**未改产品代码、未触发真隧道 / UAC / 提权 / E2E、未动系统路由 / 代理 / DNS、未无差别 taskkill openvpn**
- 总判定：**全部通过，未发现语法错误或方法截断，bridge.py 无需任何修改**

---

## 1. 编译验证

**命令**
```
py -3 -X utf8 -m py_compile vpngateclient\vpngate_client\bridge.py vpngateclient\vpngate_client\gui.py; Write-Output "EXITCODE=$LASTEXITCODE"
```
（工作目录 `C:\Tools2\freesub`）

**退出码**：0

**关键输出**：仅为 `EXITCODE=0`，无任何 SyntaxError / Traceback。

**结论**：`bridge.py` 与 `gui.py` 均可正常编译，无语法错误。

---

## 2. AST 静态断言（方法完整性 + 修复点核对）

**脚本**：`vpngateclient\_tmp_ast_check.py`（本次新增，AST 解析，不 import bridge，零副作用）
**命令**
```
py -3 -X utf8 _tmp_ast_check.py; Write-Output "EXITCODE=$LASTEXITCODE"
```
（工作目录 `C:\Tools2\freesub\vpngateclient`）

**退出码**：0；**断言失败数：0**

**关键输出（实际发现的全部方法）**
```
模块级函数: primary_lan_ip, _ensure_wintun_adapters, _fw_add, _fw_remove,
            relay_nodes_snapshot, purge_bridge_state, _flag_of, node_label,
            is_udp_node, _is_ip, _resolve_via_tunnel_dns
SocksIngress     (9): __init__, start, stop, running, _accept_loop, _handle, _rx, _dial, _pipe_bidir
BridgeRelay      (6): __init__, reset_exclude, rotate, ensure, socks, stop
BridgeTunnel    (11): __init__, _build_config, _finalize_config, start, _wait_ready,
                      _parse_tunnel_ip, _parse_tunnel_gw, _clean_stale_routes, _last_log_line, stop, alive
SubscriptionServer (8): __init__, set_tunnels, start, running, stop, _loop, _handle, _render
BridgeManager    (9): __init__, is_running, ready_tunnels, start, handle_auth_failure,
                      _refresh_loop, refresh_subscription, stop_all, status_lines
```

**归属澄清（任务描述与实际代码的一处出入）**：任务文字把 `purge_bridge_state`、`_ensure_wintun_adapters` 列在“BridgeManager 关键方法”里，但源码中它们是**模块级函数**（bridge.py 第 137 行 / 第 69 行），不是 BridgeManager 的方法。已按代码真实归属断言，两者均存在；BridgeManager 自身 8 个关键方法齐全。这属于任务描述措辞问题，不是代码缺陷。

**方法截断专项结论**：历史踩坑点（`running` property、`_refresh_loop`、相邻方法被插入块截断）均未复现——`SubscriptionServer.running`、`SocksIngress.running`、`BridgeTunnel.alive` 三个 property 均在；`BridgeManager._refresh_loop` 之后仍完整保留 `refresh_subscription`、`stop_all`、`status_lines`；五个类全部结构完整。

**五处待验证修复的代码级核对（全 PASS）**
| 修复点 | 证据 | 结果 |
|---|---|---|
| `is_udp_node()` 依据 proto 指令 | 读 `ovpn_config` 正则 `proto`，无指令才回退 `protocol` 字段 | PASS |
| BridgeManager.start 跳过 UDP | `is_udp_node(node)` + `skipped += 1` + 返回值 `"skipped": skipped` | PASS |
| BridgeTunnel.stop 等进程死透 | `_proc.wait(timeout=8)` | PASS |
| AUTH_FAILED 两阶段重建 | `time.sleep(1.5)` 且顺序为「全停 → sleep → 统一拉起」 | PASS |
| connect-retry-max | `_build_config` 中 `connect-retry-max 4` | PASS |

---

## 3. 既有验证套件

**脚本**：`vpngateclient\_tmp_bridge_verify.py`（原有文件，未改动）
**命令**
```
py -3 -X utf8 _tmp_bridge_verify.py; Write-Output "EXITCODE=$LASTEXITCODE"
```

**退出码**：0；**7 个分组全部通过，0 失败**（末行 `全部验证通过: BRIDGE UNIT-LEVEL GREEN`）

**关键输出摘要**
- 第 1 组 编译：`COMPILE OK: bridge.py + gui.py`
- 第 2 组 socks:// 链接格式：`PASS: scheme/host/port/fragment 全部符合 v2rayN 解析预期`
- 第 3 组 订阅渲染：`socks://192.168.11.42:18190#🇯🇵 日本 | ...`，`PASS: ... LAN 设备可解析且指向本机`（未含 127.0.0.1）
- 第 4 组 隧道配置净化/注入：`PASS: 净化 + 注入全对`（生成配置可见 `proto tcp`、`socks-proxy 127.0.0.1 28110`、`dev-node tunbr0`）
- 第 5 组 PUSH_REPLY 解析：`PASS: PUSH_REPLY -> 10.66.0.34; 无 ifconfig -> None`
- 第 6 组 SOCKS5 真实会话：`PASS: 握手 + CONNECT + 转发全链路 OK (echo 回 b'Echo:hello-bridge')`——仅本地 127.0.0.1 回环，未触及系统网络
- 第 7 组 UDP ASSOCIATE：脚本自身标注“入口已停，跳过”（原有设计，非失败项）

---

## 4. is_udp_node() 新增单测

**脚本**：`vpngateclient\_tmp_is_udp_test.py`（本次新增，未改产品代码）
**命令**
```
py -3 -X utf8 _tmp_is_udp_test.py; Write-Output "EXITCODE=$LASTEXITCODE"
```

**退出码**：0；**13 个用例全部通过，0 失败**

覆盖情况（逐条 PASS）：
1. `proto udp` → True
2. `proto tcp` → False
3. 订阅源 `protocol='tcp'` 但配置为 `proto udp` → **True（字段不可信，以配置为准）**
4. 订阅源 `protocol='udp'` 但配置为 `proto tcp` → **False（同上，反向验证）**
5. 无 proto 指令 → 回退 `protocol='udp'` → True
6. 无 proto 指令 → 回退 `protocol='tcp'` → False
7. 大小写 `PROTO/UDP` + 多余空格 → True
8. 制表符缩进与分隔 `proto\t\ttcp` → False
9. 混合大小写 + 制表符 + CRLF `PrOtO\tudp\r\n` → True
10. `proto tcp6-client` → False（`startswith("tcp")` 覆盖 tcp 家族）
11. `proto udp6` → True
12. 空 ovpn_config 回退 `protocol='tcp'` → False
13. 字段与配置均缺失 → True（保守判 UDP 并跳过，符合桥接只接 TCP 的安全取向）

---

## 5. 失败项根因判断

**本次无任何失败项。** 编译、AST 断言、既有套件、新增单测四类验证退出码均为 0，无需按任务第 5 条修改 bridge.py。

---

## 6. 验证边界（诚实声明）

- 本次是**静态 + 单元 + 本地回环**验证，按红线**未运行 exe、未触发 UAC / 提权、未跑真隧道 E2E**。
- 因此以下两点只做到**代码级存在性与顺序核对**，未做真机行为验证：
  1. 两阶段重建中 `_proc.wait(timeout=8)` / `sleep(1.5)` 对 TAP 句柄释放的实际效果；
  2. 跳过 UDP 节点在真实订阅列表上的过滤结果。
- 这两项仍需用户后续在真实环境（点「暴露为订阅」）确认；本次不对其运行时效果下结论。
- 提醒：v2.2 exe 打包时间 2026-11-24 15:12:07 **早于本次被验证的源码修改**，真机仍跑旧包；这些修复需重新打包后才生效。

## 7. 本次新增/改动文件

- 新增：`vpngateclient\_tmp_ast_check.py`（AST 完整性 + 修复点核对）
- 新增：`vpngateclient\_tmp_is_udp_test.py`（is_udp_node 单测）
- 新增：本文件 `output_verify.md`
- **产品代码 bridge.py / gui.py 未做任何修改。**
