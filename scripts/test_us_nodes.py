import requests
import base64
import sys
import os

sys.path.insert(0, "/app/scripts")
import main_v2

url = "https://forfreesub.tclucky.eu.cc/sub?token=d907a9fa7367694feb151b302ef01fa4"
proxies = {"http": "socks5h://192.168.11.38:10808", "https": "socks5h://192.168.11.38:10808"}
r = requests.get(url, headers={"User-Agent": "v2rayN"}, proxies=proxies, timeout=15)
text = base64.b64decode(r.content).decode("utf-8", errors="ignore")
us_nodes = [l for l in text.splitlines() if "US" in l or "美" in l]

print(f"Total US nodes found: {len(us_nodes)}")
for node_uri in us_nodes:
    parsed = main_v2.parse_node_uri(node_uri)
    if not parsed:
        print("Failed to parse URI:", node_uri[:50])
        continue
    ob, srv, port, proto = parsed
    item = (node_uri, ob, srv, port, proto)
    tag = node_uri.split("#")[-1]
    res = main_v2.test_single_node(item, return_reason=True)
    if isinstance(res, tuple):
        if res[0]:
            d = res[0]
            print(f"[PASS] {srv}:{port} ({tag}) -> Exit IP: {d.get('exit_ip')}, Country: {d.get('exit_country_online')}, Lat: {d.get('latency_ms')}ms, Speed: {d.get('speed_bps')}bps")
        else:
            print(f"[FAIL] {srv}:{port} ({tag}) -> Reason: {res[1]}")
    else:
        print(f"[RESULT] {res}")
