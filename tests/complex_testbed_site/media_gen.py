"""
Synthesize genuine H.264/AAC MP4 incident & infrastructure briefing videos for AetherGrid Console.
Produces animated radar sweeps, telemetry bars, chapter callouts, and dual-tone chime audio.
"""

from __future__ import annotations

import math
from pathlib import Path
import av
import numpy as np
from PIL import Image, ImageDraw, ImageFont


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for cand in (
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\consola.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ):
        if Path(cand).exists():
            try:
                return ImageFont.truetype(cand, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def generate_briefing_mp4(
    out_path: Path,
    *,
    title: str,
    subtitle: str,
    badge: str,
    accent_rgb: tuple[int, int, int],
    chapters: list[tuple[float, str]],
    duration_s: float = 12.0,
    fps: int = 12,
    width: int = 640,
    height: int = 360,
    force: bool = False,
) -> Path:
    """Render an H.264 + AAC .mp4 briefing with faststart metadata cleanly."""
    out_path = Path(out_path)
    if out_path.is_file() and out_path.stat().st_size > 8192 and not force:
        return out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)

    title_font = _load_font(24)
    sub_font = _load_font(15)
    mono_font = _load_font(18)

    total_frames = int(round(duration_s * fps))
    sr = 44100
    container = av.open(str(out_path), mode="w", options={"movflags": "faststart"})
    try:
        vstream = container.add_stream("libx264", rate=fps)
        vstream.width = width
        vstream.height = height
        vstream.pix_fmt = "yuv420p"
        vstream.options = {"preset": "ultrafast", "crf": "25"}

        astream = container.add_stream("aac", rate=sr)
        astream.layout = "mono"

        r_c, g_c, b_c = accent_rgb
        for idx in range(total_frames):
            t = idx / float(fps)
            cur_chap = chapters[0][1]
            for c_t, c_lbl in chapters:
                if t >= c_t:
                    cur_chap = c_lbl

            img = Image.new("RGB", (width, height), (9, 13, 22))
            draw = ImageDraw.Draw(img)

            # Subtle grid backdrop
            for gx in range(40, width, 48):
                draw.line([(gx, 0), (gx, height)], fill=(18, 25, 40), width=1)
            for gy in range(40, height, 48):
                draw.line([(0, gy), (width, gy)], fill=(18, 25, 40), width=1)

            draw.rounded_rectangle([20, 20, width - 20, height - 20], radius=16, fill=(14, 20, 34), outline=(44, 58, 88), width=2)
            draw.rounded_rectangle([40, 38, 228, 66], radius=10, fill=(r_c, g_c, b_c))
            draw.text((52, 43), badge, fill=(255, 255, 255), font=sub_font)

            # Rotating telemetry ring on top-right
            cx, cy, rad = width - 82, 82, 34
            draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], outline=(38, 52, 80), width=4)
            ang_start = (t * 90) % 360
            draw.arc([cx - rad, cy - rad, cx + rad, cy + rad], start=ang_start, end=ang_start + 135, fill=(r_c, g_c, b_c), width=5)

            draw.text((40, 84), title, fill=(241, 245, 255), font=title_font)
            draw.text((40, 120), subtitle, fill=(156, 170, 198), font=sub_font)

            # Active chapter & live clock readout
            draw.rounded_rectangle([40, 166, width - 40, 226], radius=10, fill=(11, 16, 28), outline=(58, 76, 114), width=1)
            draw.text((56, 184), f"CHAPTER // {cur_chap}", fill=(224, 234, 252), font=mono_font)
            draw.text((width - 178, 184), f"{t:04.1f}s / {duration_s:04.1f}s", fill=(r_c, g_c, b_c), font=mono_font)

            # Telemetry spectrum bars
            base_x = 44
            for b in range(28):
                bar_h = int(14 + 34 * (0.5 + 0.5 * math.sin(t * 5.2 + b * 0.42)))
                bx = base_x + b * 19
                draw.rounded_rectangle([bx, 294 - bar_h, bx + 11, 298], radius=3, fill=(r_c, g_c, b_c))

            pct = min(1.0, max(0.0, t / max(0.1, duration_s)))
            draw.rounded_rectangle([40, 314, width - 40, 324], radius=5, fill=(32, 42, 64))
            draw.rounded_rectangle([40, 314, int(40 + (width - 80) * pct), 324], radius=5, fill=(r_c, g_c, b_c))

            vframe = av.VideoFrame.from_image(img)
            for pkt in vstream.encode(vframe):
                container.mux(pkt)

        samples_per_chunk = 1024
        total_samples = int(duration_s * sr)
        for start in range(0, total_samples, samples_per_chunk):
            n = min(samples_per_chunk, total_samples - start)
            ts = (np.arange(n, dtype=np.float32) + start) / float(sr)
            env = np.clip(np.sin(np.pi * (ts % 2.0) / 2.0), 0.0, 1.0) * 0.08
            freq = 392.0 if (start // sr) % 2 == 0 else 523.25
            pcm = (env * np.sin(2.0 * math.pi * freq * ts) * 32767.0).astype(np.int16).reshape(1, n)
            aframe = av.AudioFrame.from_ndarray(pcm, format="s16", layout="mono")
            aframe.sample_rate = sr
            for pkt in astream.encode(aframe):
                container.mux(pkt)

        for pkt in vstream.encode():
            container.mux(pkt)
        for pkt in astream.encode():
            container.mux(pkt)
    finally:
        container.close()
    return out_path


def ensure_complex_media(media_dir: Path) -> list[Path]:
    media_dir.mkdir(parents=True, exist_ok=True)
    specs = [
        {
            "file": media_dir / "sev1-failover-drill.mp4",
            "title": "SEV-1 Multi-Region BGP Failover Drill",
            "subtitle": "Automatic ingress drain from us-east-1 to eu-central-1 in 4.2s",
            "badge": "AETHERGRID SRE DRILL",
            "accent_rgb": (6, 182, 212),
            "chapters": [
                (0.0, "0:00 Root Cause Probe"),
                (4.0, "0:04 Ingress Traffic Shift"),
                (8.0, "0:08 Quorum Verification"),
            ],
        },
        {
            "file": media_dir / "gpu-coldstart-postmortem.mp4",
            "title": "GPU Inference Node Cold-Start Postmortem",
            "subtitle": "Eliminating 28s CUDA weight load spikes via warm KV pinning",
            "badge": "FINOPS & RUNTIME",
            "accent_rgb": (99, 102, 241),
            "chapters": [
                (0.0, "0:00 Cold-Start Bottleneck"),
                (4.0, "0:04 Pre-Warm Daemon"),
                (8.0, "0:08 P99 Latency Recovery"),
            ],
        },
    ]
    return [generate_briefing_mp4(s["file"], **{k: v for k, v in s.items() if k != "file"}) for s in specs]


if __name__ == "__main__":
    base = Path(__file__).resolve().parent / "static" / "media"
    print("Generated briefings:", ensure_complex_media(base))
