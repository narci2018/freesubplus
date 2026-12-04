import json
import sys
import tempfile
import subprocess
import time
import urllib.request
import urllib.parse

sys.path.insert(0, r'C:\Tools2\freesub\vpngateclient')
from vpngate_client.mihomo_engine import find_mihomo_binary, build_proxy_from_ovpn, render_yaml, build_dns_config, build_subscription_config, build_relay_proxies

with open('vpngateclient/dist/AuraApp/config.json', 'r', encoding='utf-8') as f:
    cfg = json.load(f)
sub_nodes = cfg.get('subscription_nodes', [])

with open('vpngateclient/dist/AuraApp/cache/relay_subscription.json', 'r', encoding='utf-8') as f:
    relay_data = json.load(f)
relay_proxies = build_relay_proxies(relay_data.get('nodes', []))

print("=== CHECKING ALL 8 NODES OVPN TRANSLATION ===")
for i, n in enumerate(sub_nodes):
    key = f"{n['ip']}:{n['port']}"
    try:
        p = build_proxy_from_ovpn(n['ovpn_config'], key, dialer_proxy='SUBRELAY')
        p['server'] = n['ip']
        print(f"[{i}] {key}: OK cipher={p.get('cipher')} proto={p.get('proto')}")
    except Exception as e:
        print(f"[{i}] {key}: FAILED TRANSLATION: {e}")
