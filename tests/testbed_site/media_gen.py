"""
Synthesize genuine H.264/AAC MP4 demo videos for the NovaCloud testbed media hub.
Creates real seekable HTML5 videos with moving frame animations, chapter overlays,
and a soft harmonic audio stream without requiring an external ffmpeg binary.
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
        r"C:\Windows\Fonts\arial.ttf",
    ):
        if Path(cand).exists():
            try:
                return ImageFont.truetype(cand, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def generate_demo_mp4(
    out_path: Path,
    *,
    title: str,
    subtitle: str,
    accent_rgb: tuple[int, int, int],
    chapters: list[tuple[float, str]],
    duration_s: float = 12.0,
    fps: int = 12,
    width: int = 640,
    height: int = 360,
    force: bool = False,
) -> Path:
    """Render an H.264 + AAC .mp4 file with faststart metadata cleanly."""
    out_path = Path(out_path)
    if out_path.is_file() and out_path.stat().st_size > 8192 and not force:
        return out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)

    title_font = _load_font(28)
    sub_font = _load_font(16)
    mono_font = _load_font(20)

    total_frames = int(round(duration_s * fps))
    sr = 44100
    container = av.open(str(out_path), mode="w", options={"movflags": "faststart"})
    try:
        vstream = container.add_stream("libx264", rate=fps)
        vstream.width = width
        vstream.height = height
        vstream.pix_fmt = "yuv420p"
        vstream.options = {"preset": "ultrafast", "crf": "26"}

        astream = container.add_stream("aac", rate=sr)
        astream.layout = "mono"

        for idx in range(total_frames):
            t = idx / float(fps)
            cur_chap = chapters[0][1]
            for c_t, c_lbl in chapters:
                if t >= c_t:
                    cur_chap = c_lbl

            img = Image.new("RGB", (width, height), (18, 22, 34))
            draw = ImageDraw.Draw(img)

            # Subtle animated gradient card + header bar
            r_c, g_c, b_c = accent_rgb
            draw.rounded_rectangle([24, 24, width - 24, height - 24], radius=18, fill=(27, 33, 50), outline=(56, 68, 96), width=2)
            draw.rounded_rectangle([44, 44, 210, 74], radius=12, fill=(r_c, g_c, b_c))
            draw.text((58, 50), "NOVACLOUD DEMO", fill=(255, 255, 255), font=sub_font)

            draw.text((44, 96), title, fill=(244, 247, 255), font=title_font)
            draw.text((44, 138), subtitle, fill=(168, 179, 206), font=sub_font)

            # Chapter pill + live clock
            draw.rounded_rectangle([44, 184, width - 44, 246], radius=12, fill=(20, 25, 38), outline=(72, 86, 122), width=1)
            draw.text((62, 198), f"Chapter: {cur_chap}", fill=(224, 232, 252), font=mono_font)
            draw.text((width - 175, 198), f"{t:04.1f}s / {duration_s:04.1f}s", fill=(r_c, g_c, b_c), font=mono_font)

            # Moving visual waveform / indicator bars
            base_x = 48
            for b in range(28):
                bar_h = int(12 + 22 * (0.5 + 0.5 * math.sin(t * 4.5 + b * 0.45)))
                bx = base_x + b * 19
                draw.rounded_rectangle([bx, 294 - bar_h, bx + 11, 298], radius=4, fill=(r_c, g_c, b_c))

            # Progress bar
            pct = min(1.0, max(0.0, t / max(0.1, duration_s)))
            draw.rounded_rectangle([44, 312, width - 44, 322], radius=5, fill=(43, 52, 74))
            draw.rounded_rectangle([44, 312, int(44 + (width - 88) * pct), 322], radius=5, fill=(r_c, g_c, b_c))

            vframe = av.VideoFrame.from_image(img)
            for pkt in vstream.encode(vframe):
                container.mux(pkt)

        # Gentle 440/554Hz chime audio frames
        samples_per_chunk = 1024
        total_samples = int(duration_s * sr)
        for start in range(0, total_samples, samples_per_chunk):
            n = min(samples_per_chunk, total_samples - start)
            ts = (np.arange(n, dtype=np.float32) + start) / float(sr)
            env = np.clip(np.sin(np.pi * (ts % 2.0) / 2.0), 0.0, 1.0) * 0.08
            freq = 440.0 if (start // sr) % 2 == 0 else 554.37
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


def ensure_testbed_media(media_dir: Path) -> list[Path]:
    media_dir.mkdir(parents=True, exist_ok=True)
    specs = [
        {
            "file": media_dir / "workspace-tour.mp4",
            "title": "NovaCloud Workspace Onboarding",
            "subtitle": "Hardware provisioning, promo billing, and ticket workflows",
            "accent_rgb": (99, 102, 241),
            "chapters": [(0.0, "Overview & Layout"), (4.0, "Cart & Coupon Flow"), (8.0, "Support Escalation")],
        },
        {
            "file": media_dir / "analytics-deepdive.mp4",
            "title": "Latency Telemetry & Fleet Metrics",
            "subtitle": "Reading live SLA dashboards and team permission audits",
            "accent_rgb": (16, 185, 129),
            "chapters": [(0.0, "Metric Definitions"), (4.0, "Filtering Alerts"), (8.0, "Role RBAC Controls")],
        },
    ]
    return [generate_demo_mp4(s["file"], **{k: v for k, v in s.items() if k != "file"}) for s in specs]


if __name__ == "__main__":
    base = Path(__file__).resolve().parent / "static" / "media"
    print("Generated:", ensure_testbed_media(base))
