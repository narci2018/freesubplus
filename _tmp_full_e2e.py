import base64, csv, io, json, os, socket, struct, subprocess, sys, time, uuid, urllib.parse
sys.path.insert(0, r'C:\Tools2\freesub\vpngateclient')
from vpngate_client import mihomo_engine as M

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
XRAY = r'C:\Tools2\freesub\vpngateclient\dist\AuraApp\_internal\resources\xray\xray.exe'
WORK = r'C:\Tools2\freesub\_tmp_full_e2e'
os.makedirs(WORK, exist_ok=True)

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
        ping = int(r.get('Ping', '999999').split('.')[0])
    except Exception:
        ping = 999999
    if ping > 250:
        continue
    nodes.append({
        'node_id': f"{r['IP']}:443", 'ip': r['IP'], 'port': 443,
        'country_code': r.get('CountryShort', ''), 'country_name': r.get('CountryLong', ''),
        'protocol': 'tcp', 'ping_ms': ping, 'ovpn_config': cfg,
    })
    if len(nodes) >= 4:
        break
print('NODES', [(n['ip'], n['ping_ms']) for n in nodes])

eng = M.MihomoEngine(on_log=lambda s: print('LOG', s))
eng._fw_open = lambda ports: None
eng._fw_clean = lambda: None
res = eng.start(nodes, relay_enabled=False, precheck=False)
print('START', {k: v for k, v in res.items() if k != 'precheck'})
print('ROWS', [(r.get('port'), r.get('uuid'), r.get('label')) for r in eng.rows])

ready = [r for r in eng.rows if r.get('port') and r.get('uuid')]
inb, outb, rules = [], [], []
for i, r in enumerate(ready):
    port = 10901 + i
    inb.append({'tag': f'mixed{port}', 'listen': '127.0.0.1', 'port': port,
                'protocol': 'mixed', 'settings': {'auth': 'noauth', 'udp': True}})
    outb.append({'tag': f'vless{port}', 'protocol': 'vless',
                 'settings': {'vnext': [{'address': '127.0.0.1', 'port': r['port'],
                                         'users': [{'id': r['uuid'], 'security': 'auto',
                                                    'encryption': 'none'}]}]},
                 'streamSettings': {'network': 'raw'}})
    rules.append({'type': 'field', 'inboundTag': [f'mixed{port}'], 'outboundTag': f'vless{port}'})
xcfg = {'log': {'loglevel': 'warning'}, 'inbounds': inb,
        'outbounds': outb + [{'tag': 'direct', 'protocol': 'freedom'}],
        'routing': {'domainStrategy': 'IPIfNonMatch', 'rules': rules}}
xp = os.path.join(WORK, 'xray.json')
open(xp, 'w', encoding='utf-8').write(json.dumps(xcfg, ensure_ascii=False))
xproc = subprocess.Popen([XRAY, '-c', xp], cwd=WORK, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(1.2)

for i, r in enumerate(ready):
    port = 10901 + i
    name = urllib.parse.quote(str(r['proxy']), safe='')
    delay = eng._controller(f'/proxies/{name}/delay?timeout=11000&url='
                            + urllib.parse.quote(M.PROBE_URL, safe=''), timeout=16)
    print('DELAY', r['port'], repr(delay))
    for url in ('http://www.gstatic.com/generate_204', 'https://www.gstatic.com/generate_204'):
        cp = subprocess.run(['curl.exe', '-sS', '-m', '12', '-o', 'NUL', '-w', '%{http_code}',
                             '--proxy', f'http://127.0.0.1:{port}', url],
                            capture_output=True, text=True)
        print('VLESS', r['port'], url, cp.stdout.strip(), cp.stderr.strip()[:80])

cfgpath = res.get('config')
if cfgpath and os.path.exists(cfgpath):
    klog = os.path.join(os.path.dirname(cfgpath), 'kernel.log')
    if os.path.exists(klog):
        print('KLOG', open(klog, encoding='utf-8', errors='replace').read()[-5000:])
xproc.terminate()
try:
    xproc.wait(timeout=5)
except Exception:
    xproc.kill()
eng.stop_all(silent=True)
print('DONE')
