import json, os, socket, struct, subprocess, sys, threading, time, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

UUID = '8da92a18-595f-4d3e-9331-d5f5a720b876'
XRAY = r'C:\Tools2\freesub\vpngateclient\dist\AuraApp\_internal\resources\xray\xray.exe'
WORK = r'C:\Tools2\freesub\_tmp_xray_addr_probe'
os.makedirs(WORK, exist_ok=True)

seen = []


def server():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(('127.0.0.1', 33333))
    s.listen(5)
    s.settimeout(20)
    while True:
        try:
            c, _ = s.accept()
        except socket.timeout:
            break
        try:
            c.settimeout(3)
            h = c.recv(64)
            atype = h[21] if len(h) > 21 else -1
            if atype == 1:
                addr = socket.inet_ntoa(h[22:26])
            elif atype == 2:
                ln = h[22]
                addr = h[23:23 + ln].decode('ascii', 'replace')
            elif atype == 3:
                addr = ':'.join('%02x' % b for b in h[22:38])
            else:
                addr = '?'
            port = struct.unpack('>H', h[19:21])[0]
            seen.append((atype, addr, port, h.hex()[:80]))
        except Exception as e:
            seen.append(('ERR', repr(e)))
        finally:
            c.close()


t = threading.Thread(target=server, daemon=True)
t.start()

cfg = {
    'log': {'loglevel': 'warning'},
    'inbounds': [{'tag': 'mixed', 'listen': '127.0.0.1', 'port': 10998,
                  'protocol': 'mixed', 'settings': {'auth': 'noauth', 'udp': True}}],
    'outbounds': [{'tag': 'vless-out', 'protocol': 'vless',
                   'settings': {'vnext': [{'address': '127.0.0.1', 'port': 33333,
                                           'users': [{'id': UUID, 'encryption': 'none'}]}]},
                   'streamSettings': {'network': 'raw'}},
                  {'tag': 'direct', 'protocol': 'freedom'}],
    'routing': {'domainStrategy': 'IPIfNonMatch',
                'rules': [{'type': 'field', 'inboundTag': ['mixed'], 'outboundTag': 'vless-out'}]},
}
p = os.path.join(WORK, 'config.json')
open(p, 'w', encoding='utf-8').write(json.dumps(cfg, ensure_ascii=False))
proc = subprocess.Popen([XRAY, '-c', p], cwd=WORK, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL)
time.sleep(1.5)
for url in ('http://www.gstatic.com/generate_204', 'https://www.gstatic.com/generate_204'):
    r = subprocess.run(['curl.exe', '-sS', '-m', '6', '-o', 'NUL', '-w', '%{http_code}',
                        '--proxy', 'http://127.0.0.1:10998', url],
                       capture_output=True, text=True)
    print('CURL', url, r.stdout.strip(), r.stderr.strip()[:100])
time.sleep(1)
print('SEEN', seen)
proc.terminate()
try:
    proc.wait(timeout=5)
except Exception:
    proc.kill()
