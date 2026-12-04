from vpngate_client.core import VpnGateClientCore
from vpngate_client.mihomo_engine import build_proxy_from_ovpn

ovpn = open('us_node.ovpn', encoding='utf-8').read()
try:
    p = build_proxy_from_ovpn(ovpn, 'us-test')
    print("Proxy parse success:", p['name'], p['proto'], p['server'], p['port'], p['cipher'], p['auth'], 'user:', p.get('username'))
except Exception as e:
    print("Proxy parse error:", e)

r_direct = VpnGateClientCore.probe_node('68.224.150.59', 1578, timeout=3.0, transport='tcp')
print("Direct probe:", r_direct.ok, r_direct.reason)

r_proxy = VpnGateClientCore.probe_node('68.224.150.59', 1578, timeout=3.0, proxy='127.0.0.1:10808', transport='tcp')
print("Proxy probe:", r_proxy.ok, r_proxy.reason)
