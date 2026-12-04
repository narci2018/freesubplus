import json, os, socket, struct, sys, time, uuid, urllib.parse
sys.path.insert(0, r'C:\Tools2\freesub\vpngateclient')
from vpngate_client import mihomo_engine as M

CACHE = r'C:\Tools2\freesub\vpngateclient\dist\AuraApp\cache\residential_nodes.json'
d = json.load(open(CACHE, encoding='utf-8'))
nodes = [n for n in d['data']['nodes'] if n.get('ovpn_config') and str(n.get('protocol', '')).lower() == 'tcp'][:3]
print('NODES', [(n.get('ip'), n.get('port')) for n in nodes])

logs = []
eng = M.MihomoEngine(on_log=lambda s: (print('LOG', s), logs.append(s)))
eng._fw_open = lambda ports: None
eng._fw_clean = lambda: None
res = eng.start(nodes, relay_enabled=False, precheck=False)
print('START', {k: v for k, v in res.items() if k != 'precheck'})
print('ROWS', [(r.get('port'), r.get('state'), r.get('label')) for r in eng.rows])
cfg = res.get('config')
if cfg and os.path.exists(cfg):
    wd = os.path.dirname(cfg)
    klog = os.path.join(wd, 'kernel.log')
    if os.path.exists(klog):
        print('KLOG', open(klog, encoding='utf-8', errors='replace').read()[-1500:])


def vless_get(port, uid, host, path, timeout=12):
    out = []
    with socket.create_connection(('127.0.0.1', port), timeout=timeout) as s:
        s.settimeout(timeout)
        hdr = (b'\x00' + uuid.UUID(uid).bytes + b'\x00' + b'\x01'
               + struct.pack('>H', 80) + b'\x01' + socket.inet_aton('142.250.72.196'))
        s.sendall(hdr)
        rh = s.recv(2)
        out.append('RESP_HDR ' + rh.hex())
        s.sendall((f'GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n').encode())
        data = b''
        try:
            while len(data) < 400:
                chunk = s.recv(400 - len(data))
                if not chunk:
                    break
                data += chunk
        except Exception as e:
            out.append('RECV_ERR ' + repr(e))
        out.append('BODY ' + repr(data[:250]))
    return out


for r in eng.rows:
    if not r.get('port') or not r.get('uuid'):
        continue
    name = urllib.parse.quote(str(r['proxy']), safe='')
    delay = eng._controller(f'/proxies/{name}/delay?timeout=11000&url='
                            + urllib.parse.quote(M.PROBE_URL, safe=''), timeout=16)
    print('DELAY', r['port'], repr(delay))
    try:
        print('VLESS80', r['port'], vless_get(r['port'], r['uuid'], 'www.gstatic.com', '/generate_204'))
    except Exception as e:
        print('VLESS80_ERR', r['port'], repr(e))

if cfg and os.path.exists(cfg):
    klog = os.path.join(os.path.dirname(cfg), 'kernel.log')
    if os.path.exists(klog):
        print('KLOG_FINAL', open(klog, encoding='utf-8', errors='replace').read()[-3000:])
eng.stop_all(silent=True)
print('DONE')
