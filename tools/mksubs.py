# work/movie/subs/src.txt -> work/movie/subs/<NAME>.tsv (표시 시각 보정: 시작 -0.1s, 끝 +0.4s, 최소 1.2s, 다음 자막과 겹치지 않게)
import os
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
D = os.path.join(ROOT, 'work', 'movie', 'subs')
cur = None; data = {}
for ln in open(os.path.join(D, 'src.txt'), encoding='utf-8'):
    ln = ln.rstrip('\n')
    if not ln or ln.startswith('#'): continue
    if ln.startswith('['): cur = ln[1:-1]; data[cur] = []; continue
    t, ja, ko = ln.split('\t'); s, e = map(float, t.split())
    data[cur].append([s, e, ja, ko])
for n, rows in data.items():
    out = []
    for i, (s, e, ja, ko) in enumerate(rows):
        s = max(0, s - 0.1); e = max(e + 0.4, s + 1.2)
        if i + 1 < len(rows): e = min(e, rows[i + 1][0] - 0.1 - 0.05)
        out.append('%.2f\t%.2f\t%s\t%s' % (s, e, ja, ko))
    open(os.path.join(D, n + '.tsv'), 'w', encoding='utf-8').write('\n'.join(out) + '\n')
    print(n, len(out))
