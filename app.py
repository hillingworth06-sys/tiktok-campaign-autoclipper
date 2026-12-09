import json
import os
import random
import re
import subprocess
import tempfile

import gradio as gr

MIN_LEN, TARGET_MIN, TARGET_MAX = 10.0, 12.0, 25.0


def probe(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type",
         "-of", "json", path], capture_output=True, text=True).stdout
    info = json.loads(out)
    dur = float(info["format"]["duration"])
    has_audio = any(s.get("codec_type") == "audio" for s in info.get("streams", []))
    return dur, has_audio


def as_path(f):
    return f if isinstance(f, str) else getattr(f, "name", str(f))


def clean_text(t):
    return re.sub(r"[^A-Za-z0-9 .,!?-]", "", t or "").strip()


def pick_clips(clips, variation):
    rng = random.Random(int(variation))
    order = clips[:]
    rng.shuffle(order)
    chosen, total = [], 0.0
    for c in order:
        if total + c["dur"] > TARGET_MAX:
            continue
        chosen.append(c)
        total += c["dur"]
        if total >= TARGET_MIN:
            break
    return chosen, total


def normalise(c, dst, text):
    vf = ("scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
          "setsar=1,fps=30,format=yuv420p")
    if text:
        vf += (",drawtext=text='%s':fontcolor=white:fontsize=64:box=1:boxcolor=black@0.55:"
               "boxborderw=24:x=(w-text_w)/2:y=h*0.72" % text)
    cmd = ["ffmpeg", "-y", "-i", c["path"]]
    if not c["audio"]:
        cmd += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-shortest"]
    cmd += ["-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", dst]
    subprocess.run(cmd, check=True, capture_output=True)


def build_caption(hook, extra1, extra2):
    tags = ["#BlizzardPartner", "#Overwatch"]
    for t in (extra1, extra2):
        t = (t or "").strip().replace(" ", "")
        if t:
            tags.append(t if t.startswith("#") else "#" + t)
    tags = tags[:4]
    return "Ad | %s %s" % (clean_text(hook), " ".join(tags)), len(tags)


def make_edit(files, overlay, hook, tag3, tag4, variation):
    if not files:
        return None, "Upload at least one trailer clip.", ""
    clips = []
    for f in files:
        p = as_path(f)
        try:
            d, a = probe(p)
            clips.append({"path": p, "dur": d, "audio": a})
        except Exception:
            continue
    if not clips:
        return None, "Could not read those files.", ""
    chosen, total = pick_clips(clips, variation)
    if not chosen:
        longest = max(clips, key=lambda c: c["dur"])
        chosen, total = [longest], longest["dur"]
    if total < MIN_LEN:
        return None, "Your clips only add up to %.1fs. Upload more clips (minimum 10s)." % total, ""
    work = tempfile.mkdtemp()
    text = clean_text(overlay)
    parts = []
    for i, c in enumerate(chosen):
        dst = os.path.join(work, "p%d.mp4" % i)
        normalise(c, dst, text)
        parts.append(dst)
    lst = os.path.join(work, "list.txt")
    with open(lst, "w") as fh:
        fh.write("".join("file '%s'\n" % p for p in parts))
    out = os.path.join(work, "edit_v%d.mp4" % int(variation))
    subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst,
                    "-c", "copy", out], check=True, capture_output=True)
    cap, _ = build_caption(hook, tag3, tag4)
    msg = "Done: %d clips, %.1fs, 1080x1920. Whole clips used, so spoken lines are complete." % (len(chosen), total)
    return out, msg, cap


CSS = """
.gradio-container {max-width: 480px !important; margin: auto !important;}
button.primary {background: linear-gradient(135deg,#6366f1,#a855f7) !important; color: #fff !important; border-radius: 12px !important; font-weight: 700 !important;}
"""

with gr.Blocks(css=CSS, title="AutoClipper") as demo:
    gr.Markdown("# AutoClipper\nBuild a 12-25s vertical edit from your official trailer clips.")
    files = gr.File(label="Trailer clips", file_count="multiple", file_types=["video"], type="filepath")
    overlay = gr.Textbox(label="On-screen text (English, optional)", placeholder="e.g. Who are you picking?")
    variation = gr.Number(label="Variation (change for a different edit)", value=1, precision=0)
    hook = gr.Textbox(label="Caption text", placeholder="Your caption...")
    tag3 = gr.Textbox(label="Extra hashtag 3 (optional)")
    tag4 = gr.Textbox(label="Extra hashtag 4 (optional)")
    btn = gr.Button("Make my edit", variant="primary", size="lg")
    status = gr.Markdown()
    video = gr.Video(label="Your edit (press and hold to save)")
    caption = gr.Textbox(label="Caption to paste into TikTok", lines=3, show_copy_button=True)
    btn.click(make_edit, [files, overlay, hook, tag3, tag4, variation], [video, status, caption])

if __name__ == "__main__":
    demo.launch(share=True)
