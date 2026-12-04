"""终极诊断: 裸 socket 走 mihomo VLESS listener, debug 日志看完整链路.
排除 xray 变量, 回答三问: VLESS 握手? mihomo 转发? 上游出网?
"""
import base64, csv, io, os, socket, struct, sys, time, urllib.parse, uuid
sys.path.insert(0, r'C:\Tools2\freesub\vpngateclient')
from vpngate_client import mihomo_engine as M

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

# debug 日志 + 禁预热
_orig = M.build_subscription_config
def patched(*a, **kw):
    cfg = _orig(*a, **kw)
    cfg['log-level'] = 'debug'
    return cfg
M.build_subscription_config = patched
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
    nodes.append({'node_id': f"{r['IP']}:443", 'ip': r['IP'], 'port': 443,
                  'protocol': 'tcp', 'ovpn_config': cfg,
                  'country_code': r.get('CountryShort', '')})
    if len(nodes) >= 12:
        break
print('NODES', [(n['ip']) for n in nodes], flush=True)

eng = M.MihomoEngine(on_log=lambda s: print('LOG', s, flush=True))
eng._fw_open = lambda ports: None
eng._fw_clean = lambda: None
res = eng.start(nodes, relay_enabled=False, precheck=False)
cfgpath = res.get('config')
wd = os.path.dirname(cfgpath) if cfgpath else None
print('WORKDIR', wd, flush=True)

def delay(r, url=M.PROBE_URL, t=11000):
    name = urllib.parse.quote(str(r['proxy']), safe='')
    q = f"/proxies/{name}/delay?timeout={t}&url=" + urllib.parse.quote(url, safe='')
    return eng._controller(q, timeout=(t / 1000) + 5)

def vless_get(r, atype, addr, host, port=80, path='/generate_204', timeout=15):
    """标准 VLESS 握手 + HTTP GET, 返回 (响应头 hex, body repr)."""
    try:
        with socket.create_connection(('127.0.0.1', r['port']), timeout=timeout) as s:
            s.settimeout(timeout)
            hdr = (b'\x00' + uuid.UUID(r['uuid']).bytes + b'\x00' + b'\x01'
                   + struct.pack('>H', port) + bytes([atype]) + addr)
            s.sendall(hdr)
            rh = s.recv(2)
            s.sendall((f'GET {path} HTTP/1.1\r\nHost: {host}\r\n'
                       f'Connection: close\r\n\r\n').encode())
            data = b''
            try:
                while len(data) < 300:
                    c = s.recv(300 - len(data))
                    if not c:
                        break
                    data += c
            except Exception as e:
                return ('rh=' + rh.hex(), 'BODY_ERR=' + repr(e), repr(data[:200]))
            return ('rh=' + rh.hex(), repr(data[:200]))
    except Exception as e:
        return ('CONN_ERR=' + repr(e),)

# 找活节点 (controller delay 成功), 立刻裸 socket 测
found = 0
for r in eng.rows:
    if not r.get('port') or not r.get('uuid'):
        continue
    d = delay(r)
    print(f"DELAY {r['proxy']:<28} {d}", flush=True)
    if not (isinstance(d, dict) and d.get('delay')):
        continue
    print(f"  >>> ALIVE. 裸socket VLESS domain_atype2:", vless_get(r, 2, b'\x0fwww.gstatic.com', 'www.gstatic.com'), flush=True)
    print(f"  >>> ALIVE. 裸socket VLESS ip_atype1:", vless_get(r, 1, socket.inet_aton('142.250.72.196'), 'www.gstatic.com'), flush=True)
    print(f"  >>> 再 DELAY (隧道是否仍活):", delay(r), flush=True)
    found += 1
    if found >= 2:
        break

if wd:
    klog = os.path.join(wd, 'kernel.log')
    if os.path.exists(klog):
        txt = open(klog, encoding='utf-8', errors='replace').read()
        print('===== KLOG (last 12000 chars) =====', flush=True)
        print(txt[-12000:], flush=True)
        # 落盘副本, stop_all 删目录也不丢
        open(r'C:\Tools2\freesub\_tmp_ultimate_kernel.log', 'w', encoding='utf-8').write(txt)
eng.stop_all(silent=True)
print('DONE', flush=True)
