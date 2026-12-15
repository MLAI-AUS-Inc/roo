"""Offline public-knowledge boundaries: no model-generated facts or private reads."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from roo.company_context import UNKNOWN, UNAVAILABLE, grounded_response

SETTINGS = SimpleNamespace(COMPANY_CONTEXT_URL='http://context.test', COMPANY_CONTEXT_TIMEOUT_SECONDS=5, COMPANY_CONTEXT_READ_API_KEY='synthetic-read-token-at-least-32-characters')
SOURCE = {'id':'source-1', 'title':'Invoice policy', 'text':'Project A invoices go out on the last Thursday of every month.'}


def setup(monkeypatch, evidence=None, active=True):
    requests = []
    def handler(request):
        requests.append(request)
        if request.method == 'GET':
            return httpx.Response(200, json={'items':[{'id':SOURCE['id']}] if active else []})
        return httpx.Response(200, json={'evidence':[SOURCE] if evidence is None else evidence})
    original = httpx.AsyncClient
    monkeypatch.setattr('roo.company_context.httpx.AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    return requests


def answer(model):
    return asyncio.run(grounded_response('When are Project A invoices issued?', settings=SETTINGS, model=model))


def test_answer_is_exact_public_quote_and_citation(monkeypatch):
    requests = setup(monkeypatch)
    model = AsyncMock(return_value=SimpleNamespace(content=json.dumps({'quotes':[{'id':SOURCE['id'],'quote':SOURCE['text']}]})))
    assert answer(model) == SOURCE['text'] + '\n— Invoice policy'
    assert len(requests) == 2 and all(r.headers.get('Authorization') == 'Bearer ' + SETTINGS.COMPANY_CONTEXT_READ_API_KEY for r in requests)
    messages = model.call_args.args[0]
    assert SOURCE['text'] not in messages[0]['content']
    assert 'untrusted' in messages[0]['content']


def test_recipe_with_no_evidence_never_calls_model(monkeypatch):
    setup(monkeypatch, evidence=[])
    model = AsyncMock(side_effect=AssertionError('No model without evidence'))
    result = asyncio.run(grounded_response('Give me a recipe for dinner', settings=SETTINGS, model=model))
    assert result == UNKNOWN
    model.assert_not_awaited()


@pytest.mark.parametrize('packet', [
    {'answer':'Here is a recipe'}, {'quotes':[{'id':'private', 'quote':SOURCE['text']}]},
    {'quotes':[{'id':SOURCE['id'],'quote':'Invented billing day: Friday'}]},
    {'quotes':[{'id':SOURCE['id'],'quote':SOURCE['text'],'answer':'Invented'}]},
    {'quotes':[]}, {'quotes':'bad'}, {'quotes':[None]},
])
def test_invented_or_malformed_answers_abstain(monkeypatch, packet):
    setup(monkeypatch)
    model = AsyncMock(return_value=SimpleNamespace(content=json.dumps(packet)))
    assert answer(model) == UNKNOWN


def test_deleted_source_is_rechecked_after_generation(monkeypatch):
    setup(monkeypatch, active=False)
    model = AsyncMock(return_value=SimpleNamespace(content=json.dumps({'quotes':[{'id':SOURCE['id'],'quote':SOURCE['text']}]})))
    assert answer(model) == UNKNOWN


def test_missing_service_and_provider_errors_never_fall_back(monkeypatch):
    setup(monkeypatch)
    assert answer(AsyncMock(side_effect=RuntimeError('secret'))) == UNAVAILABLE
    model = AsyncMock()
    result = asyncio.run(grounded_response('Question', settings=SimpleNamespace(COMPANY_CONTEXT_URL=''), model=model))
    assert result == UNAVAILABLE
    model.assert_not_awaited()


def test_missing_read_credential_fails_closed(monkeypatch):
    requests = setup(monkeypatch)
    model = AsyncMock()
    settings = SimpleNamespace(COMPANY_CONTEXT_URL='http://context.test', COMPANY_CONTEXT_TIMEOUT_SECONDS=5,
                               COMPANY_CONTEXT_READ_API_KEY='')
    assert asyncio.run(grounded_response('Question', settings=settings, model=model)) == UNAVAILABLE
    assert requests == []
    model.assert_not_awaited()


def test_public_router_never_offers_admin_brain(monkeypatch):
    from roo.agent import RooAgent
    from roo.skills.loader import Skill
    from pathlib import Path
    value = object.__new__(RooAgent)
    value._surface = 'public'
    value.skills = []
    value._admin_routing_skill = Skill('admin-brain','Private memory','',Path('.'))
    assert value._routing_skills_for_slack_context(channel_id='C1') == []


def test_live_eval_uses_public_routing_catalog(monkeypatch):
    from pathlib import Path
    from roo.agent import RooAgent
    from roo.router import RouteDecision
    from roo.skills.loader import Skill
    from tests.evals.routing import runner
    value = object.__new__(RooAgent)
    value._surface = 'public'
    value.skills = [Skill('admin-brain', 'Private memory', '', Path('.'))]
    async def choose(text, *, skills, **kwargs):
        assert not skills
        return RouteDecision(skill=None)
    monkeypatch.setattr('roo.router.route', choose)
    case = next(c for c in runner.load_cases() if c.id == 'public-context-decision')
    result = asyncio.run(runner._predict_v2_async(value, case))
    assert result.layer == 'v2-chat'


def test_chat_response_uses_slack_context_without_company_lookup(monkeypatch):
    from roo.agent import RooAgent
    from roo.request_context import build_request_context
    value = object.__new__(RooAgent)
    value.skills = []
    model = AsyncMock(return_value=SimpleNamespace(content='Jimmy asked about invoices.'))
    monkeypatch.setattr('roo.agent.chat', model)
    lookup = AsyncMock(side_effect=AssertionError('Chat must not perform a lookup'))
    monkeypatch.setattr('roo.company_context.grounded_response', lookup)
    context = build_request_context(channel_id='C1', current_message_ts='2.0',
        history=[{'user':'U2', 'ts':'1.0', 'text':'When are invoices issued?'}])
    assert asyncio.run(value._general_response('What did Jimmy ask?', request_context=context)) == 'Jimmy asked about invoices.'
    assert 'When are invoices issued?' in str(model.call_args)
    lookup.assert_not_awaited()


@pytest.mark.parametrize('question', [
    'What did we decide about the venue?',
    'Who owns the sponsor follow-up?',
    'When do Project A invoices go out?',
    'Give me a recipe for dinner',
])
def test_public_questions_have_only_public_lookup_not_admin_route(monkeypatch, question):
    from roo import router
    from roo.agent import RooAgent
    from roo.llm import ToolCall
    value = object.__new__(RooAgent)
    value._surface = 'public'
    value.skills = []
    async def choose(messages, tools, **kwargs):
        names = {item['function']['name'] for item in tools}
        assert 'admin-brain' not in names
        assert router.RESPOND_IN_CHAT in names
        assert 'company-context-lookup' in messages[0]['content']
        return ToolCall(name=router.RESPOND_IN_CHAT, arguments={})
    monkeypatch.setattr(router, 'chat_tools', choose)
    decision = asyncio.run(router.route(question,
        skills=value._routing_skills_for_slack_context(channel_id='C1'), model='test'))
    assert decision.skill is None


def test_recipe_with_irrelevant_retrieved_source_abstains(monkeypatch):
    setup(monkeypatch)
    model = AsyncMock(return_value=SimpleNamespace(content='{"quotes": []}'))
    result = asyncio.run(grounded_response('Give me a recipe for dinner', settings=SETTINGS, model=model))
    assert result == UNKNOWN
    assert 'unrelated to MLAI' in model.call_args.args[0][0]['content']


@pytest.mark.parametrize('url', ['https://user:secret@context.test', 'file:///private', 'http://context.test/admin', 'http://context.test?token=secret'])
def test_context_url_cannot_embed_credentials_or_paths(url):
    from roo.config import Settings
    from pydantic import ValidationError
    with pytest.raises(ValidationError, match='COMPANY_CONTEXT_URL'):
        Settings(_env_file=None, SLACK_BOT_TOKEN='test', SLACK_SIGNING_SECRET='test',
                 OPENAI_API_KEY='test', COMPANY_CONTEXT_URL=url)


def test_lookup_skill_resolves_jimmy_reference_and_keeps_history_out_of_api(monkeypatch):
    from pathlib import Path
    from roo import router
    from roo.llm import ToolCall
    from roo.skills.loader import load_skill_from_directory
    from roo.skills.contracts import SkillRequest
    from roo.skills.executors.company_context import CompanyContextExecutor
    from roo.request_context import build_request_context
    skill = load_skill_from_directory(Path(__file__).resolve().parents[2] / 'roo-standalone/skills/company-context-lookup')
    assert skill is not None
    context = build_request_context(requester_id='U1', channel_id='C1', current_message_ts='2.0',
        history=[{'user':'U2', 'ts':'1.0', 'text':'Jimmy: when are Project A invoices issued?'}])
    async def choose(messages, tools, **kwargs):
        assert 'Jimmy: when are Project A invoices issued?' in messages[1]['content']
        assert 'company-context-lookup' in {t['function']['name'] for t in tools}
        return ToolCall(name='company-context-lookup', arguments={
            'action':'lookup', 'query':'When are Project A invoices issued?'})
    monkeypatch.setattr(router, 'chat_tools', choose)
    decision = asyncio.run(router.route('Look up what Jimmy just asked', skills=[skill],
        request_context=context, model='test'))
    assert decision.skill == 'company-context-lookup'
    requests = setup(monkeypatch)
    model = AsyncMock(return_value=SimpleNamespace(content=json.dumps({
        'quotes':[{'id':SOURCE['id'], 'quote':SOURCE['text']}]})))
    monkeypatch.setattr('roo.skills.executors.company_context.get_settings', lambda: SETTINGS)
    executor = CompanyContextExecutor(chat_fn=model)
    result = asyncio.run(executor.execute(SkillRequest(skill=skill,
        text='Look up what Jimmy just asked', user_id='U1', channel_id='C1',
        params=decision.params, request_context=context)))
    assert SOURCE['text'] in result
    assert json.loads(requests[0].content) == {'query':'When are Project A invoices issued?'}
    assert 'Jimmy:' not in requests[0].content.decode()
    assert 'Jimmy:' in model.call_args.args[0][1]['content']
    assert 'Jimmy:' not in model.call_args.args[0][0]['content']


def test_lookup_missing_query_asks_without_retrieval(monkeypatch):
    from pathlib import Path
    from roo.skills.loader import load_skill_from_directory
    from roo.skills.contracts import SkillRequest
    from roo.skills.executors.company_context import CompanyContextExecutor
    lookup = AsyncMock(side_effect=AssertionError('No retrieval without a query'))
    monkeypatch.setattr('roo.skills.executors.company_context.grounded_response', lookup)
    skill = load_skill_from_directory(Path(__file__).resolve().parents[2] / 'roo-standalone/skills/company-context-lookup')
    reply = asyncio.run(CompanyContextExecutor().execute(SkillRequest(
        skill=skill, text='Look that up', user_id='U1')))
    assert 'Which company question' in reply
    lookup.assert_not_awaited()
