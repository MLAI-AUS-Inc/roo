"""Narrow HTTP boundary: one public-only bank, never a caller-selected bank."""
from urllib.parse import quote
import asyncio
import os

import httpx


class Hindsight:
    def __init__(self, url: str, bank: str, api_key: str = "", transport=None):
        self.client = httpx.AsyncClient(
            base_url=url.rstrip("/"), timeout=30, transport=transport,
            headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
        )
        self.bank = f"/v1/default/banks/{quote(bank, safe='')}"

    @classmethod
    async def start_managed(cls, bank: str):
        """Start the bundled local daemon against the configured persistent database."""
        from hindsight import HindsightEmbedded
        database_url = os.environ.get("HINDSIGHT_API_DATABASE_URL", "")
        if not database_url.startswith(("postgresql://", "postgres://")):
            raise RuntimeError("HINDSIGHT_API_DATABASE_URL must point to the dedicated PostgreSQL database")
        runtime = HindsightEmbedded(profile="company-context", database_url=database_url, ui=False)
        # The embedded daemon otherwise binds all container interfaces. The
        # manager accepts HINDSIGHT_API_* settings in this configuration map.
        runtime.config["HINDSIGHT_API_HOST"] = "127.0.0.1"
        instance = None
        try:
            url = await asyncio.to_thread(lambda: runtime.url)
            if not url.startswith("http://127.0.0.1:"):
                raise RuntimeError("Hindsight must bind to localhost")
            instance = cls(url, bank)
            instance.runtime = runtime
            response = await instance.client.put(instance.bank, json={"name": "MLAI Public Company Context"})
            response.raise_for_status()
            return instance
        except BaseException:
            if instance is not None:
                await instance.client.aclose()
            await asyncio.to_thread(runtime.close, stop_daemon=True)
            raise

    async def request(self, method, path, **kwargs):
        response = await self.client.request(method, self.bank + path, **kwargs)
        response.raise_for_status()
        return response.json()

    async def retain(self, document):
        return await self.request("POST", "/memories", json={
            "async": True, "operation_id": document["operation_id"],
            "items": [{"content": document["content"], "document_id": document["id"],
                       "context": "Admin-approved public MLAI company knowledge",
                       "metadata": {"title": document["title"]},
                       "tags": [f"source:{document['id']}"]}],
        })

    async def operation(self, operation_id):
        return await self.request("GET", f"/operations/{quote(operation_id, safe='')}")

    async def document(self, document_id):
        return await self.request("GET", f"/documents/{quote(document_id, safe='')}")

    async def preview(self, content):
        return await self.request("POST", "/memories/dry-run-extract", json={
            "content": content, "context": "Admin-approved public MLAI company knowledge",
        })

    async def memories(self, document_id):
        return await self.request("GET", "/memories/list", params={"document_id": document_id, "limit": 100})

    async def bank_memories(self):
        return await self.request("GET", "/memories/list", params={"limit": 1000})

    async def bank_graph(self):
        return await self.request("GET", "/graph", params={"limit": 1000})

    async def operations(self, offset=0, limit=100, status=None):
        params = {"offset": offset, "limit": limit}
        if status:
            params['status'] = status
        return await self.request("GET", "/operations", params=params)

    async def graph(self, document_id):
        return await self.request("GET", "/graph", params={"document_id": document_id, "limit": 100})

    async def delete(self, document_id):
        try:
            return await self.request("DELETE", f"/documents/{quote(document_id, safe='')}")
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 404:
                raise

    async def recall(self, query, document_ids):
        return await self.request("POST", "/memories/recall", json={
            "query": query, "types": ["world", "experience"], "budget": "low",
            "max_tokens": 3000, "tags": [f"source:{value}" for value in document_ids],
            "tags_match": "any_strict",
        })

    async def close(self):
        await self.client.aclose()
        if hasattr(self, "runtime"):
            await asyncio.to_thread(self.runtime.close, stop_daemon=True)
