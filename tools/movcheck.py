# 자막 동영상 검사: 자막 띠 밖 화질(원본 대비 PSNR), 그림 도착 지연(ms), 프레임 수
import io, sys, os, bisect
import av, numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sfd, movsub as M

def frames(es):
    c = av.open(io.BytesIO(es), format='mpegvideo')
    for f in c.decode(video=0): yield f.to_ndarray(format='gray')
    c.close()

for n in sys.argv[1:]:
    so = M.orig_sfd(n); sn = open(os.path.join(M.MOV, 'out', n + '.SFD'), 'rb').read()
    po, pn = sfd.packets(so), sfd.packets(sn)
    eo, en = sfd.video_es(so, po), sfd.video_es(sn, pn)
    Uo, Un = M.units(eo), M.units(en)
    assert [u['type'] == 3 for u in Uo] == [u['type'] == 3 for u in Un] and [u['disp'] for u in Uo] == [u['disp'] for u in Un]
    clk = M.es_clock(so, po); st = [p for p, _ in clk]; sc = [s for _, s in clk]
    t = lambda pos: sc[bisect.bisect_right(st, pos) - 1]
    late = max((t(b['end'] - 1) - t(a['end'] - 1)) / 90 for a, b in zip(Uo, Un))
    bad = []; worst = 99
    top = M.BOTTOM - 2 * M.LINE_H - 4
    for i, (a, b) in enumerate(zip(frames(eo), frames(en))):
        d = (a[:top].astype(float) - b[:top]) ** 2
        p = 99 if d.mean() == 0 else 10 * np.log10(255 ** 2 / d.mean())
        worst = min(worst, p)
        if p < 30: bad.append((i, round(p, 1)))
    print('%s 최대 지연 %.0fms, 자막 띠 밖 최저 PSNR %.1fdB, 30dB 미만 프레임 %d개 %s' % (n, late, worst, len(bad), bad[:8]))
