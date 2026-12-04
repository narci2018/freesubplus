"""判定 controller delay 是否走 hosts 钉扎(真实验证) 还是 Go resolver(假成功).
A组: hosts www.gstatic.com -> 142.250.72.196 (正常)
B组: hosts www.gstatic.com -> 1.2.3.4       (黑洞IP, 必然不通)
若 B 组 delay 仍成功 -> delay 绕过了钉扎/探测目标不对 -> 预热是假成功, 这就是根因.
"""
import base64, csv, io, os, sys, urllib.parse
sys.path.insert(0, r'C:\Tools2\freesub\vpngateclient')
from vpngate_client import mihomo_engine as M

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
M.MihomoEngine._warm_tunnels = lambda self, rows: 0
_orig = M.build_subscription_config

def run_group(pin, tag):
    def patched(*a, **kw):
        cfg = _orig(*a, **kw)
        cfg['hosts']['www.gstatic.com'] = pin
        cfg['hosts']['connectivitycheck.gstatic.com'] = pin
        return cfg
    M.build_subscription_config = patched
    raw = open(r'C:\Tools2\freesub\_tmp_vpngate.csv', encoding='utf-8', errors='replace').read().splitlines()
    st = next(i for i, l in enumerate(raw) if l.startswith('#HostName'))
    nodes = []
    for r in csv.DictReader(raw[st:]):
        try:
            cfg = base64.b64decode(r.get('OpenVPN_ConfigData_Base64', '')).decode('utf-8', 'replace')
        except Exception:
            continue
        if 'proto tcp' not in cfg.lower() or '<ca>' not in cfg:
            continue
        nodes.append({'node_id': f"{r['IP']}:443", 'ip': r['IP'], 'port': 443,
                      'protocol': 'tcp', 'ovpn_config': cfg, 'country_code': r.get('CountryShort', '')})
        if len(nodes) >= 10:
            break
    eng = M.MihomoEngine(on_log=lambda s: None)
    eng._fw_open = lambda ports: None
    eng._fw_clean = lambda: None
    eng.start(nodes, relay_enabled=False, precheck=False)
    ok = 0
    detail = []
    for r in eng.rows:
        if not r.get('proxy'):
            continue
        name = urllib.parse.quote(str(r['proxy']), safe='')
        q = f"/proxies/{name}/delay?timeout=11000&url=" + urllib.parse.quote(M.PROBE_URL, safe='')
        d = eng._controller(q, timeout=16)
        good = isinstance(d, dict) and d.get('delay')
        ok += bool(good)
        detail.append((r['proxy'], d))
    eng.stop_all(silent=True)
    print(f"===== GROUP {tag} pin={pin} OK={ok}/{len(detail)} =====", flush=True)
    for nm, d in detail:
        print(f"  {nm:<28} {d}", flush=True)
    return ok, detail

a_ok, a = run_group('142.250.72.196', 'A_normal')
b_ok, b = run_group('1.2.3.4', 'B_blackhole')
print(f"VERDICT: A_ok={a_ok} B_ok={b_ok} -> " +
      ("DELAY 假成功(绕过钉扎), 预热不可信" if b_ok > 0 else "DELAY 走钉扎, 探测目标真实"), flush=True)
