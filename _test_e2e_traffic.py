import json, tempfile, subprocess, time, os, urllib.request, urllib.parse, sys
sys.path.insert(0, r'C:\Tools2\freesub\vpngateclient')
from vpngate_client.mihomo_engine import find_mihomo_binary, build_proxy_from_ovpn, render_yaml, build_dns_config

with open('vpngateclient/dist/AuraApp/config.json', 'r', encoding='utf-8') as f:
    cfg = json.load(f)
sub_nodes = cfg.get('subscription_nodes', [])
node = next((n for n in sub_nodes if '113.23.97.200' in n['ip']), sub_nodes[0])
key = f"{node['ip']}:{node['port']}"

with open('vpngateclient/dist/AuraApp/cache/relay_subscription.json', 'r', encoding='utf-8') as f:
    relay_data = json.load(f)
from vpngate_client.mihomo_engine import build_relay_proxies
relay_proxies = build_relay_proxies(relay_data.get('nodes', []))

p = build_proxy_from_ovpn(node['ovpn_config'], key, dialer_proxy='SUBRELAY')
p['server'] = node['ip']

dns_cfg = build_dns_config([key], relay_group='SUBRELAY')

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
    'proxies': list(relay_proxies[:3]) + [p],
    'listeners': [{
        'name': 'test-sub',
        'type': 'mixed',
        'listen': '127.0.0.1',
        'port': 39002,
        'proxy': key
    }],
    'rules': ['MATCH,DIRECT']
}

with tempfile.NamedTemporaryFile('w', suffix='.yaml', delete=False, encoding='utf-8') as f:
    f.write(render_yaml(cfg_dict))
    cf = f.name

bin = str(find_mihomo_binary())
log_file = tempfile.NamedTemporaryFile('w+', suffix='.log', delete=False)
proc = subprocess.Popen([bin, '-f', cf], stdout=log_file, stderr=subprocess.STDOUT, text=True)

print('Waiting for engine...')
time.sleep(3)

proxy_handler = urllib.request.ProxyHandler({
    'http': 'http://127.0.0.1:39002',
    'https': 'http://127.0.0.1:39002'
})
opener = urllib.request.build_opener(proxy_handler)

print('1. Testing generate_204 through 39002...')
t0 = time.time()
try:
    resp = opener.open('http://www.gstatic.com/generate_204', timeout=15)
    print(f'generate_204: status {resp.status}, took {time.time()-t0:.2f}s')
except Exception as e:
    print('generate_204 Failed:', e)

print('2. Testing https://www.google.com through 39002...')
t0 = time.time()
try:
    resp = opener.open('https://www.google.com', timeout=15)
    print(f'HTTPS Google: status {resp.status}, took {time.time()-t0:.2f}s')
except Exception as e:
    print('HTTPS Google Failed:', e)

proc.terminate()
time.sleep(0.5)
log_file.seek(0)
print('=== LOG ===')
lines = log_file.readlines()
for l in lines[-35:]:
    print(l.strip())
