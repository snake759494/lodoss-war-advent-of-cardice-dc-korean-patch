# faster-whisper large-v3 transcription of movie audio -> work/movie/asr/<name>.json
import json, os, sys, time
from faster_whisper import WhisperModel
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
W = os.path.join(ROOT, 'work', 'movie', 'wav'); O = os.path.join(ROOT, 'work', 'movie', 'asr')
os.makedirs(O, exist_ok=True)
try:
    m = WhisperModel('large-v3', device='cuda', compute_type='float16'); dev = 'cuda'
except Exception:
    m = WhisperModel('large-v3', device='cpu', compute_type='int8'); dev = 'cpu'
names = sys.argv[1:] or sorted(f[:-4] for f in os.listdir(W) if f.endswith('.wav'))
for n in names:
    for vad in (True,):
        t = time.time()
        segs, info = m.transcribe(os.path.join(W, n + '.wav'), language='ja', beam_size=5, vad_filter=vad,
                                  condition_on_previous_text=False, word_timestamps=True)
        out = [{'s': round(s.start, 2), 'e': round(s.end, 2), 't': s.text.strip(), 'w': [[round(w.start, 2), round(w.end, 2), w.word] for w in (s.words or [])]} for s in segs]
        json.dump(out, open(os.path.join(O, '%s%s.json' % (n, '' if vad else '.novad')), 'w', encoding='utf-8'), ensure_ascii=False, indent=0)
        print(dev, n, 'vad' if vad else 'novad', len(out), '%.0fs' % (time.time() - t), flush=True)

