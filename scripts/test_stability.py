import sys
import time
sys.path.insert(0, "/app/scripts")
import main_v2

uri = "vless://08ea5abf-fbe9-4c40-983d-099076942b93@188.164.248.253:443?security=tls&type=ws&host=forfreesub.tclucky.eu.cc&sni=forfreesub.tclucky.eu.cc#test"
ob, srv, port, proto = main_v2.parse_node_uri(uri)
item = (uri, ob, srv, port, proto)

for i in range(5):
    res = main_v2.test_single_node(item, return_reason=True)
    if res[0]:
        print(f"Attempt {i+1}: PASS lat={res[0]['latency_ms']:.1f}ms spd={res[0]['speed_bps']}bps exit_country={res[0]['exit_country_online']}")
    else:
        print(f"Attempt {i+1}: FAIL -> {res[1]}")
    time.sleep(1)
