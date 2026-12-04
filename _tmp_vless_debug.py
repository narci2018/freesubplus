import base64, csv, json, os, socket, struct, sys, time, uuid, urllib.parse
sys.path.insert(0, r'C:\Tools2\freesub\vpngateclient')
from vpngate_client import mihomo_engine as M
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace') if False else sys.stdout

orig = M.build_subscription_config
def patched(*a, **kw):
    cfg = orig(*a, **kw)
    cfg['log-level'] = 'debug'
    return cfg
M.build_subscription_config = patched

raw = open(r'C:\Tools2\freesub\_tmp_vpngate.csv', encoding='utf-8', errors='replace').read().splitlines()
start = next(i for i, l in enumerate(raw) if l.startswith('#HostName'))
rows = list(csv.DictReader(raw[start:]))
node = None
for r in rows:
    try:
        cfg = base64.b64decode(r.get('OpenVPN_ConfigData_Base64', '')).decode('utf-8', 'replace')
    except Exception:
        continue
    if 'proto tcp' in cfg.lower() and '<ca>' in cfg and r['IP'].startswith('219.100.37.'):
        node = {'ip': r['IP'], 'port': 443, 'protocol': 'tcp', 'ovpn_config': cfg,
                'node_id': f"{r['IP']}:443"}
        break
print('NODE', node['ip'])
eng = M.MihomoEngine(on_log=lambda s: print('LOG', s))
eng._fw_open = lambda ports: None
eng._fw_clean = lambda: None
res = eng.start([node], relay_enabled=False, precheck=False)
r = eng.rows[0]
print('ROW', r)
port, uid = r['port'], r['uuid']

# first warm via controller
name = urllib.parse.quote(str(r['proxy']), safe='')
print('DELAY', eng._controller(f'/proxies/{name}/delay?timeout=11000&url=' +
                               urllib.parse.quote(M.PROBE_URL, safe=''), timeout=16))

for label, host, atype, addr in (
    ('DOMAIN', 'www.gstatic.com', 2, b'\x0fwww.gstatic.com'),
    ('IP', '142.250.72.196', 1, socket.inet_aton('142.250.72.196')),
):
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=8) as s:
            s.settimeout(10)
            hdr = b'\x00' + uuid.UUID(uid).bytes + b'\x00' + b'\x01' + struct.pack('>H', 80) + bytes([atype]) + addr
            print('SEND_HDR', hdr.hex())
            s.sendall(hdr)
            try:
                rh = s.recv(4)
                print(label, 'RESP_HDR', rh.hex())
            except Exception as e:
                print(label, 'HDR_ERR', repr(e))
                continue
            s.sendall(b'GET /generate_204 HTTP/1.1\r\nHost: www.gstatic.com\r\nConnection: close\r\n\r\n')
            data = b''
            try:
                while len(data) < 300:
                    c = s.recv(300 - len(data))
                    if not c:
                        break
                    data += c
            except Exception as e:
                print(label, 'BODY_ERR', repr(e))
            print(label, 'BODY', repr(data[:200]))
    except Exception as e:
        print(label, 'CONN_ERR', repr(e))

cfgpath = res.get('config')
if cfgpath:
    klog = os.path.join(os.path.dirname(cfgpath), 'kernel.log')
    if os.path.exists(klog):
        print('KLOG', open(klog, encoding='utf-8', errors='replace').read()[-6000:])
eng.stop_all(silent=True)
