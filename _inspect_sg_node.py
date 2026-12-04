import json

with open('vpngateclient/dist/AuraApp/cache/relay_subscription.json', 'r', encoding='utf-8') as f:
    d = json.load(f)

nodes = d.get('nodes', [])
for n in nodes:
    if 'SG' in n.get('name', '') or '新加坡' in n.get('name', ''):
        print("Name:", n.get('name'))
        print("Type:", n.get('type'))
        print("Network:", n.get('net') or n.get('network'))
        print("Security:", n.get('sec') or n.get('security'))
        print("Address:", n.get('address'), n.get('port'))
        print("Path:", n.get('path') or n.get('ws_path'))
        print("Host:", n.get('host') or n.get('ws_host'))
        print("Full node:", n)
        print("-" * 50)
