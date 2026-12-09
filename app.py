import importlib
import json
import os
import random
import re
import subprocess
import sys
import tempfile

import gradio as gr
import requests


def ensure(pkg, mod):
    try:
        importlib.import_module(mod)
    except Exception:
        subprocess.run([sys.executable, '-m', 'pip', 'install', '-q', pkg], check=False)


ensure('faster-whisper', 'faster_whisper')
ensure('rapidfuzz', 'rapidfuzz')
ensure('scenedetect[opencv]', 'scenedetect')

FONT = '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'
MODEL = {}


def probe(path):
    out = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration:stream=codec_type,width,height', '-of', 'json', path], capture_output=True, text=True).stdout
    info = json.loads(out)
    streams = info.get('streams', [])
    vid = [s for s in streams if s.get('codec_type') == 'video']
    return {'dur': float(info['format']['duration']), 'audio': any(s.get('codec_type') == 'audio' for s in streams), 'w': vid[0].get('width') if vid else 0, 'h': vid[0].get('height') if vid else 0}


def as_path(f):
    return f if isinstance(f, str) else getattr(f, 'name', str(f))


def load(files):
    out = []
    for f in files or []:
        p = as_path(f)
        try:
            d = probe(p)
            d['path'] = p
            out.append(d)
        except Exception:
            continue
    return out


def clean_text(t):
    return re.sub(r'[^A-Za-z0-9 .,!?-]', '', t or '').strip()


def render_seg(src, start, dur, audio, dst, fit, text, zoom=1.0):
    if fit == 'Blur fill':
        vf = 'split[a][b];[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=30:5[bg];[b]scale=1080:1920:force_original_aspect_ratio=decrease[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2'
    else:
        vf = 'scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920'
    if zoom > 1.001:
        vf += ',scale=%d:%d,crop=1080:1920' % (int(1080 * zoom) // 2 * 2, int(1920 * zoom) // 2 * 2)
    vf += ',setsar=1,fps=30,format=yuv420p'
    if text:
        q = chr(39)
        ff = (':fontfile=' + FONT) if os.path.exists(FONT) else ''
        vf += ',drawtext=text=' + q + text + q + ff + ':fontcolor=white:fontsize=64:box=1:boxcolor=black@0.55:boxborderw=24:x=(w-text_w)/2:y=h*0.72'
    cmd = ['ffmpeg', '-y', '-ss', '%.2f' % start, '-t', '%.2f' % dur, '-i', src]
    if not audio:
        cmd += ['-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo', '-shortest']
    cmd += ['-vf', vf, '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20', '-c:a', 'aac', '-b:a', '192k', '-ar', '48000', '-ac', '2', dst]
    subprocess.run(cmd, check=True, capture_output=True)


def concat(parts, dst):
    lst = dst + '.txt'
    with open(lst, 'w') as fh:
        fh.write(''.join("file '%s'" % p + chr(10) for p in parts))
    subprocess.run(['ffmpeg', '-y', '-f', 'concat', '-safe', '0', '-i', lst, '-c', 'copy', dst], check=True, capture_output=True)


def gemini_json(key, model, prompt):
    url = 'https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent' % model
    r = requests.post(url, headers={'x-goog-api-key': key, 'Content-Type': 'application/json'}, json={'contents': [{'parts': [{'text': prompt}]}], 'generationConfig': {'responseMimeType': 'application/json'}}, timeout=60)
    r.raise_for_status()
    txt = r.json()['candidates'][0]['content']['parts'][0]['text']
    return json.loads(txt)


RULE_PROMPT = ('Read these video campaign rules and return ONLY JSON with keys: min_seconds (number or null), max_seconds (number or null), required_hashtags_in_order (list of strings), max_hashtags (number or null), disclosure_text (string or null), complete_sentences_required (true/false), original_audio_required (true/false), language (string or null), banned (list of short strings), summary (list of 3 to 6 short strings). Rules:' + chr(10))


def num(v):
    try:
        return float(v)
    except Exception:
        return None


def get_rules_text(t):
    t = (t or '').strip()
    if not t.startswith('http') or ' ' in t:
        return t
    url = t
    m = re.search(r'docs.google.com/document/d/([A-Za-z0-9_-]+)', t)
    if m:
        url = 'https://docs.google.com/document/d/%s/export?format=txt' % m.group(1)
    r = requests.get(url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=30)
    r.raise_for_status()
    html = r.text
    html = re.sub(r'<script.*?</script>', ' ', html, flags=re.S | re.I)
    html = re.sub(r'<style.*?</style>', ' ', html, flags=re.S | re.I)
    html = re.sub(r'<[^>]+>', ' ', html)
    return ' '.join(html.split())[:20000]


def read_rules(key, model, text):
    base = {'min_seconds': None, 'max_seconds': None, 'required_hashtags_in_order': [], 'max_hashtags': None, 'disclosure_text': None, 'complete_sentences_required': False, 'original_audio_required': False, 'language': None, 'banned': [], 'summary': []}
    if not key or not (text or '').strip():
        return base, 'No Gemini key or rules text, so the slider values are used.'
    try:
        data = gemini_json(key.strip(), model.strip(), RULE_PROMPT + get_rules_text(text))
        if isinstance(data, list) and data:
            data = data[0]
        if isinstance(data, dict):
            base.update({k: v for k, v in data.items() if k in base and v is not None})
        return base, 'Rules read by Gemini.'
    except Exception as e:
        return base, 'Could not read the rules (%s), so the slider values are used.' % str(e)[:150]


def analyse_ref(path):
    from scenedetect import open_video, SceneManager, ContentDetector
    video = open_video(path)
    sm = SceneManager()
    sm.add_detector(ContentDetector(threshold=27.0))
    sm.detect_scenes(video)
    shots = [(s.get_seconds(), e.get_seconds()) for s, e in sm.get_scene_list()]
    shots = [(s, e) for s, e in shots if e - s >= 0.3]
    if not shots:
        shots = [(0.0, probe(path)['dur'])]
    return shots


def make_plan(durs, lo, hi):
    total = sum(durs)
    target = min(max(total, lo), hi)
    plan, t, i = [], 0.0, 0
    while t < target - 0.05 and i < 300:
        d = min(durs[i % len(durs)], target - t)
        plan.append(d)
        t += d
        i += 1
    return plan, target


def transcribe(path, size):
    from faster_whisper import WhisperModel
    if MODEL.get('size') != size:
        MODEL['size'] = size
        MODEL['m'] = WhisperModel(size, device='auto', compute_type='auto')
    segs, _ = MODEL['m'].transcribe(path, word_timestamps=True, vad_filter=True)
    words = []
    for s in segs:
        for w in (s.words or []):
            t = re.sub(r'[^a-z0-9]', '', w.word.lower())
            if t:
                words.append((t, float(w.start), float(w.end)))
    return words


def find_match(ref_w, src_words):
    from rapidfuzz import fuzz
    n = len(ref_w)
    target = ' '.join(ref_w)
    best = (0, None, None)
    for ci, sw in enumerate(src_words):
        for i in range(0, len(sw) - n + 1):
            cand = ' '.join(x[0] for x in sw[i:i + n])
            sc = fuzz.ratio(target, cand)
            if sc > best[0]:
                best = (sc, ci, i)
    return best


def match_plan(ref_shots, ref_words, src_words):
    plan = []
    for s0, e0 in ref_shots:
        ws = [w for w in ref_words if w[1] >= s0 - 0.05 and w[2] <= e0 + 0.05]
        item = {'d': e0 - s0, 'src': None, 's': 0.0, 'score': 0}
        if len(ws) >= 3:
            sc, ci, i = find_match([w[0] for w in ws], src_words)
            if ci is not None and sc >= 70:
                first = src_words[ci][i]
                item = {'d': e0 - s0, 'src': ci, 's': max(0.0, first[1] - (ws[0][1] - s0)), 'score': sc}
        plan.append(item)
    return plan


def edit_matched(plan, clips, seed, lo, hi, fit, text, work, idx):
    rng = random.Random(seed)
    parts, total, prev = [], 0.0, None
    for n, p in enumerate(plan):
        d = p['d'] * rng.uniform(0.92, 1.08)
        if p['src'] is not None:
            ci, s = p['src'], p['s'] + rng.uniform(-0.12, 0.12)
        elif prev:
            ci, s = prev
        else:
            ci = rng.randrange(len(clips))
            s = rng.uniform(0, max(0.0, clips[ci]['dur'] - d))
        s = max(0.0, s)
        d = min(d, clips[ci]['dur'] - s, hi - total)
        if d < 0.4:
            continue
        fp = os.path.join(work, 'm%d_%d.mp4' % (idx, n))
        render_seg(clips[ci]['path'], s, d, clips[ci]['audio'], fp, fit, text, rng.uniform(1.0, 1.08))
        parts.append(fp)
        prev = (ci, s + d)
        total += d
    guard = 0
    while total < lo and prev and guard < 30:
        guard += 1
        ci, s = prev
        d = min(2.0, clips[ci]['dur'] - s, hi - total)
        if d < 0.4:
            break
        fp = os.path.join(work, 'x%d_%d.mp4' % (idx, guard))
        render_seg(clips[ci]['path'], s, d, clips[ci]['audio'], fp, fit, text, 1.0)
        parts.append(fp)
        prev = (ci, s + d)
        total += d
    if not parts:
        return None, 0.0
    out = os.path.join(work, 'edit_%d.mp4' % (idx + 1))
    concat(parts, out)
    return out, total


def edit_pace(clips, plan, seed, fit, text, work, idx):
    rng = random.Random(seed)
    parts, total = [], 0.0
    for n, d in enumerate(plan):
        c = rng.choice(clips)
        dd = min(d, c['dur'])
        start = rng.uniform(0, max(0.0, c['dur'] - dd))
        p = os.path.join(work, 'p%d_%d.mp4' % (idx, n))
        render_seg(c['path'], start, dd, c['audio'], p, fit, text)
        parts.append(p)
        total += dd
    out = os.path.join(work, 'edit_%d.mp4' % (idx + 1))
    concat(parts, out)
    return out, total


def edit_whole(clips, target, hi, seed, fit, text, work, idx):
    rng = random.Random(seed)
    order = clips[:]
    rng.shuffle(order)
    parts, total = [], 0.0
    for n, c in enumerate(order):
        if total + c['dur'] > hi:
            continue
        p = os.path.join(work, 'w%d_%d.mp4' % (idx, n))
        render_seg(c['path'], 0, c['dur'], c['audio'], p, fit, text)
        parts.append(p)
        total += c['dur']
        if total >= target:
            break
    if not parts:
        return None, 0.0
    out = os.path.join(work, 'edit_%d.mp4' % (idx + 1))
    concat(parts, out)
    return out, total


def build_caption(rules, topic, manual, key, model):
    body = (manual or '').strip()
    if not body and key and (topic or '').strip():
        try:
            data = gemini_json(key.strip(), model.strip(), 'Write one short engaging TikTok caption (no hashtags) about: ' + topic + '. Return ONLY JSON like {"caption": "..."}.')
            body = str(data.get('caption', '')) if isinstance(data, dict) else ''
        except Exception:
            body = ''
    body = re.sub(r'#[A-Za-z0-9_]+', '', body).strip()
    disc = rules.get('disclosure_text')
    if disc and disc.lower() not in body.lower():
        body = (disc + ' ' + body).strip()
    tags = ['#' + str(t).lstrip('#') for t in (rules.get('required_hashtags_in_order') or [])]
    mx = num(rules.get('max_hashtags'))
    if mx:
        tags = tags[:int(mx)]
    return (body + ' ' + ' '.join(tags)).strip()


def run(files, refs, rules_text, key, model, topic, caption_in, min_s, max_s, how_many, whole, fit, overlay, match, wsize):
    clips = load(files)
    if not clips:
        return None, 'Upload at least one video.', ''
    rules, note = read_rules(key, model, rules_text)
    lo = num(rules.get('min_seconds')) or float(min_s)
    hi = num(rules.get('max_seconds')) or float(max_s)
    if lo > hi:
        lo, hi = hi, lo
    force_whole = bool(rules.get('complete_sentences_required')) or bool(rules.get('original_audio_required')) or whole
    items, ref_notes = [], []
    for r in load(refs):
        try:
            shots = analyse_ref(r['path'])
            items.append({'path': r['path'], 'shots': shots, 'words': None})
            ref_notes.append('%d shots, avg %.1fs' % (len(shots), sum(e - s for s, e in shots) / len(shots)))
        except Exception as e:
            ref_notes.append('could not read a reference (%s)' % str(e)[:60])
    use_match = bool(match) and len(items) > 0
    src_words = None
    if use_match:
        try:
            src_words = [transcribe(c['path'], wsize) for c in clips]
            for it in items:
                it['words'] = transcribe(it['path'], wsize)
        except Exception as e:
            use_match = False
            ref_notes.append('footage matching unavailable (%s), using timing only' % str(e)[:80])
    if not items:
        items = [{'path': None, 'shots': [(k * 2.0, (k + 1) * 2.0) for k in range(12)], 'words': None}]
        ref_notes.append('no reference, default 2s pacing')
    work = tempfile.mkdtemp()
    text = clean_text(overlay)
    outs, lines = [], []
    for i in range(int(how_many)):
        it = items[i % len(items)]
        durs = [e - s for s, e in it['shots']]
        plan, target = make_plan(durs, lo, hi)
        detail = ''
        try:
            o = None
            if use_match and it['words'] is not None:
                mp = match_plan(it['shots'], it['words'], src_words)
                matched = [p for p in mp if p['src'] is not None]
                if matched:
                    o, total = edit_matched(mp, clips, i + 1, lo, hi, fit, text, work, i)
                    detail = ', matched %d of %d shots (avg score %.0f)' % (len(matched), len(mp), sum(p['score'] for p in matched) / len(matched))
                else:
                    detail = ', no matching footage found, used timing only'
            if o is None:
                if force_whole:
                    o, total = edit_whole(clips, target, hi, i + 1, fit, text, work, i)
                else:
                    o, total = edit_pace(clips, plan, i + 1, fit, text, work, i)
        except subprocess.CalledProcessError as e:
            lines.append('Edit %d failed: %s' % (i + 1, (e.stderr or b'').decode(errors='ignore')[-200:]))
            continue
        if not o:
            lines.append('Edit %d: no clips fit the length limits.' % (i + 1))
            continue
        info = probe(o)
        ok_len = lo - 0.3 <= info['dur'] <= hi + 0.3
        ok_res = info['w'] == 1080 and info['h'] == 1920
        outs.append(o)
        lines.append('- Edit %d: %.1fs %s, %dx%d %s, audio %s%s' % (i + 1, info['dur'], 'OK' if ok_len else 'OUTSIDE %.0f-%.0fs' % (lo, hi), info['w'], info['h'], 'OK' if ok_res else 'WRONG SIZE', 'yes' if info['audio'] else 'no', detail))
    caption = build_caption(rules, topic, caption_in, key, model)
    nl = chr(10)
    mode = 'matching the reference footage with small variations' if use_match else ('whole clips' if force_whole else 'reference pacing')
    head = ['Rules: ' + note, 'Length limits used: %.0f to %.0f seconds.' % (lo, hi), 'Mode: ' + mode + '.', 'References: ' + '; '.join(ref_notes) + '.']
    summ = rules.get('summary') or []
    if summ:
        head.append('Rule summary: ' + ' | '.join(str(s) for s in summ))
    if use_match and rules.get('complete_sentences_required'):
        head.append('The rules want complete sentences, so check each edit starts and ends cleanly.')
    tag_n = len(re.findall(r'#[A-Za-z0-9_]+', caption))
    mx = num(rules.get('max_hashtags'))
    if mx and tag_n > mx:
        head.append('Caption has too many hashtags.')
    report = nl.join(head + [''] + lines + ['', 'Always watch each edit before posting.'])
    return (outs or None), report, caption


with gr.Blocks(title='Clipper') as demo:
    gr.Markdown('# Clipper' + chr(10) + 'Paste the rules or the campaign link, add the source footage and the top clips you want to follow, get similar edits.')
    rules_text = gr.Textbox(label='1. Paste the campaign rules, or the campaign / Google Doc link', lines=8)
    key = gr.Textbox(label='Gemini API key (typed here, never saved)', type='password')
    files = gr.File(label='2. Source footage (the full videos or clips to cut from)', file_count='multiple', file_types=['video'], type='filepath')
    refs = gr.File(label='3. Top clips to follow (screen recordings)', file_count='multiple', file_types=['video'], type='filepath')
    topic = gr.Textbox(label='What is the video about? (for the caption)')
    caption_in = gr.Textbox(label='Or write your own caption text (optional)')
    how_many = gr.Slider(1, 8, value=3, step=1, label='How many edits')
    btn = gr.Button('Make my edits', variant='primary')
    out = gr.File(label='Finished videos', file_count='multiple')
    report = gr.Markdown()
    caption = gr.Textbox(label='Caption to paste', lines=3)
    with gr.Accordion('Advanced', open=False):
        match = gr.Checkbox(value=True, label='Follow the same footage as the top clips (finds their moments in your source)')
        wsize = gr.Radio(['tiny', 'base', 'small'], value='base', label='Speech matching accuracy (bigger is slower)')
        model = gr.Textbox(label='Gemini model', value='gemini-2.5-flash')
        min_s = gr.Slider(5, 60, value=10, step=1, label='Minimum seconds (used if rules do not say)')
        max_s = gr.Slider(10, 180, value=30, step=1, label='Maximum seconds (used if rules do not say)')
        whole = gr.Checkbox(value=False, label='Always keep clips whole')
        fit = gr.Radio(['Crop to fill', 'Blur fill'], value='Crop to fill', label='Vertical style')
        overlay = gr.Textbox(label='On-screen text (optional)')
    btn.click(run, [files, refs, rules_text, key, model, topic, caption_in, min_s, max_s, how_many, whole, fit, overlay, match, wsize], [out, report, caption])

if __name__ == '__main__':
    demo.launch(share=True)
