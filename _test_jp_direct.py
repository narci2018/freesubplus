import json
import tempfile
import subprocess
import time
import os
import sys
import urllib.request
import urllib.parse

sys.path.insert(0, r'C:\Tools2\freesub\vpngateclient')
from vpngate_client.mihomo_engine import find_mihomo_binary, build_proxy_from_ovpn, render_yaml, build_dns_config

with open('vpngateclient/dist/AuraApp/config.json', 'r', encoding='utf-8') as f:
    cfg = json.load(f)
sub_nodes = cfg.get('subscription_nodes', [])

jp_node = next((n for n in sub_nodes if '219.100.37.81' in n['ip']), None)
key_jp = f"{jp_node['ip']}:{jp_node['port']}"

print("=== TESTING JP NODE DIRECT (NO RELAY) ===")
# NO dialer_proxy! Direct OpenVPN to 219.100.37.81:443!
p_jp = build_proxy_from_ovpn(jp_node['ovpn_config'], key_jp, dialer_proxy=None)
p_jp['server'] = jp_node['ip']

dns_cfg = build_dns_config([key_jp], relay_group=None)

cfg_dict = {
    'allow-lan': True,
    'bind-address': '*',
    'external-controller': '127.0.0.1:39100',
    'secret': '',
    'log-level': 'debug',
    'dns': dns_cfg,
    'proxies': [p_jp],
    'listeners': [
        {
            'name': 'sub-jp-direct',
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

print('Waiting 3s for engine...')
time.sleep(3)

print("Prewarming JP direct via controller...")
q_jp = urllib.parse.quote(key_jp, safe='')
req = urllib.request.Request(f'http://127.0.0.1:39100/proxies/{q_jp}/delay?timeout=10000&url=http://www.gstatic.com/generate_204')
try:
    with urllib.request.urlopen(req, timeout=12) as resp:
        print('JP Direct Prewarm OK:', resp.read().decode())
except Exception as e:
    print('JP Direct Prewarm Failed:', e)

handler_jp = urllib.request.ProxyHandler({'http': 'http://127.0.0.1:39007', 'https': 'http://127.0.0.1:39007'})
opener_jp = urllib.request.build_opener(handler_jp)

try:
    t0 = time.time()
    r = opener_jp.open('http://www.gstatic.com/generate_204', timeout=8)
    print(f"JP Direct generate_204 status: {r.status} ({time.time()-t0:.2f}s)")
except Exception as e:
    print("JP Direct generate_204 error:", e)

try:
    t0 = time.time()
    r = opener_jp.open('https://www.google.com', timeout=10)
    body = r.read()
    print(f"JP Direct Google HTTPS status: {r.status}, body length: {len(body)} ({time.time()-t0:.2f}s)")
except Exception as e:
    print("JP Direct Google HTTPS error:", e)

proc.terminate()
time.sleep(1)
log_file.seek(0)
print("\n=== LOGS ===")
for l in log_file.readlines()[-30:]:
    print(l.strip())
