"""
Test Suite — Local AI Engine (Ollama)
Tests Ollama connectivity, model availability, and structured JSON generation.
"""

import unittest
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))
from models.ollama_client import OllamaClient
from models.router import ModelRouter


class TestLocalAIEngine(unittest.TestCase):

    def setUp(self):
        self.router = ModelRouter()

    def test_01_ollama_online(self):
        """Verify Ollama local server is online."""
        is_online = self.router.is_online()
        self.assertTrue(is_online, "Ollama local service is not responding on http://127.0.0.1:11434")

    def test_02_model_discovery(self):
        """Verify models are discovered from local Ollama tags."""
        models = self.router.get_installed_models()
        self.assertIsInstance(models, list)
        self.assertGreater(len(models), 0, "No models discovered in local Ollama instance")
        print(f"\n[TEST] Discovered local Ollama models: {models}")

    def test_03_text_generation(self):
        """Verify local model responds with text."""
        res = self.router.generate("Say 'ARIA is operational' in exactly 3 words.", "You are a concise AI.")
        self.assertTrue(res.success, f"Generation failed: {res.error}")
        self.assertGreater(len(res.text.strip()), 0)
        print(f"\n[TEST] Model text response: {res.text.strip()[:80]}")

    def test_04_structured_json_generation(self):
        """Verify model produces valid structured JSON via constrained grammar."""
        prompt = "Produce a JSON object with keys 'status' (string 'online'), 'agent' (string 'ARIA'), and 'code' (number 200)."
        res = self.router.generate_json(prompt)
        self.assertTrue(res.success, f"JSON generation failed: {res.error}")
        
        # Parse and verify fields
        data = json.loads(res.text.strip())
        self.assertIsInstance(data, dict)
        self.assertIn("status", data)
        self.assertIn("agent", data)
        print(f"\n[TEST] Structured JSON parsed successfully: {data}")

    def test_05_malformed_json_resilience(self):
        """Verify interpreter parser repairs malformed or fenced JSON strings."""
        from core.interpreter import TaskInterpreterPlanner
        brain = TaskInterpreterPlanner(self.router)

        # Fenced markdown JSON
        fenced = "```json\n{\"thought\": \"thinking\", \"tool_name\": \"system_info\", \"tool_params\": {\"info_type\": \"all\"}}\n```"
        dec = brain._parse_react_response(fenced)
        self.assertEqual(dec.tool_name, "system_info")
        self.assertEqual(dec.tool_params.get("info_type"), "all")

        # Trailing comma JSON
        trailing = "{\"thought\": \"thinking\", \"final_answer\": \"Done!\",}"
        dec2 = brain._parse_react_response(trailing)
        self.assertTrue(dec2.is_final_answer)
        self.assertEqual(dec2.final_answer, "Done!")

        # Conversational text fallback
        conversational = "I have reviewed your system status and everything is running normally."
        dec3 = brain._parse_react_response(conversational)
        self.assertTrue(dec3.is_final_answer)
        self.assertIn("running normally", dec3.final_answer)


if __name__ == "__main__":
    unittest.main()
