# -*- coding: utf-8 -*-
"""SFD 동영상에 한국어 자막을 굽는다.

python tools/movsub.py NAME [NAME ...]   (all = work/movie/subs/*.tsv 전부)
입력 원본 디스크의 NAME.SFD, work/movie/subs/NAME.tsv (시작초 <TAB> 끝초 <TAB> 일본어 <TAB> 한국어, 한국어의 '/' = 줄바꿈)
출력 work/movie/out/NAME.SFD (원본과 같은 크기)

- 자막이 걸친 GOP 구간만 다시 인코딩한다. 나머지 그림은 원본 바이트 그대로.
- 다시 만든 그림은 원본 그림과 같은 바이트 위치에 넣고 남는 곳은 0으로 채운다 (MPEG 시작코드 앞 0 채우기).
  → 패킷 틀·PTS·음성(ADX) 바이트·파일 크기가 원본과 같다.
- 그림 종류 순서(I/P/B)와 열린 GOP 구조를 원본과 똑같이 맞춰 인코딩하고, 원본 양자화 행렬을 쓴다.
"""
import io, os, subprocess, sys
import av, numpy as np
from PIL import Image, ImageDraw, ImageFont
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sfd

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
MOV = os.path.join(ROOT, 'work', 'movie')
FONT = os.path.join(ROOT, 'work', 'fonts', 'Galmuri11.ttf')
FSIZE = 12
W, H = 320, 240
LINE_H = 14
BOTTOM = 237            # 마지막 줄 글자 바닥
QS = (2, 3, 4, 5, 6, 7, 8, 10, 12, 15, 19, 24, 31)
FPS = 30
import imageio_ffmpeg
FF = imageio_ffmpeg.get_ffmpeg_exe()

ZIGZAG = [0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5, 12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13, 6, 7, 14, 21, 28,
          35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51, 58, 59, 52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63]
DEF_INTRA = [8, 16, 19, 22, 26, 27, 29, 34, 16, 16, 22, 24, 27, 29, 34, 37, 19, 22, 26, 27, 29, 34, 34, 38, 22, 22, 26, 27, 29, 34, 37, 40,
             22, 26, 27, 29, 32, 35, 40, 48, 26, 27, 29, 32, 35, 40, 48, 58, 26, 27, 29, 34, 38, 46, 56, 69, 27, 29, 35, 38, 46, 56, 69, 83]


class Bits:
    def __init__(self, b, pos=0): self.b = b; self.p = pos * 8
    def get(self, n):
        v = 0
        for _ in range(n):
            v = (v << 1) | ((self.b[self.p >> 3] >> (7 - (self.p & 7))) & 1); self.p += 1
        return v


def matrices(es):
    i = es.find(b'\0\0\1\xb3'); r = Bits(es, i + 4)
    r.get(12); r.get(12); r.get(4); r.get(4); r.get(18); r.get(1); r.get(10); r.get(1)
    intra = DEF_INTRA[:]; inter = [16] * 64
    if r.get(1):
        z = [r.get(8) for _ in range(64)]; intra = [0] * 64
        for k in range(64): intra[ZIGZAG[k]] = z[k]
    if r.get(1):
        z = [r.get(8) for _ in range(64)]; inter = [0] * 64
        for k in range(64): inter[ZIGZAG[k]] = z[k]
    return intra, inter


def units(es):
    """그림 단위: [{start, pic, end, type, tr, gop}] (start = 앞 헤더 포함 시작, pic = 그림 시작코드 위치)"""
    marks = []; i = es.find(b'\0\0\1')
    while i >= 0:
        c = es[i + 3]
        if c in (0x00, 0xB3, 0xB8, 0xB7): marks.append((i, c))
        i = es.find(b'\0\0\1', i + 3)
    out = []; hdr = None; gop = -1
    for k, (i, c) in enumerate(marks):
        if c in (0xB3, 0xB8):
            if hdr is None: hdr = i
            if c == 0xB8: gop += 1
        elif c == 0x00:
            out.append({'start': hdr if hdr is not None else i, 'pic': i, 'type': (es[i + 5] >> 3) & 7,
                        'tr': (es[i + 4] << 2) | (es[i + 5] >> 6), 'gop': gop})
            hdr = None
    for k, u in enumerate(out):
        u['end'] = out[k + 1]['start'] if k + 1 < len(out) else len(es)
    # 표시 순서 번호
    base = 0; cnt = {}
    for u in out: cnt[u['gop']] = cnt.get(u['gop'], 0) + 1
    gb = {}
    for g in sorted(cnt): gb[g] = base; base += cnt[g]
    for u in out: u['disp'] = gb[u['gop']] + u['tr']
    return out


def pic_spans(es):
    """새 ES 의 그림 데이터: [(pic_off, end)] end = 다음 그림/GOP/시퀀스/끝 시작코드"""
    marks = []; i = es.find(b'\0\0\1')
    while i >= 0:
        if es[i + 3] in (0x00, 0xB3, 0xB8, 0xB7): marks.append(i)
        i = es.find(b'\0\0\1', i + 3)
    marks.append(len(es))
    return [(m, marks[k + 1]) for k, m in enumerate(marks[:-1]) if es[m + 3] == 0x00]


# ---------- 자막 그리기 ----------
_font = None
def font():
    global _font
    if _font is None: _font = ImageFont.truetype(FONT, FSIZE)
    return _font


def render(text):
    """-> (alpha_fill, alpha_outline) float 배열 HxW (화면 전체)"""
    lines = text.split('/')
    fill = Image.new('L', (W, H), 0); dr = ImageDraw.Draw(fill)
    f = font()
    for k, ln in enumerate(lines):
        w = dr.textlength(ln, font=f)
        if w > W - 12: raise ValueError('자막 폭 초과 %dpx: %s' % (w, ln))
        y = BOTTOM - (len(lines) - k) * LINE_H
        dr.text((round((W - w) / 2), y), ln, font=f, fill=255)
    a = (np.array(fill) >= 128).astype(np.float32)
    o = np.zeros_like(a)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            o = np.maximum(o, np.roll(np.roll(a, dy, 0), dx, 1))
    return a, o


def composite(yuv, a, o):
    y = yuv[:H * W].reshape(H, W).astype(np.float32)
    u = yuv[H * W:H * W * 5 // 4].reshape(H // 2, W // 2).astype(np.float32)
    v = yuv[H * W * 5 // 4:].reshape(H // 2, W // 2).astype(np.float32)
    y = y * (1 - o) + 16 * (o - a) + 235 * a
    oc = o.reshape(H // 2, 2, W // 2, 2).mean((1, 3))
    u = u * (1 - oc) + 128 * oc; v = v * (1 - oc) + 128 * oc
    return np.concatenate([y.ravel(), u.ravel(), v.ravel()]).round().clip(0, 255).astype(np.uint8)


def ts_bytes(prefix, t):
    return bytes([(prefix << 4) | (((t >> 30) & 7) << 1) | 1, (t >> 22) & 0xFF, (((t >> 15) & 0x7F) << 1) | 1,
                  (t >> 7) & 0xFF, ((t & 0x7F) << 1) | 1])


def ts_base(src, pk, es, U):
    """원본에서 PTS = pb + 3000*disp, DTS = db + 3000*decode 의 pb, db"""
    import bisect
    starts = [u['pic'] for u in U]; pos = 0; pb = db = None
    for off, sid, tot, po, pl, pts in pk:
        if sid != 0xE0: continue
        k = bisect.bisect_left(starts, pos)
        if k < len(starts) and starts[k] < pos + pl and pts is not None:
            q = off + 6
            while src[q] == 0xFF: q += 1
            if src[q] & 0xC0 == 0x40: q += 2
            if src[q] >> 4 == 3:
                pb = pts - 3000 * U[k]['disp']; db = sfd._ts(src, q + 5) - 3000 * k
                return pb, db
        pos += pl
    raise RuntimeError('타임스탬프 기준 없음')


def rewrite_headers(out, pk, es, U, pb, db, lo, hi):
    """ES 위치 [lo,hi) 에 걸친 영상 패킷의 머리(채움·STD·타임스탬프)를 새 그림 위치에 맞게 다시 쓴다(길이 그대로)."""
    import bisect
    starts = [u['pic'] for u in U]; pos = 0
    for off, sid, tot, po, pl, pts in pk:
        if sid != 0xE0: continue
        if pos + pl > lo and pos < hi:
            q = off + 6
            while out[q] == 0xFF: q += 1
            std = bytes(out[q:q + 2]) if out[q] & 0xC0 == 0x40 else b''
            k = bisect.bisect_left(starts, pos)
            if k < len(starts) and starts[k] < pos + pl:
                u = U[k]
                if u['type'] == 3: f = ts_bytes(2, pb + 3000 * u['disp'])
                else: f = ts_bytes(3, pb + 3000 * u['disp']) + ts_bytes(1, db + 3000 * k)
            else:
                f = b'\x0f'
            L = po - (off + 6); stuff = L - len(std) - len(f)
            assert 0 <= stuff <= 16, (off, L, len(f))
            out[off + 6:po] = b'\xff' * stuff + std + f
        pos += pl


def load_subs(name):
    out = []
    for ln in open(os.path.join(MOV, 'subs', name + '.tsv'), encoding='utf-8'):
        ln = ln.rstrip('\n')
        if not ln or ln.startswith('#'): continue
        p = ln.split('\t')
        if len(p) >= 4 and p[3].strip():
            out.append((round(float(p[0]) * FPS), round(float(p[1]) * FPS), p[3].strip()))
    return out


# ---------- 인코딩 ----------
def decode_frames(es, need):
    """표시 순서 프레임 번호 집합 need -> {n: yuv420p bytes(ndarray)}"""
    got = {}; c = av.open(io.BytesIO(es), format='mpegvideo')
    for n, fr in enumerate(c.decode(video=0)):
        if n in need: got[n] = fr.to_ndarray(format='yuv420p').ravel()
        if n > max(need): break
    c.close()
    return got


def encode(frames, keys, q, intra, inter, tmp):
    with open(tmp, 'wb') as f:
        for fr in frames: f.write(fr.tobytes())
    expr = '+'.join('eq(n,%d)' % k for k in keys)
    cmd = [FF, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'yuv420p', '-s', '%dx%d' % (W, H),
           '-r', str(FPS), '-i', tmp, '-c:v', 'mpeg1video', '-q:v', str(q), '-qmin', '1', '-bf', '2', '-g', '100000',
           '-force_key_frames', 'expr:' + expr, '-sc_threshold', '1000000000', '-b_strategy', '0',
           '-intra_matrix', ','.join(map(str, intra)), '-inter_matrix', ','.join(map(str, inter)),
           '-mbd', 'rd', '-trellis', '1', '-f', 'mpeg1video', '-']
    return subprocess.run(cmd, capture_output=True, check=True).stdout


class BW:
    def __init__(self): self.v = 0; self.n = 0; self.out = bytearray()
    def put(self, bits, n):
        for i in range(n - 1, -1, -1):
            self.v = (self.v << 1) | ((bits >> i) & 1); self.n += 1
            if self.n == 8: self.out.append(self.v); self.v = 0; self.n = 0
    def code(self, s):
        for ch in s: self.put(int(ch), 1)
    def bytes(self):
        if self.n: self.put(0, 8 - self.n)
        return bytes(self.out)


def skip_picture(ptype, tr):
    """모든 매크로블록을 기준 그림에서 그대로 복사하는 P/B 그림 (슬라이스 1개, 첫·끝 MB 만 MV 0 으로 부호화)."""
    w = BW(); w.code('00000000' '00000000' '00000001' '00000000')
    w.put(tr, 10); w.put(ptype, 3); w.put(0xFFFF, 16)
    w.put(0, 1); w.put(1, 3)                    # full_pel_forward, forward_f_code
    if ptype == 3: w.put(0, 1); w.put(1, 3)     # backward
    w.put(0, 1)                                 # extra_bit_picture
    hdr = w.bytes()
    w = BW(); w.code('00000000' '00000000' '00000001' '00000001')
    w.put(8, 5); w.put(0, 1)                    # quantiser_scale, extra_bit_slice
    mbt = '001' if ptype == 2 else '0010'       # P: MC not coded / B: forward MC not coded
    w.code('1'); w.code(mbt); w.code('1'); w.code('1')          # 첫 MB: 주소 증가 1, MV (0,0)
    inc = (W // 16) * (H // 16) - 1
    while inc > 33: w.code('00000001000'); inc -= 33           # macroblock_escape
    INC = {1: '1', 2: '011', 3: '010', 4: '0011', 5: '0010', 6: '00011', 7: '00010', 8: '0000111', 9: '0000110',
           10: '00001011', 11: '00001010', 12: '00001001', 13: '00001000', 14: '00000111', 15: '00000110',
           16: '0000010111', 17: '0000010110', 18: '0000010101', 19: '0000010100', 20: '0000010011', 21: '0000010010',
           22: '00000100011', 23: '00000100010', 24: '00000100001', 25: '00000100000', 26: '00000011111',
           27: '00000011110', 28: '00000011101', 29: '00000011100', 30: '00000011011', 31: '00000011010',
           32: '00000011001', 33: '00000011000'}
    w.code(INC[inc]); w.code(mbt); w.code('1'); w.code('1')     # 끝 MB
    return hdr + w.bytes()


EARLY_MAX = 65536       # 그림을 원본보다 앞당길 수 있는 최대 바이트
LATE_T = 9000           # 그림이 원본보다 늦게 도착해도 되는 최대 시간 (90kHz, 100ms)


def es_clock(src, pk):
    """영상 패킷마다 (ES 시작 위치, 그 패킷이 속한 팩의 SCR) 목록"""
    scr_at = []; p = 0
    while True:
        i = src.find(b'\0\0\1\xba', p)
        if i < 0: break
        d = src[i + 4:i + 9]
        scr = (((d[0] >> 1) & 7) << 30) | (d[1] << 22) | ((d[2] >> 1) << 15) | (d[3] << 7) | (d[4] >> 1)
        scr_at.append((i, scr)); p = i + 4
    import bisect
    offs = [o for o, _ in scr_at]
    out = []; pos = 0
    for off, sid, tot, po, pl, _ in pk:
        if sid != 0xE0: continue
        j = bisect.bisect_right(offs, off) - 1
        out.append((pos, scr_at[j][1] if j >= 0 else 0)); pos += pl
    return out


def late_limits(clock, U, es_len):
    """그림마다 '끝이 여기까지 와도 원본보다 LATE_T 이내로 늦는' ES 위치"""
    import bisect
    starts = [p for p, _ in clock]; scrs = [s for _, s in clock]
    # scr 는 증가한다고 보고, 시각 t 이하인 마지막 패킷의 끝
    mx = []; m = -1
    for s in scrs: m = max(m, s); mx.append(m)
    lim = []
    for u in U:
        j = bisect.bisect_right(starts, u['end'] - 1) - 1
        t = mx[j] + LATE_T
        jj = bisect.bisect_right(mx, t) - 1
        lim.append(starts[jj + 1] if jj + 1 < len(starts) else es_len)
    return lim


def layout(es, U, gops, g0, g1, need, lim_end):
    """need[g][q] = 그림 바이트 목록. 구간 처음부터 그림을 빈틈없이 잇되 모든 그림이 원본 끝 위치보다
    늦게 끝나지 않게(= 원본보다 늦게 도착하지 않게) GOP 별 q 를 고른다 (q 합이 가장 작은 조합).
    -> (구간 바이트, {k: 새 위치}, q 목록, 최대 앞당김) 또는 None"""
    A = U[gops[g0][0]]['start']; B = U[gops[g1][-1]]['end']

    def place(pos, g, pics):
        """그림마다 원본 시작 위치에 두되, 원본 끝을 넘으면 넘는 만큼만 앞당긴다. 앞당길 자리가 없으면
        도착 시각이 원본보다 LATE_T 이내로 늦는 데까지 허용. -> [(시작, 바이트)], 끝 또는 None"""
        ks = gops[g]; hdr = es[U[ks[0]]['start']:U[ks[0]]['pic']]; out = []
        for i, (k, pic) in enumerate(zip(ks, pics)):
            unit = (hdr if i == 0 else b'') + pic
            st = max(pos, min(U[k]['start'], U[k]['end'] - len(unit)))
            if st + len(unit) > min(lim_end[k], B) or U[k]['start'] - st > EARLY_MAX: return None, None
            out.append((st, unit)); pos = st + len(unit)
        return out, pos

    states = {A: (0, [])}          # 끝 위치 -> (q 합, q 목록)
    for g in range(g0, g1 + 1):
        nxt = {}
        for pos, (cost, ql) in states.items():
            for q, pics in need[g].items():
                _, p = place(pos, g, pics)
                if p is None: continue
                c = cost + q
                if p not in nxt or nxt[p][0] > c: nxt[p] = (c, ql + [q])
        items = sorted(nxt.items()); states = {}; best = None
        for p, v in items:
            if best is None or v[0] < best: states[p] = v; best = v[0]
        if not states: return None
    pos, (cost, qs) = min(states.items(), key=lambda x: x[1][0])
    buf = bytearray(); pos_new = {}; early = 0; cur = A
    for g, q in zip(range(g0, g1 + 1), qs):
        units_, cur = place(cur, g, need[g][q])
        for k, (st, unit) in zip(gops[g], units_):
            buf += bytes(st - (A + len(buf))) + unit
            pos_new[k] = st + len(unit) - len(need[g][q][gops[g].index(k)])
            early = max(early, U[k]['start'] - st)
    buf += bytes(B - A - len(buf))
    assert len(buf) == B - A
    return bytes(buf), pos_new, qs, early


def orig_sfd(name):
    import gdfs
    d = gdfs.Disc(); lba, size = d.files()[name + '.SFD'][:2]; return d.read(lba, size)


def build(name, log=print):
    src = orig_sfd(name)
    pk = sfd.packets(src)
    es = sfd.video_es(src, pk)
    U = units(es)
    nframes = len(U)
    intra, inter = matrices(es)
    subs = load_subs(name)
    by_disp = {u['disp']: k for k, u in enumerate(U)}
    gops = {}
    for k, u in enumerate(U): gops.setdefault(u['gop'], []).append(k)
    gdisp = {g: (min(U[k]['disp'] for k in ks), max(U[k]['disp'] for k in ks)) for g, ks in gops.items()}
    # 자막 프레임 -> 겹치는 GOP 구간 (끝에 GOP 하나 더)
    per = {}
    for a, b, t in subs:
        for n in range(max(0, a), min(nframes, b)): per[n] = t
    want = sorted({g for g, (lo, hi) in gdisp.items() for n in range(lo, hi + 1) if n in per})
    spans = []
    for g in want:
        g1 = min(g + 1, max(gops))
        if spans and g <= spans[-1][1] + 1: spans[-1][1] = max(spans[-1][1], g1)
        else: spans.append([g, g1])
    # 필요한 프레임 디코드
    need = set()
    plans = []
    for g0, g1 in spans:
        lo = gdisp[g0][0]; hi = gdisp[g1][1]
        first = U[gops[g0][0]]
        pre = first['tr'] > 0          # 열린 GOP: 앞 B 가 이전 기준 그림을 참조
        start = lo - 1 if pre else lo
        nxt = [g for g in gops if g > g1]
        nu = U[gops[nxt[0]][0]] if nxt else None
        tail = nu['disp'] if nu and nu['tr'] > 0 else None   # 다음 GOP 가 열린 GOP 면 그 I 까지 넣어 B 를 B 로 끝낸다
        end = tail if tail is not None else hi
        plans.append((g0, g1, start, end, pre, tail))
        need.update(range(start, end + 1))
    frames = decode_frames(es, need)
    lim_end = late_limits(es_clock(src, pk), U, len(es))
    texts = {}
    new = bytearray(es)
    U2 = [dict(u) for u in U]; changed = []
    tmp = os.path.join(MOV, 'tmp_%s.yuv' % name)
    for g0, g1, start, end, pre, tail in plans:
        seq = []
        for n in range(start, end + 1):
            fr = frames[n]
            if n in per:
                if per[n] not in texts: texts[per[n]] = render(per[n])
                fr = composite(fr, *texts[per[n]])
            seq.append(fr)
        keys = [U[gops[g][0]]['disp'] - start for g in range(g0, g1 + 1)]
        if pre: keys = [0] + keys
        if tail is not None: keys.append(tail - start)
        idx = [k for g in range(g0, g1 + 1) for k in gops[g]]      # 원본 그림(디코드 순서)
        # 원본 기준 그림(I/P) 자리 가운데 ffmpeg(B 최대 2장)가 저절로 만들지 않는 곳은 I 로 강제
        anchors = {U[k]['disp'] - start for k in idx if U[k]['type'] != 3}
        nfr = end - start + 1
        while True:
            ks_ = sorted(set(keys)); a = 0; got = set()
            while a < nfr:
                got.add(a)
                nk = [k for k in ks_ if k > a]
                a = min(a + 3, nk[0]) if nk else a + 3
            add = sorted(x for x in anchors if x not in got)
            if not add: break
            keys = sorted(set(keys) | {add[0]})
        need = {}; lay = None
        for q in QS:
            out = encode(seq, keys, q, intra, inter, tmp)
            ps = pic_spans(out)
            types = [(out[p + 5] >> 3) & 7 for p, _ in ps]
            if pre: ps = ps[1:]; types = types[1:]
            ps = ps[:len(idx)]; types = types[:len(idx)]
            want_t = [U[k]['type'] for k in idx]
            if [t == 3 for t in types] != [t == 3 for t in want_t]:
                raise RuntimeError('%s GOP %d-%d 그림 종류 불일치\n%s\n%s' % (name, g0, g1, types, want_t))
            # GOP 단위로 맞춘다: GOP 시작·끝 위치는 원본 그대로, 안의 그림은 차례로 붙이고 남는 곳은 0
            anc = sorted(([0] if pre else []) + [U[k]['disp'] - start for k, t in zip(idx, types) if t != 3])
            for g in range(g0, g1 + 1):
                ks = gops[g]
                pics = []
                for k in ks:
                    j = idx.index(k); p, e = ps[j]; t = types[j]; d = U[k]['disp'] - start
                    if t in (2, 3):
                        ref = max(x for x in anc if x < d)
                        if np.array_equal(seq[d], seq[ref]):
                            out_pic = skip_picture(t, 0)
                            o = es[U[k]['pic'] + 4:U[k]['pic'] + 8]; sp = bytearray(out_pic)
                            sp[4] = o[0]; sp[5] = (o[1] & 0xC0) | (sp[5] & 0x3F)
                            pics.append(bytes(sp)); continue
                    pic = bytearray(out[p:e]); o = es[U[k]['pic'] + 4:U[k]['pic'] + 8]
                    pic[4] = o[0]; pic[5] = (o[1] & 0xC0) | (pic[5] & 0x3F)   # temporal_reference 원본
                    pics.append(bytes(pic))
                need.setdefault(g, {})[q] = pics
            # 앞에서부터 GOP 마다 가장 고운 q 를 고른다. GOP 는 원본 자리에서 시작하되, 앞 GOP 가 넘치면
            # LATE_MAX 바이트까지 밀려도 된다 (구간 끝은 원본 그대로).
            lay = layout(es, U, gops, g0, g1, need, lim_end)
            if lay: break
        if not lay: raise RuntimeError('%s GOP %d-%d: 가장 거친 q 로도 자리 부족' % (name, g0, g1))
        A = U[gops[g0][0]]['start']; B = U[gops[g1][-1]]['end']
        data, pos_new, qs, late = lay
        new[A:B] = data
        for k, p in pos_new.items(): U2[k]['pic'] = p
        changed.append((A, B))
        log('  %s GOP %d-%d (프레임 %d-%d) q=%s 최대 앞당김 %d바이트' % (name, g0, g1, start, end, ','.join(map(str, qs)), late))
    if os.path.exists(tmp): os.remove(tmp)
    new = bytes(new)
    assert len(new) == len(es)
    # 패킷에 다시 채우기
    out = bytearray(src); p = 0
    for off, sid, total, po, pl, _ in pk:
        if sid == 0xE0: out[po:po + pl] = new[p:p + pl]; p += pl
    assert p == len(new)
    pb, db = ts_base(src, pk, es, U)
    for a, b in changed: rewrite_headers(out, pk, new, U2, pb, db, a, b)
    # 확인: 음성·비영상 바이트 동일, 프레임 수 동일
    vmask = bytearray(len(src))
    for off, sid, total, po, pl, _ in pk:
        if sid == 0xE0: vmask[off + 6:po + pl] = b'\1' * (po + pl - off - 6)
    a = np.frombuffer(src, np.uint8); b = np.frombuffer(bytes(out), np.uint8); m = np.frombuffer(bytes(vmask), np.uint8)
    assert np.array_equal(a[m == 0], b[m == 0]), '영상 외 바이트 변경'
    c = av.open(io.BytesIO(new), format='mpegvideo'); cnt = sum(1 for _ in c.decode(video=0)); c.close()
    assert cnt == nframes, (cnt, nframes)
    os.makedirs(os.path.join(MOV, 'out'), exist_ok=True)
    open(os.path.join(MOV, 'out', name + '.SFD'), 'wb').write(out)
    log('%s: 자막 %d줄, 구간 %d개, %d 프레임 OK' % (name, len(subs), len(plans), cnt))


if __name__ == '__main__':
    names = sys.argv[1:]
    if names == ['all']:
        names = sorted(f[:-4] for f in os.listdir(os.path.join(MOV, 'subs')) if f.endswith('.tsv'))
    for n in names: build(n)
