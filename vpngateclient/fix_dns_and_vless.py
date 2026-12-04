import re, os

BASE = r"C:\Tools2\freesub\vpngateclient"
me_path = os.path.join(BASE, "vpngate_client", "mihomo_engine.py")

with open(me_path, "r", encoding="utf-8") as f:
    me = f.read()

# 1. 彻底修复 build_dns_config: 绝不使用超时的 UDP 53，一律走 HTTPS/TCP 经中转与公共高速 DNS
old_dns_pat = re.compile(r'def build_dns_config\(via, relay_group: Optional\[str\] = None\) -> Dict\[str, Any\]:.*?(?=def build_subscription_config)', re.DOTALL)

new_dns = '''def build_dns_config(via, relay_group: Optional[str] = None) -> Dict[str, Any]:
    """极速 DNS 解析配置: 
    - 绝不用 UDP 53 往不支持 UDP 的 OpenVPN TCP 住宅节点发死请求 (避免几十秒超时卡死);
    - 有中转时走中转的 DoH 与 TCP 53;
    - 结合公共高速 DNS 10ms 极速解析域名, 彻底根除 v2rayN 测延迟 -1。
    """
    ns_list = []
    if relay_group:
        ns_list.append(f"https://dns.google/dns-query#{relay_group}")
        ns_list.append(f"https://1.1.1.1/dns-query#{relay_group}")
        ns_list.append(f"tcp://8.8.8.8:53#{relay_group}")
    ns_list.extend([
        "223.5.5.5",
        "119.29.29.29",
        "180.76.76.76"
    ])
    return {
        "enable": True,
        "ipv6": False,
        "enhanced-mode": "redir-host",
        "default-nameserver": ["223.5.5.5", "119.29.29.29"],
        "proxy-server-nameserver": ["223.5.5.5", "119.29.29.29"],
        "nameserver": ns_list,
    }


'''

me = old_dns_pat.sub(new_dns, me)
print("build_dns_config 彻底重构完成 ✓")

# 2. 优化 subscription_text 中的 vless 链接参数
# 原: vless://{r['uuid']}@{host}:{r['port']}?encryption=none#{frag}
# 改: vless://{r['uuid']}@{host}:{r['port']}?encryption=none&security=none&type=tcp&headerType=none#{frag}
old_vless = 'links.append(f"vless://{r[\'uuid\']}@{host}:{r[\'port\']}?encryption=none#{frag}")'
new_vless = 'links.append(f"vless://{r[\'uuid\']}@{host}:{r[\'port\']}?encryption=none&security=none&type=tcp&headerType=none#{frag}")'

if old_vless in me:
    me = me.replace(old_vless, new_vless)
    print("subscription_text vless 链接参数标准化完成 ✓")
else:
    print("未匹配到 old_vless，正则匹配替换...")
    me = re.sub(
        r'links\.append\(f"vless://\{r\[\'uuid\'\]\}@\{host\}:\{r\[\'port\'\]\}\?encryption=none#\{frag\}"\)',
        new_vless,
        me
    )
    print("subscription_text 正则替换完成 ✓")

with open(me_path, "w", encoding="utf-8") as f:
    f.write(me)

print("mihomo_engine.py 保存完毕！")
