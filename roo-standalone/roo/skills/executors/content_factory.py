"""Answer wishes about articles and founders' websites with the way to MLAI Chat."""
from __future__ import annotations

from ...moved_to_chat import ARTICLES, WEBSITE
from ..contracts import SkillExecutorInterface, SkillRequest


class ContentFactoryExecutor(SkillExecutorInterface):
    async def execute(self, request: SkillRequest) -> str:
        return WEBSITE if request.params.get("action") == "website" else ARTICLES
