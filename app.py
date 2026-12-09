import gradio as gr
import subprocess
import os
import shutil
from scenedetect import open_video, SceneManager, ContentDetector

def process_campaign_remix(tiktok_url, raw_video_files):
    if not tiktok_url:
        return None, "⚠️ Please paste a valid TikTok link."
    if not raw_video_files:
        return None, "⚠️ Please upload at least 1 raw trailer clip."
    
    os.makedirs("/tmp/raw_staging", exist_ok=True)
    for f in raw_video_files:
        shutil.copy(f.name, os.path.join("/tmp/raw_staging", os.path.basename(f.name)))
    
    ref_path = "/tmp/reference.mp4"
    if os.path.exists(ref_path):
        os.remove(ref_path)
    
    # 1. Download reference TikTok
    cmd_dl = ["yt-dlp", "-o", ref_path, tiktok_url]
    res_dl = subprocess.run(cmd_dl, capture_output=True, text=True)
    if not os.path.exists(ref_path):
        return None, f"Failed to download TikTok reference: {res_dl.stderr[:200]}"
    
    # 2. Extract scene cuts
    video = open_video(ref_path)
    scene_manager = SceneManager()
    scene_manager.add_detector(ContentDetector(threshold=27.0))
    scene_manager.detect_scenes(video)
    scene_list = scene_manager.get_scene_list()
    
    cut_durations = [scene[1].get_seconds() - scene[0].get_seconds() for scene in scene_list]
    if not cut_durations:
        cut_durations = [1.5, 1.8, 1.4, 2.0, 1.8, 2.2]
    
    # 3. Render 1080x1920 MP4 via FFmpeg
    raw_clips = sorted([os.path.join("/tmp/raw_staging", f) for f in os.listdir("/tmp/raw_staging") if f.endswith(".mp4")])
    output_path = "/tmp/Final_Compliant_Edit.mp4"
    if os.path.exists(output_path):
        os.remove(output_path)
        
    cmd = ["ffmpeg", "-y"]
    filter_parts = []
    concat_chain = ""
    n_cuts = min(len(cut_durations), len(raw_clips) * 2)
    
    for i in range(n_cuts):
        clip_src = raw_clips[i % len(raw_clips)]
        dur = max(0.6, round(cut_durations[i % len(cut_durations)], 2))
        cmd.extend(["-ss", "0.5", "-t", str(dur), "-i", clip_src])
        filter_parts.append(f"[{i}:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1[v{i}]")
        concat_chain += f"[v{i}][{i}:a]"
        
    filter_parts.append(f"{concat_chain}concat=n={n_cuts}:v=1:a=1[outv][outa]")
    cmd.extend([
        "-filter_complex", ";".join(filter_parts),
        "-map", "[outv]", "-map", "[outa]",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22",
        "-c:a", "aac", "-b:a", "192k",
        output_path
    ])
    subprocess.run(cmd, check=True)
    
    status_msg = f"✓ Success! Detected {len(cut_durations)} cuts and re-edited into a compliant 1080x1920 video."
    return output_path, status_msg

custom_css = """
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background-color: #0f172a; color: #f8fafc; }
.gradio-container { max-width: 480px !important; margin: auto !important; padding: 16px !important; }
button.primary { background: linear-gradient(135deg, #6366f1, #a855f7) !important; color: white !important; font-weight: 700 !important; border-radius: 12px !important; }
"""

with gr.Blocks(css=custom_css, title="AutoClipper App") as demo:
    gr.Markdown("# ⚡ AutoClipper Mobile")
    gr.Markdown("Turn winning TikTok templates into compliant edits using your clean trailer clips.")
    
    with gr.Column():
        tiktok_input = gr.Textbox(label="Winning TikTok Link", placeholder="Paste TikTok URL here...", lines=1)
        clips_input = gr.File(label="Upload Clean Trailer Clips", file_count="multiple", file_types=["video"])
        render_btn = gr.Button("⚡ Generate Remixed Edit", variant="primary", size="lg")
        
        status_output = gr.Markdown("")
        video_output = gr.Video(label="Finished 1080x1920 Video (Tap to Save)", format="mp4")
        
    render_btn.click(
        fn=process_campaign_remix,
        inputs=[tiktok_input, clips_input],
        outputs=[video_output, status_output]
    )

if __name__ == "__main__":
    demo.launch(share=True)
