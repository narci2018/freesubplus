"""干净对照: 禁用后台预热线程, 找当场活着节点, 用 v2rayN 同款 xray 通路测 HTTP vs HTTPS.
- monkeypatch _warm_tunnels 为 no-op, 排除预热线程争抢节点
- 先 controller delay 探活 (找到当场能出网的节点)
- 对该节点: xray mixed->vless + curl HTTP / HTTPS 各测一次 (完全模拟 v2rayN)
"""
import base64, csv, io, json, os, subprocess, sys, time, urllib.parse
sys.path.insert(0, r'C:\Tools2\freesub\vpngateclient')
from vpngate_client import mihomo_engine as M

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
XRAY = r'C:\Tools2\freesub\vpngateclient\dist\AuraApp\_internal\resources\xray\xray.exe'
WORK = r'C:\Tools2\freesub\_tmp_clean_compare'
os.makedirs(WORK, exist_ok=True)

# 禁用后台预热, 纯手动控制
M.MihomoEngine._warm_tunnels = lambda self, rows: 0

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
    if ping > 120:
        continue
    nodes.append({
        'node_id': f"{r['IP']}:443", 'ip': r['IP'], 'port': 443,
        'protocol': 'tcp', 'ping_ms': ping, 'ovpn_config': cfg,
        'country_code': r.get('CountryShort', ''),
    })
    if len(nodes) >= 12:
        break
print('NODES', [(n['ip'], n['ping_ms']) for n in nodes], flush=True)

eng = M.MihomoEngine(on_log=lambda s: print('LOG', s, flush=True))
eng._fw_open = lambda ports: None
eng._fw_clean = lambda: None
res = eng.start(nodes, relay_enabled=False, precheck=False)
print('START', {k: v for k, v in res.items() if k != 'precheck'}, flush=True)

HTTP_URL = 'http://www.gstatic.com/generate_204'
HTTPS_URL = 'https://www.gstatic.com/generate_204'

# 找第一个当场 delay HTTP 成功的节点
alive = []
for r in eng.rows:
    name = urllib.parse.quote(str(r['proxy']), safe='')
    q = f"/proxies/{name}/delay?timeout=11000&url=" + urllib.parse.quote(M.PROBE_URL, safe='')
    d = eng._controller(q, timeout=16)
    print(f"PROBE {r['proxy']:<28} {d}", flush=True)
    if isinstance(d, dict) and d.get('delay'):
        alive.append(r)
        if len(alive) >= 2:
            break
print('ALIVE', [(r['proxy'], r['uuid']) for r in alive], flush=True)

if not alive:
    print('NO_ALIVE_NODE - 全部节点当场不通, 本次对照无样本', flush=True)
else:
    # 给活节点搭 xray mixed->vless (v2rayN 同款), 每个节点一个 mixed 入站
    inb, outb, rules = [], [], []
    for i, r in enumerate(alive):
        p = 10901 + i
        inb.append({'tag': f'm{p}', 'listen': '127.0.0.1', 'port': p,
                    'protocol': 'mixed', 'settings': {'auth': 'noauth', 'udp': True}})
        outb.append({'tag': f'v{p}', 'protocol': 'vless',
                     'settings': {'vnext': [{'address': '127.0.0.1', 'port': r['port'],
                                             'users': [{'id': r['uuid'], 'security': 'auto',
                                                        'encryption': 'none'}]}]},
                     'streamSettings': {'network': 'raw'}})
        rules.append({'type': 'field', 'inboundTag': [f'm{p}'], 'outboundTag': f'v{p}'})
    xcfg = {'log': {'loglevel': 'warning'}, 'inbounds': inb,
            'outbounds': outb + [{'tag': 'direct', 'protocol': 'freedom'}],
            'routing': {'domainStrategy': 'IPIfNonMatch', 'rules': rules}}
    xp = os.path.join(WORK, 'xray.json')
    open(xp, 'w', encoding='utf-8').write(json.dumps(xcfg, ensure_ascii=False))
    xp_proc = subprocess.Popen([XRAY, '-c', xp], cwd=WORK,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.2)
    for i, r in enumerate(alive):
        p = 10901 + i
        for url in (HTTP_URL, HTTPS_URL):
            cp = subprocess.run(['curl.exe', '-sS', '-m', '15', '-o', 'NUL', '-w', '%{http_code}',
                                 '--proxy', f'http://127.0.0.1:{p}', url],
                                capture_output=True, text=True)
            print(f"VLESS_CURL {r['proxy']:<28} {url[:5]:<5} code={cp.stdout.strip()!s:<6} err={cp.stderr.strip()[:70]}", flush=True)
    xp_proc.terminate()
    try:
        xp_proc.wait(timeout=5)
    except Exception:
        xp_proc.kill()

cfgpath = res.get('config')
if cfgpath and os.path.exists(cfgpath):
    klog = os.path.join(os.path.dirname(cfgpath), 'kernel.log')
    if os.path.exists(klog):
        print('KLOG_TAIL', open(klog, encoding='utf-8', errors='replace').read()[-5000:], flush=True)
eng.stop_all(silent=True)
print('DONE', flush=True)
