"""Connect users skill execution."""
from __future__ import annotations
from ..contracts import SkillRequest
from ..loader import Skill
from ...conversation_replies import enforce_destination_policy
from ...request_context import build_request_context
from .prompt import PromptExecutor


class ConnectUsersExecutor(PromptExecutor):
    async def execute(self, request: SkillRequest):
        skill, text, params, user_id = request.skill, request.text, request.params, request.user_id
        channel_id, thread_ts = request.channel_id, request.thread_ts
        thread_history, kwargs = request.thread_history, request.metadata
        result = await self._execute_connect_users(skill, text, params, user_id,
                                                    request_context=request.request_context)
        return result

    async def _execute_connect_users(
        self,
        skill: Skill,
        text: str,
        params: dict,
        user_id: str,
        *,
        request_context=None,
    ) -> str:
        """Execute the connect_users skill with vector search."""
        query = params.get("query", "")
        
        if not query:
            # Try to extract from the text directly
            query = text
        
        # Note: Vector search is disabled until API endpoint is implemented
        # For now, fall back to LLM-based execution
        request_context = request_context or build_request_context(requester_id=user_id)
        reply = await self._execute_with_llm(skill, text, params, user_id, request_context=request_context)
        # Without vector search nothing here is verified, so screen model referrals like the general path.
        return enforce_destination_policy(reply, text, request_context, getattr(skill, "exclusive_channels", None) or ())


