# SFD (CRI Sofdec) = MPEG-1 system stream: video E0 (MPEG-1), audio C0 (ADX).
import struct, sys

def packets(d):
    """[(off, sid, total, payload_off, payload_len, pts)] for every PES packet; packs skipped."""
    out = []; p = 0; n = len(d)
    while p + 4 <= n:
        if d[p:p+3] != b'\0\0\1':
            q = d.find(b'\0\0\1', p)
            if q < 0: break
            p = q; continue
        c = d[p+3]
        if c == 0xBA:   # MPEG-1 pack header (12 bytes) or MPEG-2 (14+)
            if d[p+4] & 0xC0 == 0x40: p += 14 + (d[p+13] & 7)
            else: p += 12
            continue
        if c == 0xB9: p += 4; continue
        ln = struct.unpack_from('>H', d, p+4)[0]; total = 6 + ln
        q = p + 6; pts = None
        if c not in (0xBB, 0xBE, 0xBF):
            while d[q] == 0xFF: q += 1
            if d[q] & 0xC0 == 0x40: q += 2
            if d[q] & 0xF0 == 0x20:
                pts = _ts(d, q); q += 5
            elif d[q] & 0xF0 == 0x30:
                pts = _ts(d, q); q += 10
            else: q += 1
        out.append((p, c, total, q, p + total - q, pts))
        p += total
    return out

def _ts(d, q):
    return (((d[q] >> 1) & 7) << 30) | (d[q+1] << 22) | ((d[q+2] >> 1) << 15) | (d[q+3] << 7) | (d[q+4] >> 1)

def video_es(d, pk=None):
    pk = pk or packets(d)
    return b''.join(d[o:o+l] for _, s, _, o, l, _ in pk if s == 0xE0)

def pictures(es):
    """[(offset, type, temporal_ref)] in decode order; GOP header offsets included as type 'G'."""
    out = []; i = es.find(b'\0\0\1')
    while i >= 0 and i + 6 <= len(es):
        c = es[i+3]
        if c == 0x00:
            out.append((i, (es[i+5] >> 3) & 7, (es[i+4] << 2) | (es[i+5] >> 6)))
        elif c == 0xB8:
            out.append((i, 'G', es[i+7] & 0x40))   # closed_gop flag
        i = es.find(b'\0\0\1', i + 3)
    return out

if __name__ == '__main__':
    for fn in sys.argv[1:]:
        d = open(fn, 'rb').read(); pk = packets(d)
        es = video_es(d, pk); pics = pictures(es)
        ps = [p for p in pics if p[1] != 'G']; gs = [p for p in pics if p[1] == 'G']
        seq = ''.join('G' if p[1] == 'G' else ' IPB'[p[1]] for p in pics[:60])
        print(fn.split('\\')[-1].split('/')[-1], 'pk', len(pk), 'v', sum(1 for x in pk if x[1]==0xE0), 'a', sum(1 for x in pk if x[1]==0xC0),
              'other', sorted(set(hex(x[1]) for x in pk if x[1] not in (0xE0, 0xC0))), 'frames', len(ps), 'gops', len(gs),
              'closed', sum(1 for g in gs if g[2]), seq)
