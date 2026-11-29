"""Local AI Runtime, Hardware Telemetry, Inference Profiles & SQLite Memory Tests."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config import DEFAULT_MODEL, PERFORMANCE_PROFILES
from core.hardware import hardware_monitor
from memory.database import db
from models.inference_manager import InferenceManager
from models.ollama_client import OllamaClient


class TestLocalAIRuntime(unittest.TestCase):
    def test_hardware_capabilities_and_live_metrics(self) -> None:
        hw = hardware_monitor.get_static_capabilities()
        live = hardware_monitor.get_live_metrics(gpu_poll_interval_s=3.0)
        storage = hardware_monitor.get_storage_breakdown()
        self.assertIn("Windows", hw.get("os", ""))
        self.assertGreater(hw.get("ram_total_gb", 0), 4.0)
        self.assertIn("ram_free_gb", live)
        self.assertIn("gpu", live)
        self.assertGreater(storage.get("ollama_models_gb", 0), 0.0)

    def test_performance_profiles_disable_blocking_think_by_default(self) -> None:
        self.assertFalse(PERFORMANCE_PROFILES["eco"]["think"])
        self.assertFalse(PERFORMANCE_PROFILES["balanced"]["think"])
        self.assertFalse(PERFORMANCE_PROFILES["balanced"]["complex_think"])

    def test_inference_manager_status_and_selection(self) -> None:
        im = InferenceManager()
        try:
            self.assertEqual(im.select_runtime_model(PERFORMANCE_PROFILES["eco"]), "qwen3.5:2b")
            self.assertEqual(im.select_runtime_model(PERFORMANCE_PROFILES["balanced"]), DEFAULT_MODEL)
        finally:
            im.shutdown()

    def test_sqlite_fts5_memory_crud_isolated(self) -> None:
        mid = db.add_memory("unit_test_framework", "Prefer pure C99 for embedded firmware", category="fact", source="test")
        try:
            hits = db.search_relevant_context("What language do I prefer for embedded firmware?")
            self.assertTrue(any(h["id"] == mid for h in hits))
            self.assertTrue(db.update_memory(mid, "unit_test_framework", "Prefer Rust or C99 for firmware", category="fact"))
            hits2 = db.search_relevant_context("Rust firmware")
            self.assertTrue(any(h["id"] == mid for h in hits2))
        finally:
            self.assertTrue(db.delete_memory(mid))

    def test_live_ollama_json_and_unload(self) -> None:
        if not OllamaClient.is_service_online():
            self.skipTest("Ollama daemon offline")
        models = [m["name"] for m in OllamaClient.get_installed_models()]
        self.assertIn(DEFAULT_MODEL, models)
        c = OllamaClient("ollama", DEFAULT_MODEL)
        c.initialize()
        try:
            resp = c.generate_json('Return JSON {"status":"ok"}', "Strict JSON.", max_tokens=60, think=False)
            self.assertTrue(resp.success, resp.error)
            data = json.loads(resp.text)
            self.assertEqual(data.get("status"), "ok")
        finally:
            c.close()
            OllamaClient.unload_model(DEFAULT_MODEL)


if __name__ == "__main__":
    unittest.main()
