import json, socket, time

with open('vpngateclient/dist/AuraApp/config.json', 'r', encoding='utf-8') as f:
    cfg = json.load(f)
sub_nodes = cfg.get('subscription_nodes', [])

for n in sub_nodes:
    ip, port = n['ip'], int(n['port'])
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(2.5)
    t0 = time.time()
    try:
        s.connect((ip, port))
        dt = (time.time() - t0) * 1000
        print(f"DIRECT TCP to {ip}:{port} -> SUCCESS! ({dt:.1f}ms)")
    except Exception as e:
        print(f"DIRECT TCP to {ip}:{port} -> BLOCKED/TIMEOUT: {e}")
    finally:
        s.close()
