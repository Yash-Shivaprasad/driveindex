"""Tests for the Gemini client against a local fake server (no network, no real key)."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from driveindex import gemini
from driveindex.gemini import GeminiAuthError, GeminiClient, load_api_key, save_api_key

# Responses keyed by a substring of the request path.
RESPONSES: dict[str, tuple[int, dict]] = {}


class _Handler(BaseHTTPRequestHandler):
    def _reply(self) -> None:
        for key, (status, body) in RESPONSES.items():
            if key in self.path:
                self._send(status, body)
                return
        self._send(404, {"error": {"message": "not found"}})

    def _send(self, status: int, body: dict) -> None:
        raw = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        self._reply()

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        self._reply()

    def log_message(self, *args) -> None:  # silence test output
        pass


class GeminiClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = HTTPServer(("127.0.0.1", 0), _Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}/v1beta"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()

    def setUp(self) -> None:
        RESPONSES.clear()
        self.patch = mock.patch.object(gemini, "API_BASE", self.base)
        self.patch.start()
        self.client = GeminiClient("test-key", timeout=5)

    def tearDown(self) -> None:
        self.patch.stop()

    def test_check_key_ok(self) -> None:
        RESPONSES["/models/m1"] = (200, {"name": "models/m1"})
        self.assertEqual(self.client.check_key("m1")[0], "ok")

    def test_check_key_rejected(self) -> None:
        RESPONSES["/models/m1"] = (400, {"error": {"message": "API key not valid.", "status": "INVALID_ARGUMENT"}})
        state, message = self.client.check_key("m1")
        self.assertEqual(state, "bad_key")
        self.assertIn("API key not valid", message)

    def test_check_key_bad_model(self) -> None:
        RESPONSES["/models/nope"] = (404, {"error": {"message": "no such model"}})
        self.assertEqual(self.client.check_key("nope")[0], "bad_model")

    def test_generate_returns_text(self) -> None:
        RESPONSES["generateContent"] = (
            200,
            {"candidates": [{"content": {"parts": [{"text": "A tax form."}]}}]},
        )
        self.assertEqual(self.client.generate(model="m1", prompt="hi"), "A tax form.")

    def test_generate_with_image_sends_inline_data(self) -> None:
        RESPONSES["generateContent"] = (
            200,
            {"candidates": [{"content": {"parts": [{"text": "A dog."}]}}]},
        )
        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "a.jpg"
            img.write_bytes(b"\xff\xd8fake")
            self.assertEqual(
                self.client.generate(model="m1", prompt="describe", images=[img]), "A dog."
            )

    def test_unsupported_image_type_falls_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gif = Path(tmp) / "a.gif"
            gif.write_bytes(b"GIF89a")
            self.assertIsNone(self.client.generate(model="m1", prompt="d", images=[gif]))

    def test_rejected_key_raises_auth_error(self) -> None:
        RESPONSES["generateContent"] = (403, {"error": {"message": "permission denied"}})
        with self.assertRaises(GeminiAuthError):
            self.client.generate(model="m1", prompt="hi")

    def test_rate_limit_returns_none(self) -> None:
        RESPONSES["generateContent"] = (429, {"error": {"message": "quota"}})
        self.assertIsNone(self.client.generate(model="m1", prompt="hi"))

    def test_key_file_round_trip_is_private(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "sub" / "gemini_api_key"
            save_api_key(key_file, "abc123")
            self.assertEqual(key_file.stat().st_mode & 0o777, 0o600)
            with mock.patch.dict("os.environ", {}, clear=False):
                self.assertEqual(load_api_key(key_file), "abc123")


if __name__ == "__main__":
    unittest.main()
