import base64, sys, json, time, os
sys.path.append('/app/scripts')
import main_v2 as mv

data = open('/app/scripts/sample_cfbox_sub.txt', 'rb').read()
decoded = base64.b64decode(data).decode('utf-8')
nodes = [l.strip() for l in decoded.splitlines() if l.strip()][:15]

print(f'Testing {len(nodes)} sample nodes with detailed diagnostics...')
for i, uri in enumerate(nodes):
    p = mv.parse_node_uri(uri)
    cand_item = (uri, p[0], p[1], p[2], p[3])
    t0 = time.time()
    res, reason = mv.test_single_node(cand_item, True, True)
    dt = time.time() - t0
    srv = p[1]
    port = p[2]
    if res:
        spd_kb = res.get('speed_bps', 0) // 1024
        lat = res.get('latency_ms', 0)
        stalled = res.get('is_stalled', False)
        print(f'[{i+1}] {srv}:{port} -> PASS: lat={lat}ms, speed={spd_kb}KB/s, is_stalled={stalled} (took {dt:.1f}s)')
    else:
        print(f'[{i+1}] {srv}:{port} -> FAIL: reason={reason} (took {dt:.1f}s)')
