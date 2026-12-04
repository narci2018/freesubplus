import json, time

with open('vpngateclient/dist/AuraApp/config.json', 'r', encoding='utf-8') as f:
    cfg = json.load(f)

# Let's check all nodes in config.json or cache
nodes = cfg.get('subscription_nodes', [])
for n in nodes:
    print(f"Node: {n.get('country_short')} {n.get('ip')}:{n.get('port')} proto={n.get('proto')}")
