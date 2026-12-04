import sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
p = sys.argv[1]
n = int(sys.argv[2]) if len(sys.argv) > 2 else 250
kw = sys.argv[3:] or []
lines = open(p, encoding='utf-8', errors='replace').read().splitlines()
print(f'TOTAL={len(lines)}')
if kw:
    hits = [(i + 1, ln) for i, ln in enumerate(lines) if any(k in ln for k in kw)]
    print(f'HITS={len(hits)}')
    for i, ln in hits[-n:]:
        print(f'{i:05d}: {ln}')
else:
    for i, ln in list(enumerate(lines, 1))[-n:]:
        print(f'{i:05d}: {ln}')
