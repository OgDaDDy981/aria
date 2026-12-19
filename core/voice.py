"""
ARIA — Lightweight On-Demand Local Voice Assistant (v5.0)
- STT: faster-whisper (CPU INT8, unloaded when inactive — zero GPU VRAM)
- TTS: Piper TTS (piper-tts) with automatic Windows SAPI fallback (zero required downloads)
- Push-to-talk by default; optional explicit wake-word support; zero continuous capture when inactive.
"""

from __future__ import annotations

import io
import os
import subprocess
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
        self._whisper_model = None
        self._whisper_model_name = ""
        self._last_stt_use: float = 0.0
        self._tts_proc: Optional[subprocess.Popen] = None
        self._speak_thread: Optional[threading.Thread] = None
        self._is_speaking = False
        self._recording = False
        self._rec_frames: list[bytes] = []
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
            "wake_word_enabled": bool(prefs.get("voice_wake_word", False)),
            "is_speaking": self._is_speaking,
            "is_recording": self._recording,
            "microphones": self.list_microphones(),
        }

    # ── Push-to-Talk Recording & Transcription (CPU INT8) ─────────────────────

    def start_recording(self, device_index: int | None = None) -> tuple[bool, str]:
        if self._recording:
            return True, "Already recording."
        try:
            import sounddevice as sd
            self._rec_frames = []
            self._recording = True

            def _cb(indata, frames, time_info, status):
                if self._recording:
                    self._rec_frames.append(bytes(indata))

            self._rec_stream = sd.RawInputStream(
                samplerate=16000,
                channels=1,
                dtype="int16",
                device=device_index,
                callback=_cb,
            )
            self._rec_stream.start()
            return True, "Recording started."
        except Exception as e:
            self._recording = False
            return False, f"Microphone error: {e}"

    def stop_and_transcribe(self, language: str = "auto") -> tuple[bool, str]:
        if not self._recording:
            return False, "Not recording."
        self._recording = False
        try:
            if self._rec_stream is not None:
                self._rec_stream.stop()
                self._rec_stream.close()
                self._rec_stream = None
        except Exception:
            pass

        if not self._rec_frames:
            return False, "No audio captured."

        wav_bytes = io.BytesIO()
        with wave.open(wav_bytes, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"".join(self._rec_frames))
        self._rec_frames.clear()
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
        self.stop_speaking()
        prefs = db.get_all_prefs()
        eff_rate = float(rate or prefs.get("voice_rate", 1.0))

        def _worker() -> None:
            self._is_speaking = True
            try:
                with lifecycle_manager.dependency_lease("voice", owner="tts"):
                    piper_models = list(VOICE_MODELS_DIR.glob("*.onnx"))
                    if piper_models:
                        self._speak_piper(clean, piper_models[0], eff_rate)
                    else:
                        self._speak_sapi(clean, eff_rate)
            except Exception as e:
                logger.warning(f"Speech synthesis error: {e}", "VOICE")
            finally:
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

    def stop_speaking(self) -> None:
        self._is_speaking = False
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
                th.join(timeout=0.6)
            except Exception:
                pass

    def _speak_piper(self, text: str, onnx_path: Path, rate: float) -> None:
        import sys
        import sounddevice as sd
        import numpy as np

        with tempfile.NamedTemporaryFile(dir=TEMP_DIR, suffix=".wav", delete=False) as tf:
            wav_path = Path(tf.name)
        try:
            length_scale = round(max(0.5, min(2.0, 1.0 / max(rate, 0.5))), 2)
            cmd = [
                sys.executable, "-m", "piper",
                "--model", str(onnx_path),
                "--length_scale", str(length_scale),
                "--output_file", str(wav_path),
            ]
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
                creationflags=flags,
            )
            self._tts_proc = proc
            lifecycle_manager.register_process(proc, "piper-tts", category="voice", dependency_key="voice")
            try:
                proc.communicate(input=text, timeout=30)
            finally:
                lifecycle_manager.unregister_process(proc)
                self._tts_proc = None
            if wav_path.exists() and wav_path.stat().st_size > 44:
                with wave.open(str(wav_path), "rb") as wf:
                    sr = wf.getframerate()
                    raw = wf.readframes(wf.getnframes())
                arr = np.frombuffer(raw, dtype=np.int16)
                sd.play(arr, sr)
                sd.wait()
        finally:
            wav_path.unlink(missing_ok=True)

    def _speak_sapi(self, text: str, rate: float) -> None:
        try:
            import pythoncom
            import win32com.client
            pythoncom.CoInitialize()
            try:
                speaker = win32com.client.Dispatch("SAPI.SpVoice")
                speaker.Rate = max(-8, min(8, int((rate - 1.0) * 6)))
                speaker.Speak(text, 1)  # SVSFlagsAsync
                while self._is_speaking:
                    if speaker.WaitUntilDone(150):
                        break
                if not self._is_speaking:
                    speaker.Speak("", 2)  # SVSFPurgeBeforeSpeak
            finally:
                pythoncom.CoUninitialize()
        except Exception as e:
            logger.warning(f"Windows SAPI TTS fallback failed: {e}", "VOICE")

    @staticmethod
    def _clean_for_speech(text: str) -> str:
        import re
        s = re.sub(r"```[\s\S]*?```", " Code block generated. ", text or "")
        s = re.sub(r"https?://\S+", "", s)
        s = re.sub(r"[`*_#>|\[\]]", " ", s)
        s = re.sub(r"\s+", " ", s).strip()
        return s[:600]


voice_manager = VoiceManager()
