"""
vpngate_client.texts — 用户可见文案集中管理

所有界面文字与日志模板统一放在 DEFAULT_TEXTS; 首次运行时会在数据目录
(EXE 同目录, 或 %LOCALAPPDATA%\\AuraApp) 生成 strings.json, 用户可直接修改
该文件自定义文案, 修改后重启程序生效。代码中通过 t("key", **args) 取值,
缺失的键自动回退到内置默认文案, 因此用户删改坏了也不会导致程序崩溃。
"""

import json
import threading
from typing import Any, Dict

from .constants import DATA_DIR
from .logging_util import get_logger

logger = get_logger("texts")

STRINGS_FILE = DATA_DIR / "strings.json"

DEFAULT_TEXTS: Dict[str, Any] = {
    # ---------------- 窗口 / 品牌 ----------------
    "app.title": "Aura · 住宅节点客户端 v3.4.10",
    "app.brand": "Narci'ssus Aura",
    "app.subtitle": "住宅节点聚合 · 智能中转 · 系统代理",

    # ---------------- 顶栏 ----------------
    "topbar.elevate": "⬆ 提权重启",
    "topbar.refresh_sub": "🔄 刷新节点",
    "topbar.admin_yes": "🛡️ 管理员",
    "topbar.admin_no": "⚠️ 普通用户",
    "status.not_connected": "未连接",
    "status.ready": "就绪 ({n} 个节点)",
    "status.fetching": "● 正在拉取订阅...",

    # ---------------- 模式 ----------------
    "mode.label": "模式",
    "mode.tun": "🌐 TUN 全局接管",
    "mode.system": "🖥️ 系统代理",
    "mode.off": "⛔ 关闭",
    "mode.tip.tun": "💡 隧道经 mihomo 内核 (用户态 OpenVPN) 拨号, 无需 openvpn.exe/TAP/管理员; TUN 语义下系统代理一并指向内核出口",
    "mode.tip.system": "💡 浏览器等走系统代理的软件经内核 mixed 出口 → 住宅节点; 纯用户态, 零管理员/UAC",
    "mode.tip.off": "💡 仅进行节点测速/探活, 不建立 VPN 连接",

    # ---------------- 中转订阅栏 ----------------
    "relay.card_title": "🛰️ 中转节点",
    "relay.update": "⬇️ 更新中转订阅",
    "relay.mode_auto": "🤖 自动",
    "relay.mode_manual": "👆 手动",
    "relay.not_ready": "○ 中转线路未就绪 (正在启动, 官方源稍后自动重试)",
    "relay.ready": "● 中转线路: {mode} · {name} | {ping}ms | {speed} Mbps",
    "relay.quick_starting": "◌ 正在快速选线 (优先香港 <100ms)...",
    "relay.fetching": "◌ 正在拉取中转订阅...",
    "relay.pinging": "◌ 并发延迟测试 {done}/{total}...",
    "relay.sweeping": "◌ 后台测速 {done}/{total} · 当前 {name}",
    "relay.sweep_done": "✓ 后台测速完成, 已自动切换到最优节点",
    "relay.sweep_done_keep": "✓ 后台测速完成, 当前节点已是最优",
    "relay.manual_switched": "👆 已手动切换: {name}",
    "relay.cache_restored": "已从本地缓存恢复中转节点: {name} ({ping}ms), 后台正在复测...",
    "relay.no_cache": "本地无中转缓存, 首次启动正在拉取订阅...",
    "relay.start_failed": "✗ 节点连接失败, 已保持原节点",
    "relay.opt_timeout": "超时",

    # ---------------- 工具条 ----------------
    "toolbar.country": "国家:",
    "toolbar.country_all": "全部国家 (所有)",
    "toolbar.search": "检索:",
    "toolbar.search_placeholder": "IP / 国家 / 运营商",
    "toolbar.sort_ping": "⚡ 延迟优先",
    "toolbar.sort_speed": "🚀 带宽优先",
    "toolbar.stats": "显示: {shown} / 总量: {total}",
    "toolbar.relay_node": "中转节点:",
    "toolbar.relay_node_hint": "选择机场节点 (超时沉底)",

    # ---------------- Tab / 表头 ----------------
    "tab.all": "🌐 全部节点",
    "tab.all_n": "🌐 全部节点 ({n})",
    "tab.direct": "⚡ 可直连 ({n})",
    "tab.relay": "🔁 需中转 ({n})",
    "tab.unreachable": "⛔ 不可用 ({n})",
    "col.country": "国家/地区",
    "col.addr": "节点地址",
    "col.proto": "协议",
    "col.conn": "连接",
    "col.ping": "实时延迟",
    "col.ping_timeout": "超时",
    "col.speed": "带宽",
    "col.uptime": "在线时长",
    "col.sessions": "会话",
    "col.operator": "运营商 / ISP",
    "conn.direct": "⚡ 可直连",
    "conn.relay": "🔁 需中转",
    "conn.unreachable": "⛔ 不可用",
    "conn.none": "—",

    # ---------------- 动作条 ----------------
    "action.connect": "🚀 一键连接",
    "action.disconnect": "🛑 断开",
    "action.batch_ping": "⚡ 批量测延迟",
    "action.classify": "🔍 直连检测",
    "action.single_ping": "🎯 测单节点",
    "action.speed_test": "📈 网络测速",
    "action.relay_switch": "🛰️ 启用中转",

    # ---------------- 日志区 / 占位 ----------------
    "log.title": "运行与连接日志",
    "log.clear": "清空",
    "loading.data": "⏳ 数据加载中，耐心等待...",
    "loading.relay": "⏳ 正在启动智能中转...",

    # ---------------- 运行日志模板 (中转/拉取/节点) ----------------
    "relay.log.parsed": "[中转] 订阅解析到 {n} 个节点, 开始并发延迟测试...",
    "relay.log.alive": "[中转] {alive}/{total} 个节点可达, 最优延迟 {ping}ms",
    "relay.log.all_dead": "[中转] 所有节点 TCP 均不可达, 请检查网络或订阅",
    "relay.log.quick_pick": "[中转] 快速选线: {name} ({ping}ms) 已启用, 全量测速在后台进行",
    "relay.log.quick_fallback": "[中转] 未找到 100ms 内香港节点, 暂用最低延迟节点: {name}",
    "relay.log.speed": "[中转] {name} -> {mbps} Mbps",
    "relay.log.switch": "[中转] 后台测速完成, 静默切换到更优节点: {name} ({ping}ms / {mbps} Mbps)",
    "relay.log.gate_fail": "[中转] vpngate 官方源对该机场出口限流, 已按带宽选最优 (刷新可恢复)",
    "relay.log.manual": "[中转] 用户手动选择节点: {name}",
    "relay.log.cache_node_dead": "[中转] 缓存的选中节点已失效: {name}, 自动改用最优可达节点",
    "relay.log.auto_switch_dead": "[中转] 当前选中节点不可达: {name}, 正在自动切换...",
    "relay.log.probe_fail": "[中转] 节点 {name} TCP 可达但出口不通 (TLS/SNI 失效), 正在逐个验证候选...",
    "relay.log.probe_ok": "[中转] 链路验证通过: {name} 出口可达",
    "relay.log.cache_save": "[中转] 订阅与测速结果已缓存到本地, 下次启动直接使用",
    "relay.log.updating": "[中转] 手动更新中转订阅: {url}",
    "relay.log.speed_only": "[中转] 延迟数据新鲜, 后台直接开始测速 (本轮仅执行一次, 不会重复)",
    "relay.log.sweep_complete": "[中转] 后台全量测速已全部完成, 本轮不再重复测试",
    "fetch.log.start": "[拉取] 正在通过中拉链路拉取节点: {url}",
    "fetch.log.success": "[成功] 成功获取 {n} 个可用节点，覆盖 {c} 个国家地区",
    "fetch.log.official_fail": "[提示] VPN Gate 官方源经中拉链路拉取失败, 本次仅显示订阅节点; 可点『更新中转订阅』后重试",
    "fetch.log.official_skip": "[提示] 中转尚未就绪, 本次跳过 VPN Gate 官方源",
    "fetch.log.cache": "[拉取] 已从本地缓存加载节点 (点击『🔄 刷新节点』获取最新数据)",
    "fetch.log.error": "[错误] 拉取节点失败: {err}",
    "fetch.log.cache_missing": "[拉取] 本地无节点缓存, 正在首次拉取...",
    "official.bg.start": "[官方源] 订阅节点已显示; 正在等待中转链路并后台拉取 VPN Gate 官方实时节点 (限流时自动重试)...",
    "official.bg.round": "◌ VPN Gate 官方源经中转拉取中 (第 {rnd}/{total} 轮, 被限流会自动重试)",
    "official.bg.merged": "[官方源] 已合并 {n} 个官方实时节点, 当前共 {total} 个节点",
    "official.bg.failed": "[官方源] 经多轮重试仍被限流, 稍后可点『刷新节点』再试 (不影响订阅节点使用)",

    # ---------------- 分类 / 探活 / 测速 / 连接 日志与提示 ----------------
    "dialog.title": "提示",
    "dialog.no_nodes": "当前无节点, 请先刷新订阅",
    "dialog.no_ping_target": "当前无可选节点进行测延迟",
    "dialog.no_selected": "请先在列表中选中一个目标节点",
    "dialog.connecting": "正在连接中，请稍候...",
    "dialog.pick_to_connect": "请先在表格中单击选中一个节点进行连接",
    "dialog.mode_off": "当前代理模式为【关闭】，请选择 TUN 或 系统代理 模式后再连接",
    "dialog.openvpn_title": "提示",
    "dialog.openvpn_msg": "v3.3 起连接引擎为 mihomo 内核 (用户态 OpenVPN), 无需安装 OpenVPN。",
    "dialog.elevate_title": "需要管理员权限",
    "dialog.elevate_msg": "TUN 全局模式与系统代理模式都需要管理员权限来修改虚拟网卡路由。\n\n程序将以管理员身份重新启动, 确认继续吗？",
    "dialog.elevate_fail": "提权失败或已取消。可右键程序选择【以管理员身份运行】。",
    "dialog.close_title": "退出确认",
    "dialog.close_msg": "VPN 连接仍在运行，退出将自动断开并恢复网络设置，确认退出吗？",
    "dialog.relay_busy_title": "中转节点未就绪",
    "dialog.relay_busy_msg": "『启用中转』已打开，但自动选线尚未完成或当前节点不可用。\n\n"
                            "选择『是』：本次改为本机直连该节点；\n"
                            "选择『否』：取消连接，等待中转就绪后再试。",

    "classify.log.start": "[分类] {mode}直连/中转检测 [{proxy}], 节点数: {n}...",
    "classify.log.auto": "自动",
    "classify.log.manual": "手动",
    "classify.progress": "分类检测 {done}/{total}",
    "classify.log.done": "[分类] 完成! 可直连 {direct} + 需中转 {relayed} + 不可用 {unreachable} = 全部 {total}",
    "classify.log.error": "[错误] 分类检测失败: {err}",
    "classify.proxy.upstream": "上游代理 {proxy}",
    "classify.proxy.direct": "直连",

    "ping.log.start": "[探活] 开始并发批量测延迟 [{proxy}]，目标节点数: {n}...",
    "ping.log.proxy_direct": "直连模式",
    "ping.log.done": "[探活] 批量测延迟完成！已按延迟重新排序。",
    "ping.log.one_start": "[探活] 正在探测单节点: {ip}:{port}...",
    "ping.log.one_result": "[探活] {ip}:{port} 探测结果: {ping} ms",
    "ping.progress.done": "探活完毕",

    "speed.log.start": "[测速] 正在启动带宽吞吐量实测 [{proxy}] (5秒下行采样)...",
    "speed.log.progress": "测速中: {mbps} Mbps ({secs}s)",
    "speed.log.done": "[测速] 实测完成，下行带宽速率: {mbps} Mbps",
    "speed.log.no_data": "[提示] 所有测速源均未返回有效数据。若已启用上游代理, 多为其出口不通或被限速, 可尝试关闭代理或更换代理出口",
    "speed.log.error": "[错误] 测速异常: {err}",
    "speed.text.running": "测速中...",

    "connect.log.prepare": "[连接] 准备连接至 [{mode} 模式]: {flag} {country} ({ip}:{port})",
    "connect.log.relay_on": "[连接] 『启用中转』已打开: OpenVPN 将经选中中转节点链式连接 (socks-proxy)",
    "connect.log.relay_off": "[连接] 『启用中转』已关闭: OpenVPN 本机直连节点",
    "connect.log.relay_on_sys": "[系统代理] 『启用中转』已打开: VPN 隧道经选中中转节点拨号, 流量从住宅节点出口",
    "connect.log.relay_off_sys": "[系统代理] 『启用中转』已关闭: VPN 隧道本机直连节点拨号, 流量从住宅节点出口",
    "connect.log.error": "[连接] 连接异常: {err}",
    "connect.log.disconnect": "[连接] 用户手动请求断开当前连接...",
    "connect.status.tunnel": "正在建立 VPN 隧道 (系统代理模式)...",
    "connect.status.sys_starting": "正在建立 VPN 隧道 + 系统代理 (无需管理员)...",
    "connect.status.sys_tunneling": "正在建立 VPN 隧道...",
    "connect.status.openvpn_fail": "无法启动 OpenVPN",
    "connect.status.tunnel_timeout": "隧道建立超时",
    "connect.status.local_proxy_fail": "本地代理启动失败",
    "connect.log.tunnel_timeout": "[错误] VPN 隧道未能建立 (20s 超时)，放弃系统代理模式",
    "connect.log.bind_tap": "[系统代理] 出口绑定 TAP 网卡: {ip}",
    "connect.log.no_tap": "[系统代理] ⚠️ 未检测到 TAP 网卡 IP, 代理出口走默认路由",
    "connect.log.port_busy": "[错误] 本地 HTTP 代理启动失败 (端口 18119 被占用?)",
    "connect.log.connected": "系统代理已启用 ({country})",
    "connect.log.sys_prepare": "[系统代理] 本模式将建立 VPN 隧道 (选中住宅节点 = 出口), 浏览器流量经本地代理进隧道, 无需管理员",
    "connect.log.sys_dial_relay": "[系统代理] VPN 隧道经中转节点「{name}」拨号 ({socks}) → 住宅节点 {flag} {country}",
    "connect.log.sys_dial_direct": "[系统代理] VPN 隧道本机直连拨号 → 住宅节点 {flag} {country}",
    "connect.log.sys_listen": "[系统代理] 本地代理 127.0.0.1:18119 已启动, 出站绑定 TAP 网卡进隧道",
    "connect.log.sys_no_node": "[系统代理] 未选择住宅节点: 仅做本机直连/中转转发, 不建立 VPN 隧道 (在表格中选中节点即可启用隧道出口)",
    "connect.log.sys_via_relay": "[系统代理] 无隧道出口: 浏览器流量经中转节点「{name}」直出 (未选住宅节点)",
    "connect.log.sys_direct": "[系统代理] 未选择住宅节点且未启用中转: 代理仅做本机直连转发 (无法访问被墙站点)",
    "connect.log.connected_sys": "系统代理已启用 (出口: {name})",
    "connect.log.sys_tunnel_wait": "[系统代理] 正在等待 VPN 隧道建立...",
    "connect.log.sys_tunnel_ok": "[系统代理] VPN 隧道已建立: 出口 = 住宅节点 {flag} {country} ({ip})",
    "connect.log.sys_tunnel_fail": "[错误] VPN 隧道建立失败 ({reason}), 系统代理未启用",

    "doctor.log.header": "[体检] 启动依赖检查:\n{report}",

    # ---- TUN 模块 (tun_manager.py) ----
    "tun.log.skip_nonwin": "非 Windows 环境, 跳过 TAP 检测",
    "tun.log.tap_ok": "TAP-Windows6 驱动已安装",
    "tun.log.tap_missing": "TAP-Windows6 驱动未安装",
    "tun.log.tap_check_fail": "TAP 检测失败: {err}",
    "tun.log.tap_installing": "[TUN] 正在静默安装 TAP 驱动: {driver}",
    "tun.log.tap_installed": "[TUN] TAP 驱动安装完成",
    "tun.log.tap_pnputil": "[TUN] pnputil 返回码 {code}: {output}",
    "tun.log.tap_try_install": "[TUN] {msg}, 尝试自动安装...",
    "tun.log.tap_install_fail": "[错误] TAP 驱动自动安装失败, 请手动安装 OpenVPN 客户端 (自带驱动)",
    "tun.log.already_running": "[TUN] 全局模式已在运行, 先断开当前连接...",
    "tun.log.need_admin": "[错误] TUN 全局模式需要管理员权限 (修改系统路由表)。",
    "tun.log.need_admin_hint": "[提示] 请在弹出的 UAC 窗口确认, 程序将以管理员身份自动重启。",
    "tun.status.tap_not_ready": "TAP 驱动未就绪",
    "tun.status.starting": "正在建立 TUN 全局接管...",

    # ---- 连接引擎 (core.py OpenVPN 部分) ----
    "conn.err.no_ovpn": "该节点缺少 OpenVPN 配置文件内容",
    "conn.err.no_openvpn": "v3.3 起不再需要 openvpn.exe (mihomo 内核用户态隧道); 若看到此消息请更新程序",
    "conn.status.no_openvpn": "无需 OpenVPN",
    "conn.err.relay_not_ready": "已要求经中转连接, 但中转节点尚未就绪 (请等待自动选线完成, 或关闭『启用中转』开关直连)",
    "conn.status.relay_not_ready": "中转未就绪",
    "conn.log.relay_probe": "[连接] 校验中转机场 → {target} 链路...",
    "conn.err.relay_no_exit": "[错误] 中转机场出口无法访问目标节点: {why}",
    "conn.log.relay_no_exit_hint": "[建议] 请关闭『启用中转』开关直连, 或更换中转/目标节点",
    "conn.status.relay_no_exit": "中转机场无出口",
    "conn.log.relay_probe_ok": "[连接] 链路校验通过: {why}",
    "conn.err.write_ovpn": "[错误] 写入临时配置失败: {err}",
    "conn.log.target": "[连接] 目标节点: {flag} {country} {addr}",
    "conn.log.proxy_mount": "[代理] OpenVPN 挂载上游代理: {scheme} {addr}",
    "conn.log.direct_mode": "[连接] 未启用上游代理，内核直连节点",
    "conn.log.not_admin_hint": "",
    "conn.log.starting_engine": "[连接] 正在启动 mihomo 内核隧道 (用户态 OpenVPN, 无需 openvpn.exe)",
    "conn.err.start_fail": "[错误] 启动进程失败: {err}",
    "conn.status.connecting": "正在连接 {flag} {country} {addr}...",
    "conn.log.route_fail": "",
    "sys.uac_route_adding": "",
    "sys.uac_route_ok": "",
    "sys.uac_route_denied": "",
    "conn.log.stopping": "[连接] 正在终止内核隧道...",
    "conn.log.stopped": "[连接] 内核隧道已安全停止",
    "conn.log.route_cleaned": "[网络恢复] 已清理 {n} 条残留的 VPN 劫持路由, 网络已恢复直连",
}

_lock = threading.Lock()
_overrides: Dict[str, Any] = {}
_loaded = False


def _deep_merge(base: Dict[str, Any], over: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_texts(force: bool = False) -> Dict[str, Any]:
    """加载 strings.json 用户自定义文案; 文件不存在时生成一份默认模板。"""
    global _overrides, _loaded
    with _lock:
        if _loaded and not force:
            return _overrides
        try:
            if STRINGS_FILE.exists():
                with open(STRINGS_FILE, "r", encoding="utf-8") as f:
                    user = json.load(f)
                _overrides = _deep_merge(DEFAULT_TEXTS, user if isinstance(user, dict) else {})
            else:
                _overrides = dict(DEFAULT_TEXTS)
                with open(STRINGS_FILE, "w", encoding="utf-8") as f:
                    json.dump(DEFAULT_TEXTS, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.warning("加载 strings.json 失败, 使用内置文案: %s", e)
            _overrides = dict(DEFAULT_TEXTS)
        _loaded = True
        return _overrides


def t(key: str, **kwargs: Any) -> str:
    """按 key 取文案, 支持 {name} 占位符; 缺失时返回 key 本身, 绝不抛异常。"""
    texts = load_texts()
    val = texts.get(key)
    if val is None:
        val = DEFAULT_TEXTS.get(key, key)
    if kwargs:
        try:
            return str(val).format(**kwargs)
        except Exception:
            return str(val)
    return str(val)
