"""Managed runtime lifecycle and dedicated database wiring, without network access."""
import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from context_service.hindsight import Hindsight


def test_managed_runtime_uses_configured_database_and_closes(monkeypatch):
    calls = []
    runtimes = []
    class Runtime:
        def __init__(self, **kwargs):
            calls.append(kwargs)
            self.config = {}
            runtimes.append(self)
            self.url = 'http://127.0.0.1:12345'
        def close(self, **kwargs):
            calls.append(kwargs)
    monkeypatch.setitem(sys.modules, 'hindsight', SimpleNamespace(HindsightEmbedded=Runtime))
    monkeypatch.setenv('HINDSIGHT_API_DATABASE_URL', 'postgresql://test:test@localhost/test')
    original = httpx.AsyncClient
    def client(**kwargs):
        kwargs["transport"] = httpx.MockTransport(lambda request: httpx.Response(200, json={}))
        return original(**kwargs)
    monkeypatch.setattr('context_service.hindsight.httpx.AsyncClient', client)
    async def run():
        backend = await Hindsight.start_managed('mlai-public-context')
        await backend.close()
    asyncio.run(run())
    assert runtimes[0].config['HINDSIGHT_API_HOST'] == '127.0.0.1'
    assert calls == [{'profile': 'company-context', 'database_url': 'postgresql://test:test@localhost/test', 'ui': False}, {'stop_daemon': True}]


def test_managed_runtime_refuses_implicit_embedded_database(monkeypatch):
    monkeypatch.setitem(sys.modules, 'hindsight', SimpleNamespace(HindsightEmbedded=Mock()))
    monkeypatch.delenv('HINDSIGHT_API_DATABASE_URL', raising=False)
    with pytest.raises(RuntimeError, match='dedicated PostgreSQL'):
        asyncio.run(Hindsight.start_managed('bank'))
