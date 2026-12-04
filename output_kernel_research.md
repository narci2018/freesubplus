# 内核选型调研结论（mihomo / sing-box / xray-core）

日期：2026-11-24　性质：源码 + 官方文档级核实　落盘说明：子智能体完成调研但报告文件未写出，本文件由主智能体按已核实事实补录。

## 判定

**mihomo 单内核即可闭环，不需要第二个内核。**

- OpenVPN 隧道：`proxies: - type: openvpn`（用户态内部 ip-stack）
- 对外暴露：`listeners: - type: vless`，每个 listener 用 `proxy:` 绑定一个 openvpn 节点或策略组
- 中转：节点字段 `dialer-proxy`（不再需要 OpenVPN 原生 `socks-proxy`）
- 订阅内容：`proxy-providers` 的解析器与 `parseProxies` 共用 `adapter.ParseProxy` → 允许 `type: openvpn`

因此彻底放弃：openvpn.exe + tap-windows6 + 系统路由 + 手搓 SOCKS5 服务端。

## ① mihomo OpenVPN outbound = 支持（源码钉死）

- `adapter/parser.go`：`case "openvpn": openVPNOption := &outbound.OpenVPNOption{...}; proxy, err = outbound.NewOpenVPN(*openVPNOption)`
- 实现：`adapter/outbound/openvpn.go`；协议栈 `transport/openvpn/`（client.go / config.go / push.go / control.go / data.go / mux.go / packetio.go / tlsauth.go / tlscrypt.go / tlscrypt_v2.go / lzo.go）
- 文档：`wiki.metacubex.one/config/proxies/openvpn/`
- 隧道走内部 ip-stack：`newIPStack(o.option.IPStack, push.Prefixes, mtu)` → **不建系统网卡、不写系统路由、不需要管理员权限**
- 版本线：v1.19.25 首版（auth-user-pass、AES-256-GCM）→ v1.19.26（CBC / CHACHA20-POLY1305 / comp-lzo / 多种 auth）→ v1.19.29（tls-crypt-v2、TLSAuth、服务端 soft reset 重连）→ v1.19.30（openvpn `ip-stack` option）→ v1.19.32（P_DATA_V1 AEAD additional data 修复）→ 最新 v1.19.34（2026-11-11）
- GUI 侧佐证：Clash Verge Rev v2.5.2+「新增 TrustTunnel、OpenVPN、Tailscale、GostRelay 节点展示与基础配置」

### 能力硬边界（新架构必须按此设计，不得假设）

| 项 | 事实 |
|---|---|
| 传输 | `OpenVPNOption` 只有 `proto: udp\|tcp`；`openPacketIO` 只 switch `ProtoUDP/ProtoTCP`；`ValidateInstallScriptSubset()` 对其它值报 `unsupported openvpn proto` → **不支持 `transport: wss` / TLS-443 承载，「443 直连免中转」红利不成立，中转仍必需** |
| dev | 只接受 `tun`（`dev tap` 不支持） |
| cipher | 白名单仅 AES-128/192/256-GCM、AES-128/192/256-CBC、CHACHA20-POLY1305；BF-CBC/DES/RC4/CAMELLIA → fatal |
| auth | 仅 MD5/SHA1/SHA256/SHA384/SHA512 |
| key-direction | 只接受 `"1"` / `"0"` |
| ca | 必须内联 PEM |
| cert/key | 必须成对，否则必须给 `username` |
| tls-auth / tls-crypt / tls-crypt-v2 | 三者互斥 |
| UDP | `SupportUDP()` 恒真（`NewBase(... UDP: true)` 硬编码，不读 `option.UDP`） |
| push 过滤 | `parsePushReplyInner` 用 `switch fields[0]` **静默忽略未知 push 选项**；有 `PushReply.Redirect/BlockIPv6/DNS/Routes` 字段但不写系统路由、不改系统 DNS。等价 `pull-filter` / `route-nopull` 的开关**不存在**（sing-box 有） |
| TLS 校验 | `client.go tlsConfig()` 固定 `InsecureSkipVerify: true` + 自定义 `VerifyConnection`（用 `config.CA` 建 roots、`KeyUsages: [ExtKeyUsageServerAuth]`，等价 `remote-cert-tls server`）+ `RenegotiateFreelyAsClient`。无 `verify-x509-name` / `tls-version-min` / `peer-fingerprint` / `remote-cert-ku` 可配置项 |

## ② sing-box：OpenVPN 不是 outbound

- `/configuration/outbound/` 类型表**无** openvpn
- OpenVPN 以 **endpoint** 存在：`/configuration/endpoint/openvpn-client/`（since 1.14.0），字段最全：`username/password`、`tls.control_wrap`(tls_auth/tls_crypt/tls_crypt_v2)、`pull_filters{action,text}`、`route_no_pull`、`redirect_gateway`、`fragment`、`mss_fix`、`data_ciphers`、`system`(=false 用内部栈)、`on_demand`(1.15.0)；另有 `openvpn-server` 与 DNS server `openvpn`
- 中转链用 Dial Fields 的 `detour`（上游 outbound tag；设了它其它 Dial 字段全被忽略）
- 定位：**备胎**。仅当需要 pull-filter/route-nopull 级精细控制时才值得切换集成方式

## ③ xray-core：无 OpenVPN outbound

官方 `config/outbounds/` 清单 = Blackhole / DNS / Freedom / HTTP / Loopback / Shadowsocks / Socks / Trojan / VLESS / VMess / WireGuard / Hysteria / MASQUE。**不含 openvpn**。

## ④ 源地址与绑定机制（旧方案死因的结构性解药）

- **mihomo 在 Windows 走「绑接口索引」而非「bind 源 IP」**：`component/dialer/bind_windows.go` 的 `bind4/bind6` 用 `setsockopt(IP_UNICAST_IF / IPV6_UNICAST_IF, ifaceIdx)`；`bindIfaceToDialer` 只取 `iface.ResolveInterface(name).Index`；入站同理。这就是新方案天然避开 `10049` 的机理。
- mihomo **没有**「绑定指定源 IP」字段：节点级/全局只有 `interface-name`；`bind-address` **仅用于入站**。
- xray：outbound `sendThrough`（默认 `0.0.0.0`，支持 IPv6 CIDR、特殊值 `origin`/`srcip`）+ `sockopt.interface`（官方注明含 Windows）。
- sing-box Dial Fields：`bind_interface` / `inet4_bind_address` / `inet6_bind_address`；`bind_address_no_port` / `routing_mark` / `netns` 仅 Linux。

### mihomo VLESS 入站 = 支持

`listener/parse.go`：`case "vless": IN.NewVless(vlessOption)`。
`listeners` 通用字段（文档 `config/inbound/listeners/`）：`name`（可被 IN-NAME 匹配）/ `type` / `listen` / `port`（支持 ports 段）/ `rule`（用 sub-rule 作该入站的出站规则）/ **`proxy`**（直接指定出站代理或策略组，非空则名称必须合法）。
→ 多节点分流首选「每 listener 一个 `proxy:`」，规则为辅。路由侧另有 `IN-PORT` / `IN-NAME` / `IN-TYPE` / `IN-USER`。

### 局域网暴露面（全在 `config/config.go` 的 `General.Inbound`）

`allow-lan`、`bind-address`（默认 `"*"`，文档「绑定地址，仅允许其他设备通过这个地址访问」）、`lan-allowed-ips` / `lan-disallowed-ips`、`authentication` / `skip-auth-prefixes`。

## ⑤ 订阅与链接格式

- mihomo provider：`adapter/provider/parser.go` + `provider.go` 的 `NewProxiesParser` 共用 `adapter.ParseProxy` → **订阅内容允许 `type: openvpn`**；内容格式 = YAML `proxies:` 或 URI 列表或 base64（官方 issue #422 维护者原话「支持 v2rayN 样式与 Xray 标准样式链接」）
- `override` 支持 `udp` / `skip-cert-verify` / `name-cert-verify` / `dialer-proxy` / `interface-name` / `ip-version` / `additional-prefix|suffix` / `proxy-name` / `override-expr`
- `exclude-type` 按 `type` 字段（`|` 分隔，非正则）；`filter` / `exclude-filter` 按 `name`（regexp2，`` ` `` 分隔；注意 filter 为空会产生 1 个空正则仍能匹配）
- **mihomo 无订阅导出端点**：`/api/` 全量端点表（2026-07-03）没有 `GET /subscriptions/{id}`，只有 `/providers/proxies/*`、`/proxies/{name}/delay`、`PUT /configs?force=true`、`/storage/{key}`(≤1MB JSON)。→ 对外订阅文本需客户端自行生成（仅静态文本，不含协议实现）
- v2rayN 侧：`VLESSFmt.cs` 取 `IdnHost/Port/#fragment/UserInfo=uuid`，query `encryption`/`flow`/`security`；`BaseFmt.cs` key 含 `security,sni,alpn,fp,pbk,sid,spx,pqv,ech,vcn,pcs,fm,type(raw/ws/httpupgrade/xhttp/grpc/kcp),headerType,host,path,mode,extra,authority,serviceName,seed,mtu`；官方 Wiki 订阅支持 VMess/ss/SOCKS/VLESS/trojan/Hy2/TUIC/WireGuard/Anytls；`ConfigHandler.AddBatchServers → AddBatchServersCommon` 处理 base64 换行分隔链接列表
- **明文 VLESS 合法性**：xray 官方 WARNING 规定 `streamSettings.security: "none"` 仅当对端是 private 地址/受信网络或启用 VLESS Encryption 才允许 → **局域网 v2rayN 用明文 VLESS 属官方允许场景**，不必强上 TLS/Reality

## ⑥ 旧方案死因的官方语义对照

- `NL_DAD_STATE`：`NldsInvalid / Tentative / Duplicate / Deprecated / Preferred`
- `Get-NetIPAddress -AddressState` 官方定义 **Deprecated = 不再用于建立新连接**，已有连接继续使用
- `bind()` 错误表 `WSAEADDRNOTAVAIL (10049)` = 「The requested address is not valid in its context」→ 与实测 `bind 10.244.232.29 失败 (10049)` 完全一致
- 相关开关：`WeakHostSend/WeakHostReceive`（默认 Disabled）、`IgnoreDefaultRoutes`、`RouterDiscovery`、`AutomaticMetric`
- tap-windows6 `README.rst` **未**记载 disconnect 时 IP 状态语义（此子结论仍未官方证实）

## ⑦ VPN Gate `.ovpn` 实际指令词表（实测样本 `vpngateclient/test_vpn.ovpn`，SoftEther/PacketiX 自动生成模板）

存在：`dev tun`、`proto tcp|udp`、`remote <ip> <port>`、`cipher AES-128-CBC`、`data-ciphers AES-128-CBC`、`auth SHA1`、`resolv-retry infinite`、`nobind`、`persist-key`、`persist-tun`、`client`、`verb 3`、内联 `<ca>` / `<cert>` / `<key>`（cert/key 是 dummy，模板为 iOS 客户端兼容而塞）、`auth-user-pass`。
191 个配置**全部无** `tls-auth` / `tls-crypt`（`core.py` 注释已记录，故 TLS 兜底不计入判活）。
→ 与 mihomo 支持面吻合：AES-128-CBC + SHA1 + dev tun + 内联 ca 均在支持范围内。

转换器需丢弃/忽略：`dev-node`、`redirect-gateway`、`route` / `route-metric`、`dhcp-option`、`block-outside-dns`、`socks-proxy` / `http-proxy`(+`-retry`)、`pull-filter`、`persist-*`、`resolv-retry`、`nobind`、`verb`、`auth-nocache`、`client`。
