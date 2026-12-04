"""目标可达性矩阵: 对每节点用 controller delay 测多个目标 IP, 找出节点出口普遍可达者.
根因假设: Google IP (142.250.72.196) 从 VPN Gate 出口不可达 -> 预热+v2rayN 全超时.
"""
import base64, csv, io, os, sys, urllib.parse
sys.path.insert(0, r'C:\Tools2\freesub\vpngateclient')
from vpngate_client import mihomo_engine as M

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
M.MihomoEngine._warm_tunnels = lambda self, rows: 0

TARGETS = [
    ('google',   'http://142.250.72.196/generate_204'),
    ('cf_edge',  'http://104.16.132.229/generate_204'),
    ('cf_dns',   'http://1.1.1.1/generate_204'),
    ('baidu',    'http://www.baidu.com'),
    ('qq',       'http://www.qq.com'),
]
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

wins = {k: 0 for k, _ in TARGETS}
for r in eng.rows:
    if not r.get('proxy'):
        continue
    name = urllib.parse.quote(str(r['proxy']), safe='')
    line = []
    for tag, url in TARGETS:
        q = f"/proxies/{name}/delay?timeout=6000&url=" + urllib.parse.quote(url, safe='')
        d = eng._controller(q, timeout=9)
        good = isinstance(d, dict) and d.get('delay')
        wins[tag] += bool(good)
        line.append(f"{tag}={d.get('delay') if good else 'X'}")
    print(f"{r['proxy']:<26} " + " ".join(line), flush=True)

eng.stop_all(silent=True)
print("WINS", wins, flush=True)
