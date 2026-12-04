"""
vpngate_client.cli — 全功能 CLI 模式

保留原 main.py 的所有命令行能力:
  --list / --ping-all / --best / --speed / --connect
  --proxy / --no-proxy / --url
并新增:
  --tun / --system-proxy 连接模式选择
"""

import argparse
import sys
import time

from .core import VpnGateClientCore
from .constants import DEFAULT_SUBSCRIPTION_URL
from .tun_manager import TunManager
from .win_proxy import set_system_proxy, clear_system_proxy


def _print_table(nodes, title):
    print(f"\n{title}")
    print("-" * 105)
    print(f"{'国家/地区':<12} | {'IP:端口':<21} | {'协议':<5} | {'延迟':<10} | {'官方带宽':<11} | {'会话':<6} | 运营商/说明")
    print("-" * 105)
    for n in nodes:
        c = f"{n.get('country_flag', '')} {n.get('country_name_cn', '')}"
        ip_p = f"{n.get('ip')}:{n.get('port')}"
        proto = str(n.get("protocol", "tcp")).upper()
        p_val = n.get("real_ping_ms", n.get("ping_ms", 999))
        p_str = f"{p_val} ms" if p_val < 9999 else "超时"
        spd = f"{n.get('speed_mbps', 0.0):.1f} M"
        sess = str(n.get("sessions", 0))
        op = (n.get("operator") or "-")[:35]
        print(f"{c:<12} | {ip_p:<21} | {proto:<5} | {p_str:<10} | {spd:<11} | {sess:<6} | {op}")
    print("-" * 105)


def run_cli():
    parser = argparse.ArgumentParser(
        prog="vpngate_client",
        description="VPN Gate 住宅高匿节点客户端 - 支持桌面 GUI 与命令行自动化测试",
        formatter_class=argparse.RawTextHelpFormatter,
    )
    parser.add_argument("--cli", action="store_true", help="启动命令行交互模式")
    parser.add_argument("--gui", action="store_true", help="启动图形化客户端 (默认)")
    parser.add_argument("--url", type=str, default=DEFAULT_SUBSCRIPTION_URL, help="自定义节点 JSON 订阅地址")
    parser.add_argument("--proxy", type=str, default=None, help="指定上游代理 (127.0.0.1:10808 或 http://...)")
    parser.add_argument("--no-proxy", action="store_true", help="禁用上游代理，强制直连")
    parser.add_argument("-l", "--list", action="store_true", help="打印当前订阅的所有住宅节点")
    parser.add_argument("-p", "--ping-all", action="store_true", help="高并发探测所有节点延迟并排序输出")
    parser.add_argument("-b", "--best", action="store_true", help="探测并输出延迟最低的最优节点")
    parser.add_argument("-s", "--speed", action="store_true", help="运行当前网络下载速率实测")
    parser.add_argument("-c", "--connect", type=str, metavar="NODE", help="通过 OpenVPN 连接指定节点 (索引编号或 IP:Port)")
    parser.add_argument("--tun", action="store_true", help="TUN 全局接管模式 (默认, 需管理员)")
    parser.add_argument("--system-proxy", action="store_true", help="系统代理模式 (不接管全局路由)")
    parser.add_argument("--doctor", action="store_true", help="依赖完整性体检 (OpenVPN/TAP/PySocks/数据目录/代理)")

    args = parser.parse_args()

    if args.doctor:
        from .doctor import format_report, run_full_check
        core_probe = VpnGateClientCore(default_url=args.url)
        proxy_arg = core_probe.upstream_proxy if core_probe.use_upstream_proxy else None
        results = run_full_check(include_proxy=proxy_arg)
        print("\n[+] 依赖完整性体检结果:")
        print(format_report(results))
        bad = [r for r in results if not r["ok"]]
        if bad:
            print(f"\n[-] {len(bad)} 项未通过, 详见上方 [x] 条目。")
            print("    · OpenVPN 缺失: 重新运行安装程序勾选捆绑的 OpenVPN, 或到 https://openvpn.net/community/ 下载")
            sys.exit(1)
        print("\n[+] 全部依赖就绪 ✓")
        return

    core = VpnGateClientCore(default_url=args.url)

    if args.no_proxy:
        core.use_upstream_proxy = False
        print("[*] 上游代理模式: 已关闭 (强制直连)")
    elif args.proxy:
        core.upstream_proxy = args.proxy.strip()
        core.use_upstream_proxy = True
        print(f"[*] 上游代理模式: 已指定上游代理 {core.upstream_proxy}")
    else:
        desc = f"{core.upstream_proxy} (默认已启用)" if core.use_upstream_proxy else "未启用 (直连)"
        print(f"[*] 上游代理模式: {desc}")

    print(f"[*] 正在从订阅源拉取住宅节点列表: {args.url} ...")
    try:
        core.fetch_nodes()
        print(f"[+] 成功获取 {len(core.nodes)} 个活跃节点，涵盖 {len(core.countries)} 个国家/地区")
    except Exception as e:
        print(f"[-] 获取节点失败: {e}")
        sys.exit(1)

    if args.ping_all:
        _cli_ping_all(core)
    elif args.best:
        _cli_best(core)
    elif args.speed:
        _cli_speed(core)
    elif args.connect:
        _cli_connect(core, args.connect, tun=args.tun or not args.system_proxy)
    else:
        _print_table(core.nodes[:25], f"[+] 当前已载入 {len(core.nodes)} 个活跃住宅节点 (显示前 25 个):")


def _cli_ping_all(core):
    print(f"\n[+] 正在高并发探测 {len(core.nodes)} 个节点的真实 TCP 握手延迟...")

    def _prog(done, total, node):
        if done % 5 == 0 or done == total:
            print(f"\r[探活进度] [{done}/{total}] ({int(done / total * 100)}%) ...", end="", flush=True)

    start = time.time()
    core.batch_ping(progress_callback=_prog)
    print(f"\n[+] 探活完毕！总耗时: {time.time() - start:.2f} 秒")

    ranked = sorted(core.nodes, key=lambda x: x.get("real_ping_ms", 9999))
    _print_table(ranked[:25], "[+] 探测结果排名 (按实测 TCP 延迟由低到高):")


def _cli_best(core):
    print("\n[+] 正在寻找最低延迟节点...")
    core.batch_ping(max_workers=20)
    alive = [n for n in core.nodes if n.get("real_ping_ms", 9999) < 9999]
    if not alive:
        print("[-] 未能找到可用节点")
        return
    alive.sort(key=lambda x: x["real_ping_ms"])
    best = alive[0]
    print(f"\n[★] 最佳节点推荐: {best['country_flag']} {best['country_name_cn']} ({best['country_code']})")
    print(f"    - 地址: {best['ip']}:{best['port']} ({str(best.get('protocol', 'tcp')).upper()})")
    print(f"    - 实测延迟: {best['real_ping_ms']} ms")
    print(f"    - 官方带宽: {best.get('speed_mbps', 0)} Mbps")
    print(f"    - 运营商: {best.get('operator', '-')}")


def _cli_speed(core):
    print("\n[+] 正在测试当前网络下行速率 (采样 5 秒)...")

    def _prog(mbps, el):
        print(f"\r[测速进行中] 实时速率: {mbps:.2f} Mbps (已耗时: {el:.1f}s)", end="", flush=True)

    node = core.nodes[0] if core.nodes else {}
    speed = core.test_node_speed(node, duration_secs=5, progress_callback=_prog)
    print(f"\n[+] 测速完成！平均下行带宽: {speed:.2f} Mbps")
    if speed < 0.01:
        print("[-] 所有测速源均未返回有效数据。若已启用上游代理, 多为其出口不通或被限速, 可尝试 --no-proxy")


def _cli_connect(core, target, tun=True):
    matched = None
    if target.isdigit():
        idx = int(target)
        if 0 <= idx < len(core.nodes):
            matched = core.nodes[idx]
    else:
        for n in core.nodes:
            if target.lower() in str(n.get("node_id", "")).lower() or target in str(n.get("ip", "")):
                matched = n
                break

    if not matched:
        print(f"[-] 未找到匹配的节点: {target}")
        return

    tun_mgr = TunManager(core)
    mode_str = "TUN 全局接管" if tun else "系统代理"
    print(f"\n[+] 目标节点: {matched['country_flag']} {matched['country_name_cn']} ({matched['ip']}:{matched['port']}) [{mode_str}]")

    def _log(line):
        print(line)

    def _status(status, msg):
        print(f"[*] 状态变更: [{status.upper()}] {msg}")

    if tun:
        success = tun_mgr.start_global(matched, log_callback=_log, status_callback=_status)
    else:
        # 系统代理模式 (零权限): 浏览器 → 本地 HTTP 代理 → SOCKS5h 中转 → 机场出口。
        # 纯用户态转发, 不启动 OpenVPN/TAP, 不需要管理员; 住宅节点仅 TUN 模式使用。
        from .local_proxy import LocalHTTPProxy
        from .constants import DEFAULT_UPSTREAM_SUB_URL

        upstream = None
        if not args.no_proxy:
            if args.proxy:
                from .core import parse_proxy
                pp = parse_proxy(core.upstream_proxy)
                if pp and pp["scheme"].startswith("socks"):
                    upstream = (pp["host"], pp["port"])
                    print(f"[*] 系统代理上游: {pp['scheme']} {pp['host']}:{pp['port']}")
            else:
                print("[*] 系统代理模式无需管理员, 正在引导内置中转节点...")
                if core.relay.ensure_boot(DEFAULT_UPSTREAM_SUB_URL):
                    core.relay.pause_sweep()
                    sa = core.relay.socks()
                    h, p = sa.split(":")
                    upstream = (h, int(p))
                    sel = core.relay.selected_node() or {}
                    print(f"[+] 中转就绪: {sel.get('name', '')} ({sa})")
                else:
                    print("[!] 中转引导失败, 改为直连转发 (无法访问被墙站点)")
        else:
            print("[*] --no-proxy: 系统代理仅做本机直连转发")

        proxy = LocalHTTPProxy(listen_port=18119, upstream_socks=upstream)
        if not proxy.start():
            print("[-] 本地代理启动失败 (端口 18119 被占用?)")
            return
        ok, msg = set_system_proxy("127.0.0.1", 18119)
        print(f"[*] {msg}")
        success = True

    if not success:
        return

    print("\n[!] 按 Ctrl+C 可随时安全断开连接并退出...")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[*] 正在断开连接...")
        if tun:
            tun_mgr.stop_global(log_callback=_log)
        else:
            clear_system_proxy()
            try:
                proxy.stop()
            except Exception:
                pass
            try:
                core.relay.resume_sweep()
            except Exception:
                pass
        try:
            core.shutdown_upstream()
        except Exception:
            pass
        print("[+] 已成功断开，退出程序。")


if __name__ == "__main__":
    run_cli()
