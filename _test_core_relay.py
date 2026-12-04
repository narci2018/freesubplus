import json, sys
sys.path.insert(0, r'C:\Tools2\freesub\vpngateclient')
from vpngate_client.core import VpnGateClientCore

with open('vpngateclient/dist/AuraApp/config.json', 'r', encoding='utf-8') as f:
    cfg = json.load(f)
url = cfg.get('relay_subscription_url', '')

core = VpnGateClientCore()
print("Relay is_ready before boot:", core.relay.is_ready)
print("Relay socks before boot:", core.relay.socks())

core.boot_relay(url)
print("Relay is_ready after boot:", core.relay.is_ready)
print("Relay socks after boot:", core.relay.socks())
print("Relay active proc:", core.relay.active.proc)
print("Relay selected_node:", core.relay.selected_node().get('name') if core.relay.selected_node() else None)
core.relay.stop()
