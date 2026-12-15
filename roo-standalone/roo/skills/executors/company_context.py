"""Read-only company lookup with context-aware reference resolution by the router."""
from .prompt import PromptExecutor
from ..contracts import SkillRequest
from ...company_context import grounded_response
from ...config import get_settings
from ...conversation_replies import enforce_destination_policy


class CompanyContextExecutor(PromptExecutor):
    async def execute(self, request: SkillRequest):
        return await self._execute_company_context_lookup(
            request.skill, request.text, request.params, request.user_id,
            request_context=request.request_context,
        )

    async def _execute_company_context_lookup(self, skill, text, params, user_id, *, request_context=None):
        query = params.get('query')
        if not isinstance(query, str) or not query.strip() or len(query) > 4000:
            return 'Which company question would you like me to look up?'
        response = await grounded_response(
            query.strip(), settings=get_settings(), model=self.complete,
            request_context=request_context,
        )
        return enforce_destination_policy(
            response, text, request_context,
            [channel for channel in skill.exclusive_channels or ()],
        ) if request_context is not None else response
