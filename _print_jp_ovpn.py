import json

with open('vpngateclient/dist/AuraApp/config.json', 'r', encoding='utf-8') as f:
    cfg = json.load(f)
sub_nodes = cfg.get('subscription_nodes', [])
jp_node = next((n for n in sub_nodes if '219.100.37.81' in n['ip']), None)
print(jp_node.get('ovpn_config', ''))
