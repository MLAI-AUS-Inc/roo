"""Narrow HTTP boundary: one public-only bank, never a caller-selected bank."""
from urllib.parse import quote

import httpx


class Hindsight:
    def __init__(self, url: str, bank: str, api_key: str = "", transport=None):
        self.client = httpx.AsyncClient(
            base_url=url.rstrip("/"), timeout=30, transport=transport,
            headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
        )
        self.bank = f"/v1/default/banks/{quote(bank, safe='')}"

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
