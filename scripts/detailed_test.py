import sys, base64, time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.append('/app/scripts')
import main_v2 as mv

data = open('/app/scripts/sample_cfbox_sub.txt', 'rb').read()
decoded = base64.b64decode(data).decode('utf-8')
lines = [l.strip() for l in decoded.splitlines() if l.strip()]
total = len(lines)

def test_one(item):
    idx, uri = item
    p = mv.parse_node_uri(uri)
    cand = (uri, p[0], p[1], p[2], p[3])
    t0 = time.time()
    res, reason = mv.test_single_node(cand, True, True)
    dt = time.time() - t0
    return idx, p[1], p[2], res, reason, dt

print(f'Starting concurrent test of {total} nodes with 32 workers...')
results = []
t_start = time.time()

with ThreadPoolExecutor(max_workers=32) as ex:
    futs = [ex.submit(test_one, item) for item in enumerate(lines)]
    for f in as_completed(futs):
        results.append(f.result())

total_time = time.time() - t_start
results.sort(key=lambda x: x[0])

# Categorize
pass_good = []
pass_stalled = []
fail_nodes = []

for idx, srv, port, res, reason, dt in results:
    if res:
        if res.get('is_stalled'):
            pass_stalled.append((idx, srv, port, res.get('speed_bps', 0)//1024, res.get('latency_ms'), dt))
        else:
            pass_good.append((idx, srv, port, res.get('speed_bps', 0)//1024, res.get('latency_ms'), dt))
    else:
        fail_nodes.append((idx, srv, port, reason, dt))

print(f'\nTotal tested: {total} in {total_time:.1f}s')
print(f'1. Fully PASS (Alive + Speed OK): {len(pass_good)} nodes ({len(pass_good)*100/total:.1f}%)')
print(f'2. Stalled / Low Speed (<20KB/s): {len(pass_stalled)} nodes ({len(pass_stalled)*100/total:.1f}%)')
print(f'3. Failed (No HTTP response): {len(fail_nodes)} nodes ({len(fail_nodes)*100/total:.1f}%)')

fail_reasons = Counter([x[3] for x in fail_nodes])
print('\nFailure breakdown:')
for r, c in fail_reasons.most_common():
    print(f'  {r}: {c}')

if pass_stalled:
    print('\nSample Stalled nodes:')
    for x in pass_stalled[:10]:
        print(f'  Node #{x[0]+1} {x[1]}:{x[2]} speed={x[3]}KB/s lat={x[4]}ms dt={x[5]:.1f}s')

if fail_nodes:
    print('\nSample Failed nodes:')
    for x in fail_nodes[:10]:
        print(f'  Node #{x[0]+1} {x[1]}:{x[2]} reason={x[3]} dt={x[4]:.1f}s')
