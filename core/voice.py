"""
ARIA — Lightweight On-Demand Local Voice Assistant (v5.0)
- STT: faster-whisper (CPU INT8, unloaded when inactive — zero GPU VRAM)
- TTS: Piper TTS (piper-tts) with automatic Windows SAPI fallback (zero required downloads)
- Push-to-talk only (wake-word detection is not currently supported); zero continuous capture when inactive.
"""

from __future__ import annotations

import io
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
import weakref
from pathlib import Path
from typing import Any, Optional

from config import TEMP_DIR, VOICE_MODELS_DIR
from core.lifecycle import lifecycle_manager
from memory.database import db
from memory.logger import logger


class VoiceManager:
    """Manages on-demand local speech-to-text and text-to-speech with zero idle GPU/RAM load."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tts_lock = threading.Lock()
        self._whisper_model = None
        self._whisper_model_name = ""
        self._last_stt_use: float = 0.0
        self._tts_proc: Optional[subprocess.Popen] = None
        self._speak_thread: Optional[threading.Thread] = None
        self._speak_gen: int = 0
        self._is_speaking = False
        self._recording = False
        self._rec_frames: list[bytes] = []
        self._rec_samplerate: int = 16000
        self._rec_stream = None

        self._stop_reaper = threading.Event()
        self._reaper = threading.Thread(target=self._idle_unload_loop, daemon=True, name="ARIA-Voice-Reaper")
        self._reaper.start()
        try:
            self_ref = weakref.ref(self)
            lifecycle_manager.register_thread("voice-reaper", self._reaper, stop_fn=self._stop_reaper.set, join_timeout=0.8)
            lifecycle_manager.register_shutdown_hook(
                f"voice_idle:{id(self)}",
                lambda r=self_ref: (
                    r().release_resources()
                    if (r() is not None and not lifecycle_manager.is_shutting_down and not lifecycle_manager.has_active_lease("voice"))
                    else None
                ),
                priority=31,
                idle_reclaim=True,
                lease_key="voice",
            )
            lifecycle_manager.register_shutdown_hook(
                f"voice_shutdown:{id(self)}",
                lambda r=self_ref: (r().shutdown() if r() is not None else None),
                priority=32,
                idle_reclaim=False,
            )
        except Exception:
            pass

    def _idle_unload_loop(self) -> None:
        """Unload Whisper model from RAM after 120s of inactivity."""
        while not self._stop_reaper.wait(timeout=30.0):
            if lifecycle_manager.is_shutting_down or lifecycle_manager.has_active_lease("voice"):
                continue
            if not lifecycle_manager.auto_reclaim_idle_resources:
                continue
            with self._lock:
                if self._whisper_model is not None and (time.time() - self._last_stt_use > 120.0):
                    self._whisper_model = None
                    self._whisper_model_name = ""
                    logger.info("Unloaded idle faster-whisper model from RAM", "VOICE")

    def release_resources(self) -> None:
        """Release mic stream, TTS subprocess, and Whisper memory without stopping the idle thread."""
        self.stop_speaking()
        self._recording = False
        if self._rec_stream is not None:
            try:
                self._rec_stream.stop()
                self._rec_stream.close()
            except Exception:
                pass
            self._rec_stream = None
        with self._lock:
            self._whisper_model = None
            self._whisper_model_name = ""
            self._rec_frames.clear()

    def shutdown(self) -> None:
        self._stop_reaper.set()
        self.release_resources()
        if self._reaper.is_alive() and self._reaper is not threading.current_thread():
            try:
                self._reaper.join(timeout=0.8)
            except Exception:
                pass

    def list_microphones(self) -> list[dict[str, Any]]:
        try:
            import sounddevice as sd
            devices = sd.query_devices()
            mics = []
            for idx, d in enumerate(devices):
                if d.get("max_input_channels", 0) > 0:
                    mics.append({"index": idx, "name": d.get("name", f"Mic {idx}"), "channels": d.get("max_input_channels")})
            return mics
        except Exception:
            return []

    def get_voice_status(self) -> dict[str, Any]:
        prefs = db.get_all_prefs()
        piper_voices = [p.name for p in VOICE_MODELS_DIR.glob("*.onnx")]
        return {
            "whisper_loaded": self._whisper_model is not None,
            "whisper_model": prefs.get("voice_whisper_model", "base"),
            "piper_voices_installed": piper_voices,
            "voice_rate": prefs.get("voice_rate", 1.0),
            "voice_language": prefs.get("voice_language", "auto"),
            "tts_enabled": bool(prefs.get("voice_tts_enabled", False)),
            "wake_word_supported": False,
            "wake_word_enabled": False,
            "is_speaking": self._is_speaking,
            "is_recording": self._recording,
            "microphones": self.list_microphones(),
        }

    # ── Push-to-Talk Recording & Transcription (CPU INT8) ─────────────────────

    @staticmethod
    def _resample_pcm16(raw_pcm: bytes, src_rate: int, dst_rate: int = 16000) -> bytes:
        if not raw_pcm or src_rate <= 0 or src_rate == dst_rate:
            return raw_pcm
        try:
            import numpy as np

            src = np.frombuffer(raw_pcm, dtype=np.int16).astype(np.float32)
            if src.size < 2:
                return raw_pcm
            dst_len = max(1, int(round(src.size * (float(dst_rate) / float(src_rate)))))
            x_old = np.linspace(0.0, 1.0, num=src.size, endpoint=False)
            x_new = np.linspace(0.0, 1.0, num=dst_len, endpoint=False)
            resampled = np.interp(x_new, x_old, src)
            return np.clip(np.rint(resampled), -32768, 32767).astype(np.int16).tobytes()
        except Exception:
            import array

            src_arr = array.array("h")
            src_arr.frombytes(raw_pcm[: len(raw_pcm) - (len(raw_pcm) % 2)])
            n = len(src_arr)
            if n < 2:
                return raw_pcm
            dst_len = max(1, int(round(n * (float(dst_rate) / float(src_rate)))))
            ratio = float(n - 1) / float(max(1, dst_len - 1))
            out = array.array("h")
            for i in range(dst_len):
                pos = i * ratio
                lo = int(pos)
                hi = min(n - 1, lo + 1)
                frac = pos - lo
                val = int(round(src_arr[lo] * (1.0 - frac) + src_arr[hi] * frac))
                out.append(max(-32768, min(32767, val)))
            return out.tobytes()

    def start_recording(self, device_index: int | None = None) -> tuple[bool, str]:
        if lifecycle_manager.is_shutting_down:
            return False, "ARIA is shutting down."
        if device_index is not None:
            if isinstance(device_index, bool) or not isinstance(device_index, int) or device_index < 0:
                return False, f"Invalid microphone device index: {device_index}"
        if self._recording:
            return True, "Already recording."
        stream = None
        try:
            import sounddevice as sd

            devices = sd.query_devices()
            if device_index is not None:
                if device_index >= len(devices):
                    return False, f"Microphone device index {device_index} is out of range."
                if int(devices[device_index].get("max_input_channels", 0) or 0) <= 0:
                    return False, f"Device index {device_index} has no audio input channels."

            with self._lock:
                self._rec_frames = []
                self._rec_samplerate = 16000
                self._recording = True

            def _cb(indata, frames, time_info, status):
                with self._lock:
                    if self._recording:
                        self._rec_frames.append(bytes(indata))

            chosen_sr = 16000
            try:
                stream = sd.RawInputStream(
                    samplerate=16000,
                    channels=1,
                    dtype="int16",
                    device=device_index,
                    callback=_cb,
                )
            except Exception as first_err:
                try:
                    info_idx = device_index if device_index is not None else int(sd.default.device[0])
                    dev_info = devices[info_idx] if 0 <= info_idx < len(devices) else sd.query_devices(device_index, "input")
                    native_sr = int(round(float(dev_info.get("default_samplerate") or 48000)))
                except Exception:
                    raise first_err
                if native_sr <= 0 or native_sr == 16000:
                    raise first_err
                logger.info(f"Mic does not support 16 kHz natively; capturing at {native_sr} Hz and resampling.", "VOICE")
                stream = sd.RawInputStream(
                    samplerate=native_sr,
                    channels=1,
                    dtype="int16",
                    device=device_index,
                    callback=_cb,
                )
                chosen_sr = native_sr

            stream.start()
            with self._lock:
                self._rec_stream = stream
                self._rec_samplerate = chosen_sr
            return True, "Recording started."
        except Exception as e:
            if stream is not None:
                try:
                    stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
            with self._lock:
                self._recording = False
                self._rec_stream = None
                self._rec_samplerate = 16000
            return False, f"Microphone error: {e}"

    def stop_and_transcribe(self, language: str = "auto") -> tuple[bool, str]:
        with self._lock:
            if not self._recording:
                return False, "Not recording."
            self._recording = False
            stream = self._rec_stream
            self._rec_stream = None
            rec_sr = self._rec_samplerate
            self._rec_samplerate = 16000
        try:
            if stream is not None:
                stream.stop()
                stream.close()
        except Exception:
            pass

        with self._lock:
            frames_copy = list(self._rec_frames)
            self._rec_frames.clear()
        if not frames_copy:
            return False, "No audio captured."

        raw_pcm = b"".join(frames_copy)
        if rec_sr != 16000:
            raw_pcm = self._resample_pcm16(raw_pcm, rec_sr, 16000)

        wav_bytes = io.BytesIO()
        with wave.open(wav_bytes, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(raw_pcm)
        return self.transcribe_audio_bytes(wav_bytes.getvalue(), suffix=".wav", language=language)

    def transcribe_audio_bytes(self, audio_bytes: bytes, suffix: str = ".wav", language: str = "auto") -> tuple[bool, str]:
        """Transcribe uploaded or recorded audio via CPU INT8 faster-whisper (never retains raw audio)."""
        if not audio_bytes:
            return False, "Empty audio payload."
        if lifecycle_manager.is_shutting_down:
            return False, "ARIA is shutting down."

        prefs = db.get_all_prefs()
        model_size = str(prefs.get("voice_whisper_model", "base"))
        lang_pref = language if language != "auto" else str(prefs.get("voice_language", "auto"))
        lang_arg = None if lang_pref in ("auto", "", "hinglish") else lang_pref

        tmp_path = None
        try:
            with lifecycle_manager.dependency_lease("voice", owner="stt"):
                with tempfile.NamedTemporaryFile(dir=TEMP_DIR, suffix=suffix, delete=False) as tf:
                    tf.write(audio_bytes)
                    tmp_path = Path(tf.name)

                with self._lock:
                    if self._whisper_model is None or self._whisper_model_name != model_size:
                        from faster_whisper import WhisperModel
                        if not any(VOICE_MODELS_DIR.glob("models--*")):
                            return (
                                False,
                                "Local Whisper speech pack is not installed yet. Install 'Local Speech Recognition' in Settings -> Voice & Audio Packs.",
                            )
                        logger.info(f"Loading faster-whisper '{model_size}' (CPU int8)", "VOICE")
                        self._whisper_model = WhisperModel(
                            model_size,
                            device="cpu",
                            compute_type="int8",
                            download_root=str(VOICE_MODELS_DIR),
                            local_files_only=True,
                        )
                        self._whisper_model_name = model_size
                    self._last_stt_use = time.time()
                    model = self._whisper_model

                segments, info = model.transcribe(
                    str(tmp_path),
                    beam_size=3,
                    language=lang_arg,
                    vad_filter=True,
                )
                text = " ".join(seg.text.strip() for seg in segments).strip()
                self._last_stt_use = time.time()
                if not text:
                    return False, "No speech detected in audio."
                return True, text
        except Exception as e:
            return False, f"Transcription failed: {e}"
        finally:
            if tmp_path and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    # ── Interruptible Local Text-to-Speech (Piper + Windows SAPI Fallback) ────

    def speak(self, text: str, rate: float | None = None) -> None:
        if lifecycle_manager.is_shutting_down:
            return
        clean = self._clean_for_speech(text)
        if not clean:
            return
        chunks = self._split_speech_chunks(clean, max_chunk_chars=550)
        if not chunks:
            return
        prefs = db.get_all_prefs()
        try:
            raw_rate = prefs.get("voice_rate", 1.0) if rate is None else rate
            eff_rate = float(raw_rate)
            if not math.isfinite(eff_rate):
                eff_rate = 1.0
        except Exception:
            eff_rate = 1.0
        eff_rate = max(0.5, min(2.0, eff_rate))

        with self._tts_lock:
            self._speak_gen += 1
            my_gen = self._speak_gen
            self._stop_speaking_unlocked()

            def _worker() -> None:
                self._is_speaking = True
                try:
                    if lifecycle_manager.is_shutting_down or self._speak_gen != my_gen:
                        return
                    with lifecycle_manager.dependency_lease("voice", owner="tts"):
                        piper_models = list(VOICE_MODELS_DIR.glob("*.onnx"))
                        for chunk in chunks:
                            if not self._is_speaking or self._speak_gen != my_gen or lifecycle_manager.is_shutting_down:
                                break
                            spoke_ok = False
                            if piper_models:
                                try:
                                    spoke_ok = bool(self._speak_piper(chunk, piper_models[0], eff_rate, gen=my_gen))
                                except Exception as pe:
                                    logger.warning(f"Piper TTS failed, falling back to Windows SAPI: {pe}", "VOICE")
                                    spoke_ok = False
                            if not spoke_ok and self._is_speaking and self._speak_gen == my_gen and not lifecycle_manager.is_shutting_down:
                                self._speak_sapi(chunk, eff_rate, gen=my_gen)
                except Exception as e:
                    logger.warning(f"Speech synthesis error: {e}", "VOICE")
                finally:
                    if self._speak_gen == my_gen:
                        self._is_speaking = False

            th = threading.Thread(target=_worker, daemon=True, name="ARIA-Voice-TTS")
            self._speak_thread = th
            lifecycle_manager.register_thread(
                f"voice-tts:{id(self)}",
                th,
                stop_fn=self.stop_speaking,
                join_timeout=0.8,
            )
            th.start()

    def _stop_speaking_unlocked(self) -> None:
        self._is_speaking = False
        try:
            import sounddevice as sd
            sd.stop()
        except Exception:
            pass
        proc = self._tts_proc
        if proc is not None:
            try:
                lifecycle_manager.stop_process(proc.pid, wait_s=1.0, respect_lease=False)
            except Exception:
                try:
                    proc.terminate()
                    proc.wait(timeout=0.6)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            try:
                lifecycle_manager.unregister_process(proc)
            except Exception:
                pass
            self._tts_proc = None
        th = self._speak_thread
        if th is not None and th.is_alive() and th is not threading.current_thread():
            try:
                th.join(timeout=0.8)
            except Exception:
                pass

    def stop_speaking(self) -> None:
        with self._tts_lock:
            self._speak_gen += 1
            self._stop_speaking_unlocked()

    def _speak_piper(self, text: str, onnx_path: Path, rate: float, *, gen: int | None = None) -> bool:
        import numpy as np
        import sounddevice as sd

        if lifecycle_manager.is_shutting_down or (gen is not None and self._speak_gen != gen):
            return False

        length_scale = round(max(0.5, min(2.0, 1.0 / max(rate, 0.5))), 2)
        is_frozen = bool(getattr(sys, "frozen", False))

        # Prefer in-process PiperVoice API (works safely inside frozen PyInstaller builds and avoids relaunching ARIA.exe).
        try:
            from piper.config import SynthesisConfig
            from piper.voice import PiperVoice

            voice = PiperVoice.load(str(onnx_path))
            syn_cfg = SynthesisConfig(length_scale=length_scale)
            chunks_audio: list[np.ndarray] = []
            sr = int(getattr(getattr(voice, "config", None), "sample_rate", 22050) or 22050)
            for audio_chunk in voice.synthesize(text, syn_config=syn_cfg):
                if not self._is_speaking or (gen is not None and self._speak_gen != gen):
                    return False
                sr = int(getattr(audio_chunk, "sample_rate", sr) or sr)
                raw_bytes = getattr(audio_chunk, "audio_int16_bytes", None)
                if raw_bytes:
                    chunks_audio.append(np.frombuffer(raw_bytes, dtype=np.int16))
            if chunks_audio and self._is_speaking and (gen is None or self._speak_gen == gen):
                arr = np.concatenate(chunks_audio)
                sd.play(arr, sr)
                sd.wait()
                return True
            return False
        except ImportError:
            pass
        except TypeError:
            # Compatibility with older piper-tts API lacking SynthesisConfig
            try:
                from piper.voice import PiperVoice

                voice = PiperVoice.load(str(onnx_path))
                buf = io.BytesIO()
                with wave.open(buf, "wb") as wf:
                    voice.synthesize(text, wf, length_scale=length_scale)
                buf.seek(0)
                if buf.getbuffer().nbytes > 44 and self._is_speaking and (gen is None or self._speak_gen == gen):
                    with wave.open(buf, "rb") as wf:
                        sr = wf.getframerate()
                        raw = wf.readframes(wf.getnframes())
                    sd.play(np.frombuffer(raw, dtype=np.int16), sr)
                    sd.wait()
                    return True
                return False
            except Exception as inner_e:
                logger.warning(f"In-process Piper synthesis fallback error: {inner_e}", "VOICE")
        except Exception as inproc_e:
            logger.warning(f"In-process Piper synthesis failed: {inproc_e}", "VOICE")

        # Subprocess fallback: NEVER call `sys.executable -m piper` when frozen (it relaunches ARIA.exe).
        piper_exe: str | None = None
        if is_frozen:
            bundled = Path(sys.executable).resolve().parent / "piper.exe"
            if bundled.is_file():
                piper_exe = str(bundled)
            else:
                piper_exe = shutil.which("piper")
            if not piper_exe:
                logger.warning("Piper voice model found, but no in-process Piper runtime or piper.exe is bundled; using Windows SAPI.", "VOICE")
                return False
            cmd = [piper_exe, "--model", str(onnx_path), "--length_scale", str(length_scale)]
        else:
            cmd = [sys.executable, "-m", "piper", "--model", str(onnx_path), "--length_scale", str(length_scale)]

        with tempfile.NamedTemporaryFile(dir=TEMP_DIR, suffix=".wav", delete=False) as tf:
            wav_path = Path(tf.name)
        try:
            cmd.extend(["--output_file", str(wav_path)])
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=flags,
            )
            self._tts_proc = proc
            lifecycle_manager.register_process(proc, "piper-tts", category="voice", dependency_key="voice")
            try:
                proc.communicate(input=text, timeout=30)
            except subprocess.TimeoutExpired:
                logger.warning("Piper TTS subprocess timed out; killing process.", "VOICE")
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
                return False
            finally:
                lifecycle_manager.unregister_process(proc)
                self._tts_proc = None
            if proc.returncode != 0 or not self._is_speaking or (gen is not None and self._speak_gen != gen):
                return False
            if wav_path.exists() and wav_path.stat().st_size > 44:
                with wave.open(str(wav_path), "rb") as wf:
                    sr = wf.getframerate()
                    raw = wf.readframes(wf.getnframes())
                arr = np.frombuffer(raw, dtype=np.int16)
                sd.play(arr, sr)
                sd.wait()
                return True
            return False
        finally:
            wav_path.unlink(missing_ok=True)

    def _speak_sapi(self, text: str, rate: float, *, gen: int | None = None) -> None:
        try:
            import pythoncom
            import win32com.client
            pythoncom.CoInitialize()
            try:
                speaker = win32com.client.Dispatch("SAPI.SpVoice")
                speaker.Rate = max(-8, min(8, int((rate - 1.0) * 6)))
                speaker.Speak(text, 1)  # SVSFlagsAsync
                while self._is_speaking and (gen is None or self._speak_gen == gen):
                    if speaker.WaitUntilDone(150):
                        break
                if not self._is_speaking or (gen is not None and self._speak_gen != gen):
                    speaker.Speak("", 2)  # SVSFPurgeBeforeSpeak
            finally:
                pythoncom.CoUninitialize()
        except Exception as e:
            logger.warning(f"Windows SAPI TTS fallback failed: {e}", "VOICE")

    @staticmethod
    def _clean_for_speech(text: str) -> str:
        s = str(text or "")
        s = re.sub(r"```[\s\S]*?```", " Code block generated. ", s)
        s = re.sub(r"\[([^\]]+)\]\(https?://[^)]+\)", r"\1", s)
        s = re.sub(r"https?://\S+", "", s)
        # Verbalize common LaTeX constructs before stripping symbols so TTS does not read "backslash frac".
        s = re.sub(r"\\(?:left|right|big|Big|bigg|Bigg)\b", " ", s)
        s = re.sub(r"\\(?:text|mathrm|mathbf|mathit|operatorname)\s*\{([^{}]*)\}", r" \1 ", s)
        for _ in range(3):
            s_new = re.sub(r"\\d?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}", r" \1 over \2 ", s)
            s_new = re.sub(r"\\sqrt\s*\{([^{}]*)\}", r" square root of \1 ", s_new)
            if s_new == s:
                break
            s = s_new
        latex_words = (
            (r"\\times\b|\\cdot\b", " times "),
            (r"\\div\b", " divided by "),
            (r"\\pm\b", " plus or minus "),
            (r"\\mp\b", " minus or plus "),
            (r"\\approx\b", " approximately "),
            (r"\\neq\b|\\ne\b", " not equal to "),
            (r"\\leq\b|\\le\b", " less than or equal to "),
            (r"\\geq\b|\\ge\b", " greater than or equal to "),
            (r"\\infty\b", " infinity "),
            (r"\\sum\b", " sum "),
            (r"\\int\b", " integral "),
            (r"\\partial\b", " partial "),
            (r"\\alpha\b", " alpha "),
            (r"\\beta\b", " beta "),
            (r"\\gamma\b", " gamma "),
            (r"\\delta\b", " delta "),
            (r"\\Delta\b", " delta "),
            (r"\\theta\b", " theta "),
            (r"\\lambda\b", " lambda "),
            (r"\\omega\b", " omega "),
            (r"\\sigma\b", " sigma "),
            (r"\\pi\b", " pi "),
            (r"\\rightarrow\b|\\to\b", " to "),
        )
        for pat, repl in latex_words:
            s = re.sub(pat, repl, s)
        s = re.sub(r"\$\$|\\\[|\\\]|\\\(|\\\)|\$", " ", s)
        s = re.sub(r"\\[a-zA-Z]+", " ", s)
        s = re.sub(r"[`*_#>|\[\]{}\\]", " ", s)
        s = re.sub(r"[\U00010000-\U0010ffff\u2600-\u27bf\ufe0f]", " ", s)
        s = re.sub(r"\s+", " ", s).strip()
        if len(s) <= 4000:
            return s
        clipped = s[:4000]
        last_sent = max(clipped.rfind(". "), clipped.rfind("! "), clipped.rfind("? "))
        if last_sent >= 1200:
            return clipped[: last_sent + 1].strip()
        last_ws = clipped.rfind(" ")
        if last_ws > 0:
            return clipped[:last_ws].rstrip(" ,;:-")
        return clipped

    @staticmethod
    def _split_speech_chunks(text: str, max_chunk_chars: int = 550) -> list[str]:
        clean = str(text or "").strip()
        if not clean:
            return []
        if len(clean) <= max_chunk_chars:
            return [clean]
        chunks: list[str] = []
        remaining = clean
        while remaining:
            if len(remaining) <= max_chunk_chars:
                chunks.append(remaining.strip())
                break
            window = remaining[:max_chunk_chars]
            cut = max(window.rfind(". "), window.rfind("! "), window.rfind("? "))
            if cut >= max_chunk_chars // 3:
                chunks.append(remaining[: cut + 1].strip())
                remaining = remaining[cut + 1 :].strip()
                continue
            ws = window.rfind(" ")
            if ws > 0:
                chunks.append(remaining[:ws].strip())
                remaining = remaining[ws:].strip()
            else:
                chunks.append(window.strip())
                remaining = remaining[max_chunk_chars:].strip()
        return [c for c in chunks if c]


voice_manager = VoiceManager()
