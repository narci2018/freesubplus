import json, time, os, subprocess, socks
from vpngate_client.mihomo_engine import build_proxy_from_ovpn, render_yaml, find_mihomo_binary

ovpn_text = open('us_node.ovpn', encoding='utf-8').read()
proxy = build_proxy_from_ovpn(ovpn_text, 'us-test', dialer_proxy='AURA-LOCAL-SOCKS')

local_relay = {
    'name': 'AURA-LOCAL-SOCKS',
    'type': 'socks5',
    'server': '127.0.0.1',
    'port': 10808,
    'udp': True
}

listeners = [{
    'name': 'test-sub-39008',
    'type': 'mixed',
    'listen': '0.0.0.0',
    'port': 39008,
    'proxy': 'us-test'
}]

cfg = {
    'allow-lan': True,
    'bind-address': '*',
    'external-controller': '127.0.0.1:39100',
    'secret': 'test',
    'log-level': 'debug',
    'ipv6': False,
    'dns': {
        'enable': True,
        'ipv6': False,
        'enhanced-mode': 'redir-host',
        'default-nameserver': ['223.5.5.5', '119.29.29.29'],
        'nameserver': ['tcp://1.1.1.1:53#us-test', 'https://1.1.1.1/dns-query#us-test']
    },
    'proxies': [local_relay, proxy],
    'listeners': listeners,
    'rules': ['MATCH,DIRECT']
}

tmp_dir = 'C:/Tools2/freesub/vpngateclient/tmp_test_us_single'
os.makedirs(tmp_dir, exist_ok=True)
cfg_path = os.path.join(tmp_dir, 'config.yaml')
with open(cfg_path, 'w', encoding='utf-8') as f:
    f.write(render_yaml(cfg))

binary = find_mihomo_binary()
log_file = open(os.path.join(tmp_dir, 'kernel.log'), 'wb')
proc = subprocess.Popen([str(binary), '-d', tmp_dir, '-f', cfg_path], stdout=log_file, stderr=subprocess.STDOUT)
time.sleep(3)

s = socks.socksocket()
s.set_proxy(socks.SOCKS5, '127.0.0.1', 39008)
s.settimeout(12.0)
t0 = time.time()
try:
    print('Testing SOCKS5 39008 (US) -> cp.cloudflare.com:80 ...')
    s.connect(('cp.cloudflare.com', 80))
    s.sendall(b'GET /generate_204 HTTP/1.1\r\nHost: cp.cloudflare.com\r\nConnection: close\r\n\r\n')
    resp = s.recv(512)
    print(f'SUCCESS in {time.time()-t0:.2f}s! Data: {resp[:100]}')
except Exception as e:
    print(f'FAILED in {time.time()-t0:.2f}s: {e}')
finally:
    s.close()
    proc.terminate()
    proc.wait()
    log_file.close()
    print('=== LOG ===')
    print(open(os.path.join(tmp_dir, 'kernel.log'), 'r', encoding='utf-8', errors='ignore').read()[-1800:])
