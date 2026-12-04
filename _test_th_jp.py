import json
import tempfile
import subprocess
import time
import os
import sys
import urllib.request
import urllib.parse

sys.path.insert(0, r'C:\Tools2\freesub\vpngateclient')
from vpngate_client.mihomo_engine import find_mihomo_binary, build_proxy_from_ovpn, render_yaml, build_dns_config, build_relay_proxies

with open('vpngateclient/dist/AuraApp/config.json', 'r', encoding='utf-8') as f:
    cfg = json.load(f)
sub_nodes = cfg.get('subscription_nodes', [])

# Test 1: JP node 219.100.37.81:443
# Test 2: TH node 184.82.68.206:1777 (which had 91ms in v2rayN)
jp_node = next((n for n in sub_nodes if '219.100.37.81' in n['ip']), None)
th_node = next((n for n in sub_nodes if '184.82.68.206' in n['ip']), None)

with open('vpngateclient/dist/AuraApp/cache/relay_subscription.json', 'r', encoding='utf-8') as f:
    relay_data = json.load(f)
relay_proxies = build_relay_proxies(relay_data.get('nodes', []))

print("=== TESTING TH NODE FIRST ===")
key_th = f"{th_node['ip']}:{th_node['port']}"
p_th = build_proxy_from_ovpn(th_node['ovpn_config'], key_th, dialer_proxy='SUBRELAY')
p_th['server'] = th_node['ip']

print("=== TESTING JP NODE ===")
key_jp = f"{jp_node['ip']}:{jp_node['port']}"
p_jp = build_proxy_from_ovpn(jp_node['ovpn_config'], key_jp, dialer_proxy='SUBRELAY')
p_jp['server'] = jp_node['ip']

dns_cfg = build_dns_config([key_th, key_jp], relay_group='SUBRELAY')

cfg_dict = {
    'allow-lan': True,
    'bind-address': '*',
    'external-controller': '127.0.0.1:39100',
    'secret': '',
    'log-level': 'debug',
    'dns': dns_cfg,
    'proxy-groups': [{
        'name': 'SUBRELAY',
        'type': 'fallback',
        'proxies': [r['name'] for r in relay_proxies[:3]],
        'url': 'http://www.gstatic.com/generate_204',
        'interval': 60
    }],
    'proxies': list(relay_proxies[:3]) + [p_th, p_jp],
    'listeners': [
        {
            'name': 'sub-th',
            'type': 'mixed',
            'listen': '127.0.0.1',
            'port': 39006,
            'proxy': key_th
        },
        {
            'name': 'sub-jp',
            'type': 'mixed',
            'listen': '127.0.0.1',
            'port': 39007,
            'proxy': key_jp
        }
    ],
    'rules': ['MATCH,DIRECT']
}

with tempfile.NamedTemporaryFile('w', suffix='.yaml', delete=False, encoding='utf-8') as f:
    f.write(render_yaml(cfg_dict))
    cf = f.name

bin = str(find_mihomo_binary())
log_file = tempfile.NamedTemporaryFile('w+', suffix='.log', delete=False)
proc = subprocess.Popen([bin, '-f', cf], stdout=log_file, stderr=subprocess.STDOUT, text=True)

print('Waiting for engine to start...')
time.sleep(3)

# Prewarm TH node
print("Prewarming TH node via controller...")
q_th = urllib.parse.quote(key_th, safe='')
req = urllib.request.Request(f'http://127.0.0.1:39100/proxies/{q_th}/delay?timeout=15000&url=http://www.gstatic.com/generate_204')
try:
    with urllib.request.urlopen(req, timeout=18) as resp:
        print('TH Prewarm OK:', resp.read().decode())
except Exception as e:
    print('TH Prewarm Failed:', e)

# Prewarm JP node
print("Prewarming JP node via controller...")
q_jp = urllib.parse.quote(key_jp, safe='')
req = urllib.request.Request(f'http://127.0.0.1:39100/proxies/{q_jp}/delay?timeout=15000&url=http://www.gstatic.com/generate_204')
try:
    with urllib.request.urlopen(req, timeout=18) as resp:
        print('JP Prewarm OK:', resp.read().decode())
except Exception as e:
    print('JP Prewarm Failed:', e)

# Test HTTP/HTTPS through TH port 39006
print("\n--- Testing TH (39006) with real web requests ---")
handler_th = urllib.request.ProxyHandler({'http': 'http://127.0.0.1:39006', 'https': 'http://127.0.0.1:39006'})
opener_th = urllib.request.build_opener(handler_th)

try:
    t0 = time.time()
    r = opener_th.open('http://www.gstatic.com/generate_204', timeout=10)
    print(f"TH generate_204 status: {r.status} ({time.time()-t0:.2f}s)")
except Exception as e:
    print("TH generate_204 error:", e)

try:
    t0 = time.time()
    r = opener_th.open('https://www.google.com', timeout=15)
    body = r.read()
    print(f"TH Google HTTPS status: {r.status}, body length: {len(body)} ({time.time()-t0:.2f}s)")
except Exception as e:
    print("TH Google HTTPS error:", e)

# Test HTTP/HTTPS through JP port 39007
print("\n--- Testing JP (39007) with real web requests ---")
handler_jp = urllib.request.ProxyHandler({'http': 'http://127.0.0.1:39007', 'https': 'http://127.0.0.1:39007'})
opener_jp = urllib.request.build_opener(handler_jp)

try:
    t0 = time.time()
    r = opener_jp.open('http://www.gstatic.com/generate_204', timeout=10)
    print(f"JP generate_204 status: {r.status} ({time.time()-t0:.2f}s)")
except Exception as e:
    print("JP generate_204 error:", e)

try:
    t0 = time.time()
    r = opener_jp.open('https://www.google.com', timeout=15)
    body = r.read()
    print(f"JP Google HTTPS status: {r.status}, body length: {len(body)} ({time.time()-t0:.2f}s)")
except Exception as e:
    print("JP Google HTTPS error:", e)

proc.terminate()
time.sleep(1)
log_file.seek(0)
print("\n=== LOGS (last 50 lines) ===")
for l in log_file.readlines()[-50:]:
    print(l.strip())
