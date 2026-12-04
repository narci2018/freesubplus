import json
import tempfile
import subprocess
import time
import os
import sys
import socket
import ssl

sys.path.insert(0, r'C:\Tools2\freesub\vpngateclient')
from vpngate_client.mihomo_engine import find_mihomo_binary, build_proxy_from_ovpn, render_yaml, build_dns_config

with open('vpngateclient/dist/AuraApp/config.json', 'r', encoding='utf-8') as f:
    cfg = json.load(f)

sub_nodes = cfg.get('subscription_nodes', [])
print(f"Total sub_nodes in config: {len(sub_nodes)}")
for idx, n in enumerate(sub_nodes):
    print(f"[{idx}] {n.get('country_short')} {n.get('ip')}:{n.get('port')}")

with open('vpngateclient/dist/AuraApp/cache/relay_subscription.json', 'r', encoding='utf-8') as f:
    relay_data = json.load(f)
from vpngate_client.mihomo_engine import build_relay_proxies
relay_proxies = build_relay_proxies(relay_data.get('nodes', []))
print(f"Relay proxies built: {len(relay_proxies)}")
for r in relay_proxies[:3]:
    print(f"  {r['name']}: {r.get('server')}:{r.get('port')}")
