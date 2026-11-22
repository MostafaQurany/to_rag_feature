import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from src.core.config import settings
from src.core.ollama_client import OllamaRequestError, OllamaServerError, ollama_post


def _serve(script: list[int]):
    calls: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            self.rfile.read(int(self.headers["Content-Length"]))
            calls.append(self.path)
            code = script.pop(0) if script else 200
            body = json.dumps({"ok": True} if code == 200 else {"error": "boom"}).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, calls


@pytest.mark.asyncio
async def test_retries_server_errors_then_succeeds(monkeypatch):
    server, calls = _serve([500, 503, 200])
    monkeypatch.setattr(settings, "ollama_base_url", f"http://127.0.0.1:{server.server_port}")
    try:
        assert await ollama_post("/api/chat", {"model": "m"}) == {"ok": True}
        assert len(calls) == 3
    finally:
        server.shutdown()


@pytest.mark.asyncio
async def test_gives_up_after_three_attempts(monkeypatch):
    server, calls = _serve([500, 500, 500, 500])
    monkeypatch.setattr(settings, "ollama_base_url", f"http://127.0.0.1:{server.server_port}")
    try:
        with pytest.raises(OllamaServerError):
            await ollama_post("/api/chat", {"model": "m"})
        assert len(calls) == 3
    finally:
        server.shutdown()


@pytest.mark.asyncio
async def test_client_errors_are_not_retried(monkeypatch):
    server, calls = _serve([404])
    monkeypatch.setattr(settings, "ollama_base_url", f"http://127.0.0.1:{server.server_port}")
    try:
        with pytest.raises(OllamaRequestError):
            await ollama_post("/api/chat", {"model": "missing"})
        assert len(calls) == 1
    finally:
        server.shutdown()
