import os
import subprocess
import json
import argparse
from scenedetect import open_video, SceneManager, ContentDetector

def reverse_engineer_cuts(reference_video_path, threshold=27.0):
    """Detects exact millisecond cut timestamps of the winning reference video."""
    video = open_video(reference_video_path)
    scene_manager = SceneManager()
    scene_manager.add_detector(ContentDetector(threshold=threshold))
    scene_manager.detect_scenes(video)
    scene_list = scene_manager.get_scene_list()
    
    durations = [scene[1].get_seconds() - scene[0].get_seconds() for scene in scene_list]
    print(f"[+] Detected {len(durations)} distinct scene cuts: {durations}")
    return durations

def render_compliant_remix(raw_clips_folder, cut_durations, output_path="output_remix.mp4"):
    """Maps clean uncompressed campaign footage into the winning cut cadence and renders via FFmpeg."""
    raw_files = sorted([os.path.join(raw_clips_folder, f) for f in os.listdir(raw_clips_folder) if f.endswith('.mp4')])
    if not raw_files:
        raise ValueError(f"No .mp4 raw footage found in {raw_clips_folder}")

    cmd = ["ffmpeg", "-y"]
    filter_parts = []
    concat_chain = ""
    
    n_cuts = min(len(cut_durations), len(raw_files) * 2)
    for i in range(n_cuts):
        clip_source = raw_files[i % len(raw_files)]
        dur = max(0.6, round(cut_durations[i % len(cut_durations)], 2))
        cmd.extend(["-ss", "0.5", "-t", str(dur), "-i", clip_source])
        filter_parts.append(f"[{i}:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1[v{i}]")
        concat_chain += f"[v{i}][{i}:a]"
    
    filter_parts.append(f"{concat_chain}concat=n={n_cuts}:v=1:a=1[outv][outa]")
    filter_complex = ";".join(filter_parts)
    
    cmd.extend([
        "-filter_complex", filter_complex,
        "-map", "[outv]", "-map", "[outa]",
        "-c:v", "libx264", "-preset", "fast", "-crf", "20",
        "-c:a", "aac", "-b:a", "192k",
        output_path
    ])
    
    print(f"[*] Rendering compliant edit to {output_path}...")
    subprocess.run(cmd, check=True)
    print(f"[✓] Render finished successfully: {output_path}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AutoClipper: Decompile winning TikTok and re-edit clean clips")
    parser.add_argument("--ref", required=True, help="Path to downloaded winning reference video")
    parser.add_argument("--raw", required=True, help="Folder containing clean trailer slices")
    parser.add_argument("--out", default="final_compliant_edit.mp4", help="Output MP4 filename")
    args = parser.parse_args()
    
    cuts = reverse_engineer_cuts(args.ref)
    render_compliant_remix(args.raw, cuts, args.out)
