"""Bounded controller-to-backend requests; no caller-selected API paths."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import re
from uuid import UUID

import httpx

from .config import WorkerConfig

REQUEST_SECONDS = 20

class BackendError(RuntimeError):
    def __init__(self, code="backend_unavailable", *, status=503):
        self.code, self.status = code, status
        super().__init__(code)


class CompletionUnknown(BackendError):
    """The completion may have committed; do not turn it into a failure."""

    def __init__(self):
        super().__init__("completion_unknown")


@dataclass(frozen=True)
class ClaimedTask:
    task_id: str
    lease_token: str = field(repr=False)
    lease_epoch: int
    instruction: str = field(repr=False)
    model: str
    tool_token: str = field(repr=False)
    model_token: str = field(repr=False)
    resource: str
    limits: dict = field(default_factory=dict)
    inputs: tuple = field(default=(), repr=False)

    @classmethod
    def parse(cls, data):
        try:
            task_id = str(UUID(data["task_id"]))
            lease = str(UUID(data["lease_token"]))
            epoch = data["lease_epoch"]
            instruction = data["instruction"]
            model = data["model"]
            tool_token, model_token = data["tool_token"], data["model_token"]
            limits = data.get("limits", {})
            inputs = data.get("inputs", [])
            capabilities = data.get("capabilities", {})
            resource = data["resource"]
            if (data["status"] != "running" or type(epoch) is not int or epoch < 1
                    or not isinstance(instruction, str) or not isinstance(resource, str)
                    or not re.fullmatch(r"slack:T[A-Z0-9]{1,29}:C[A-Z0-9]{1,29}", resource)
                    or tool_token == model_token
                    or not instruction.strip() or len(instruction.encode()) > 100_000
                    or not isinstance(model, str) or not 1 <= len(model) <= 200
                    or not isinstance(limits, dict) or not isinstance(inputs, list)
                    or not isinstance(capabilities, dict) or set(capabilities) - {"public_web"}
                    or capabilities.get("public_web", False) is not False
                    or len(json.dumps(inputs)) > 100_000
                    or any(not isinstance(token, str) or not 32 <= len(token) <= 8192
                           or any(char.isspace() for char in token) for token in (tool_token, model_token))):
                raise ValueError()
            return cls(task_id, lease, epoch, instruction, model, tool_token, model_token,
                       resource, limits, tuple(inputs))
        except (ValueError, TypeError, KeyError, AttributeError):
            raise BackendError("invalid_task_response", status=502) from None

    def lease(self):
        return {"lease_token": self.lease_token, "lease_epoch": self.lease_epoch}


class BackendClient:
    def __init__(self, config: WorkerConfig, client: httpx.AsyncClient):
        self.config, self.client = config, client
        self.base = config.backend_origin + "/api/v1/agent-runtime/internal"

    async def _post(self, suffix, payload):
        deadline = asyncio.timeout(REQUEST_SECONDS)
        try:
            async with deadline, self.client.stream(
                "POST", self.base + suffix, json=payload,
                headers={"Authorization": "Bearer " + self.config.worker_key, "Accept-Encoding": "identity"},
                follow_redirects=False, timeout=REQUEST_SECONDS,
            ) as response:
                if response.status_code not in {200, 201, 202}:
                    raise BackendError("backend_rejected", status=response.status_code)
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise BackendError("unexpected_encoding", status=502)
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > 1_048_576:
                        raise BackendError("backend_response_too_large", status=502)
                result = json.loads(body)
                if not isinstance(result, dict):
                    raise BackendError("invalid_backend_response", status=502)
                return result
        except (httpx.HTTPError, ValueError, TimeoutError, RecursionError):
            raise BackendError() from None
        except asyncio.CancelledError:
            # AnyIO 4.2 leaves its own cancellation counted on the task, so our
            # expired deadline surfaces as a bare cancellation, not TimeoutError.
            if not deadline.expired():
                raise
            raise BackendError() from None

    async def claim(self):
        data = await self._post("/tasks/claim/", {"worker_id": self.config.worker_id})
        if data == {"task": None}:
            return None
        task = ClaimedTask.parse(data.get("task"))
        if self.config.worker_key in {task.tool_token, task.model_token}:
            raise BackendError("invalid_task_credential", status=502)
        return task

    async def heartbeat(self, task):
        result = await self._post(f"/tasks/{task.task_id}/heartbeat/", task.lease())
        if result.get("status") != "running":
            raise BackendError("lease_lost", status=409)
        return result

    @staticmethod
    def completion_payload(task, *, result, artifacts):
        if artifacts:
            raise ValueError("Private reviews are text only")
        return {**task.lease(), "result": result, "artifacts": []}

    async def complete(self, task, *, result, artifacts):
        payload = self.completion_payload(task, result=result, artifacts=artifacts)
        return await self.post_completion(task.task_id, payload)

    async def post_completion(self, task_id, payload):
        task_id = str(UUID(task_id))
        if payload.get("artifacts", []) != []:
            raise ValueError("Private reviews are text only")
        uncertain = False
        for attempt in range(3):
            try:
                result = await self._post(f"/tasks/{task_id}/complete/", payload)
                if result.get("task_id") != task_id or result.get("status") != "completed":
                    raise CompletionUnknown()
                return result
            except BackendError as exc:
                if exc.status >= 500 or exc.status in {408, 429}:
                    uncertain = True
                    if attempt < 2:
                        await asyncio.sleep(0.5 * (attempt + 1))
                        continue
                if uncertain:
                    raise CompletionUnknown() from None
                raise


    async def fail(self, task, *, error_code, retryable=False, details=None):
        return await self._post(f"/tasks/{task.task_id}/fail/", {
            **task.lease(), "error_code": error_code, "retryable": retryable,
            **({"details": details} if details else {}),
        })
