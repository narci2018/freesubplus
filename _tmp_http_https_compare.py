"""决定性对照: 同一个 mihomo 出站代理, 分别用 HTTP / HTTPS 的 controller delay 测.
预热用 http://www.gstatic.com/generate_204 (已证实 71ms 成功);
v2rayN 用 https://www.gstatic.com/generate_204 (全 -1).
若 HTTP 成功而 HTTPS 失败 -> 根因坐实在 HTTPS 经隧道不通 (TLS/MTU), 与 VLESS listener 无关.
"""
import base64, csv, io, os, sys, time, urllib.parse
sys.path.insert(0, r'C:\Tools2\freesub\vpngateclient')
from vpngate_client import mihomo_engine as M

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

raw = open(r'C:\Tools2\freesub\_tmp_vpngate.csv', encoding='utf-8', errors='replace').read().splitlines()
start = next(i for i, l in enumerate(raw) if l.startswith('#HostName'))
rows = list(csv.DictReader(raw[start:]))
nodes = []
for r in rows:
    try:
        cfg = base64.b64decode(r.get('OpenVPN_ConfigData_Base64', '')).decode('utf-8', 'replace')
    except Exception:
        continue
    if 'proto tcp' not in cfg.lower() or '<ca>' not in cfg:
        continue
    try:
        ping = int(float(r.get('Ping', '99999')))
    except Exception:
        ping = 99999
    if ping > 250:
        continue
    nodes.append({
        'node_id': f"{r['IP']}:443", 'ip': r['IP'], 'port': 443,
        'protocol': 'tcp', 'ping_ms': ping, 'ovpn_config': cfg,
        'country_code': r.get('CountryShort', ''),
    })
    if len(nodes) >= 8:
        break
print('NODES', [(n['ip'], n['ping_ms']) for n in nodes], flush=True)

eng = M.MihomoEngine(on_log=lambda s: print('LOG', s, flush=True))
eng._fw_open = lambda ports: None
eng._fw_clean = lambda: None
res = eng.start(nodes, relay_enabled=False, precheck=False)
print('START', {k: v for k, v in res.items() if k != 'precheck'}, flush=True)
print('ROWS', [(r.get('port'), r.get('proxy')) for r in eng.rows], flush=True)

HTTP_URL = 'http://www.gstatic.com/generate_204'
HTTPS_URL = 'https://www.gstatic.com/generate_204'
for r in eng.rows:
    name = urllib.parse.quote(str(r['proxy']), safe='')
    def delay(url, t=9):
        q = f'/proxies/{name}/delay?timeout={t * 1000}&url=' + urllib.parse.quote(url, safe='')
        try:
            return eng._controller(q, timeout=t + 4)
        except Exception as e:
            return 'EXC:' + repr(e)
    d_http = delay(HTTP_URL)
    d_https = delay(HTTPS_URL)
    print(f"COMPARE {r['proxy']:<32} HTTP={d_http!s:<28} HTTPS={d_https!s}", flush=True)

cfgpath = res.get('config')
if cfgpath and os.path.exists(cfgpath):
    klog = os.path.join(os.path.dirname(cfgpath), 'kernel.log')
    if os.path.exists(klog):
        txt = open(klog, encoding='utf-8', errors='replace').read()
        print('KLOG_TAIL', txt[-6000:], flush=True)
eng.stop_all(silent=True)
print('DONE', flush=True)
