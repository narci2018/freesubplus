import json
p = 'C:/tools/v2rayN-windows-64/binConfigs/config.json'
data = json.load(open(p, 'r', encoding='utf-8'))
print('inbounds:', [f"{i.get('protocol')} : {i.get('port')}" for i in data.get('inbounds', [])])
print('outbounds:')
for o in data.get('outbounds', []):
    print(' ', o.get('protocol'), o.get('tag'), o.get('settings'))
