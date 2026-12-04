import sys, base64, time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

sys.path.append('/app/scripts')
import main_v2 as mv

data = open('/app/scripts/sample_cfbox_sub.txt', 'rb').read()
decoded = base64.b64decode(data).decode('utf-8')
lines = [l.strip() for l in decoded.splitlines() if l.strip()]
total = len(lines)
print(f'Total nodes loaded: {total}')

def test_one(idx_uri):
    idx, uri = idx_uri
    p = mv.parse_node_uri(uri)
    cand = (uri, p[0], p[1], p[2], p[3])
    t0 = time.time()
    res, reason = mv.test_single_node(cand, True, True)
    dt = time.time() - t0
    return idx, p[1], p[2], res, reason, dt

results = []
reasons = Counter()

with ThreadPoolExecutor(max_workers=24) as ex:
    for item in ex.map(test_one, enumerate(lines)):
        idx, srv, port, res, reason, dt = item
        if res:
            reasons['PASS'] += 1
            stalled = res.get('is_stalled')
            if stalled:
                reasons['PASS_BUT_STALLED'] += 1
            lat = res.get('latency_ms')
            spd = res.get('speed_bps', 0) // 1024
        else:
            reasons[reason] += 1
        results.append(item)

print('\n================ DIAGNOSTIC SUMMARY ================')
for r, cnt in reasons.most_common():
    print(f'  {r}: {cnt} ({cnt*100/total:.1f}%)')
print('====================================================')
