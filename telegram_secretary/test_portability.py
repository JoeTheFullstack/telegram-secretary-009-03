"""Portable-path and Ollama-unload regression tests; no real service is contacted."""
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
import supervisor


def test_unload_models():
    calls = []

    class Response:
        status = 200
        def __init__(self, body):
            self.body = body
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self):
            return self.body

    def fake_urlopen(request, timeout=0):
        url = request.full_url
        calls.append(url)
        if url.endswith('/api/ps'):
            return Response(json.dumps({"models": [
                {"name": "hermes-gpu8k:latest"},
                {"name": "qwen2.5:1.5b"},
            ]}).encode())
        payload = json.loads(request.data.decode())
        assert payload['keep_alive'] == 0
        return Response(b'{"done":true}')

    with patch('urllib.request.urlopen', side_effect=fake_urlopen):
        ok, message = supervisor.unload_ollama_models()
    assert ok, message
    assert 'hermes-gpu8k:latest' in message and 'qwen2.5:1.5b' in message
    assert len(calls) == 3


def test_no_fixed_drive_path():
    for relative in (
        Path('assistant_sandbox/assistant.py'),
        Path('telegram_secretary/agent_local.py'),
        Path('telegram_secretary/panel.py'),
        Path('telegram_secretary/supervisor.py'),
    ):
        text = (PROJECT_ROOT / relative).read_text(encoding='utf-8')
        assert 'E:\\sherkat' not in text, f'fixed drive path remains in {relative}'


if __name__ == '__main__':
    test_unload_models()
    test_no_fixed_drive_path()
    print('PASS: Ollama model unload API and portable source paths')
