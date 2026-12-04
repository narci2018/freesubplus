import sys, base64, time
sys.path.insert(0, '/app/scripts')
import main_v2 as mv
from concurrent.futures import ThreadPoolExecutor

data = open('/app/scripts/sample_cfbox_sub.txt', 'rb').read()
decoded = base64.b64decode(data).decode('utf-8')
lines = [l.strip() for l in decoded.splitlines() if l.strip()]

def test(idx_uri):
    idx, uri = idx_uri
    p = mv.parse_node_uri(uri)
    cand = (uri, p[0], p[1], p[2], p[3])
    res, reason = mv.test_single_node(cand, True, True)
    return idx, p[1], res, reason

with ThreadPoolExecutor(max_workers=32) as ex:
    for idx, srv, res, reason in ex.map(test, enumerate(lines[:32])):
        if res and res.get('is_stalled'):
            spd = res.get('speed_bps', 0)
            lat = res.get('latency_ms', 0)
            print(f'Node #{idx+1} {srv} is STALLED: speed={spd} lat={lat}ms')
        elif res:
            spd = res.get('speed_bps', 0) // 1024
            lat = res.get('latency_ms', 0)
            print(f'Node #{idx+1} {srv} is PASS: speed={spd}KB/s lat={lat}ms')
        else:
            print(f'Node #{idx+1} {srv} is FAIL: {reason}')
