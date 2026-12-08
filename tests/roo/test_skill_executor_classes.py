"""Class ownership and prompt execution contracts, entirely offline."""
import ast
import inspect
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from roo.skills.contracts import SkillRequest, SkillExecutorInterface, EventSkillExecutorInterface
from roo.skills.executor import SkillExecutor
from roo.skills.loader import Skill
from roo.skills.registry import EXECUTORS, EVENT_EXECUTORS
from roo.skills.executors.prompt import PromptExecutor
from roo.skills.executors.tone_of_voice import ToneOfVoiceExecutor


def request(name='test', **overrides):
    return SkillRequest(skill=Skill(name, 'Description', 'Style rules', Path('.')),
                        text='Original text', user_id='UHUMAN', **overrides)


@pytest.mark.parametrize('name', sorted(EXECUTORS))
def test_registered_skill_owns_an_executor_object(name):
    first = EXECUTORS[name]()
    second = EXECUTORS[name]()
    assert not inspect.isfunction(first)
    assert first is not second
    assert inspect.iscoroutinefunction(first.execute)
    assert not isinstance(first, SkillExecutor)
    assert isinstance(first, SkillExecutorInterface)


def test_executors_never_depend_on_central_executor():
    folder = Path(__file__).resolve().parents[2] / 'roo-standalone/roo/skills/executors'
    for path in folder.glob('*.py'):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or '').endswith('skills.executor'), path
                assert node.module != 'executor', path
            if isinstance(node, ast.Name):
                assert node.id != 'SkillExecutor', path


@pytest.mark.asyncio
async def test_prompt_executor_injects_instructions_parameters_and_history():
    model = AsyncMock(return_value=SimpleNamespace(content='Answer'))
    executor = PromptExecutor(chat_fn=model)
    result = await executor.execute(request(params={'query':'Python'}, thread_history=[{'text':'Earlier'}]))
    assert result == 'Answer'
    messages = model.call_args.args[0]
    assert messages[0]['role'] == 'system'
    assert 'Style rules' in messages[0]['content']
    assert 'Style rules' not in messages[1]['content']
    for expected in ['Original text', 'UHUMAN', 'Python', 'Earlier']:
        assert expected in messages[1]['content']
    model.assert_awaited_once()


@pytest.mark.asyncio
async def test_tone_uses_shared_prompt_executor_with_unchanged_provider_options():
    client = SimpleNamespace(chat=AsyncMock(return_value=SimpleNamespace(content='Rewrite')))
    providers=[]
    def factory(provider):
        providers.append(provider)
        return client
    executor = ToneOfVoiceExecutor(client_factory=factory)
    assert isinstance(executor, PromptExecutor)
    assert await executor.execute(request(params={'text':'Selected source'})) == 'Rewrite'
    assert providers == ['openai']
    assert client.chat.call_args.args[0][0]['role'] == 'system'
    assert client.chat.call_args.args[0][0]['content'].startswith('Style rules\n\n')
    assert client.chat.call_args.args[0][1]['content'].endswith('Selected source')
    assert client.chat.call_args.kwargs == dict(model='gpt-6.2-sol', max_tokens=8192, reasoning_effort='high')


@pytest.mark.asyncio
async def test_coordinator_normalizes_injected_handler_result_without_changing_context():
    fake = SimpleNamespace(execute=AsyncMock(return_value={
        'message':'Done', 'data':{'receipt':'r1'}, 'blocks':[{'type':'divider'}], 'suppress_post':True}))
    coordinator = SkillExecutor(executors={'test':fake})
    req=request(params={'action':'read'}, metadata={'event_id':'EV1'})
    result=await coordinator.execute(req.skill, req.text, req.user_id, channel_id='C1',
        thread_ts='1.2', thread_history=[], param_overrides=req.params, **req.metadata)
    delivered=fake.execute.call_args.args[0]
    assert delivered.user_id=='UHUMAN' and delivered.metadata=={'event_id':'EV1'}
    assert delivered.thread_history == [] and delivered.channel_id == 'C1'
    assert delivered.params == {'action':'read'} and delivered.thread_ts == '1.2'
    assert result.success and result.message=='Done' and result.data=={'receipt':'r1'}
    assert result.suppress_post and result.blocks==[{'type':'divider'}]


@pytest.mark.asyncio
async def test_model_failure_does_not_become_success():
    model=AsyncMock(side_effect=RuntimeError('model unavailable'))
    coordinator=SkillExecutor(executors={'test':PromptExecutor(chat_fn=model)})
    req=request()
    result=await coordinator.execute(req.skill,req.text,req.user_id)
    assert not result.success and result.error=='model unavailable'


@pytest.mark.asyncio
async def test_event_only_class_is_not_executable_through_chat():
    executor_class=EVENT_EXECUTORS['start-here-introductions']
    assert 'start-here-introductions' not in EXECUTORS
    executor=executor_class()
    assert isinstance(executor, EventSkillExecutorInterface)
    result=await executor.execute({})
    assert result=={'status':'ignored','reason':'ineligible_event'}
    req=request('start-here-introductions')
    result=await SkillExecutor().execute(req.skill, req.text, req.user_id)
    assert not result.success and result.error=='unregistered_skill_handler'


class MissingExecute(SkillExecutorInterface):
    pass


def test_interface_cannot_be_instantiated_without_execute():
    with pytest.raises(TypeError, match='abstract'):
        MissingExecute()

@pytest.mark.asyncio
async def test_f04_executor_rejects_invalid_action_parameters():
    skill = Skill(
        name="f04-test",
        description="Test skill",
        content="",
        path=Path("."),
        actions=[
            {
                "name": "update",
                "params": {
                    "percentage": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 100,
                    }
                },
            },
            {
                "name": "read",
                "params": {},
            },
        ],
    )

    fake = SimpleNamespace(
        execute=AsyncMock(return_value="Executed")
    )
    coordinator = SkillExecutor(executors={"f04-test": fake})

    invalid_cases = [
        {"action": "update", "percentage": "invalid"},
        {"action": "update", "percentage": -1},
        {"action": "update", "percentage": 101},
        {"action": "read", "percentage": 50},
        {"action": "unknown"},
    ]

    for params in invalid_cases:
        fake.execute.reset_mock()

        result = await coordinator.execute(
            skill,
            "Perform action",
            "UHUMAN",
            param_overrides=params,
        )

        assert not result.success
        fake.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_f04_executor_accepts_valid_action_parameters():
    skill = Skill(
        name="f04-test",
        description="Test skill",
        content="",
        path=Path("."),
        actions=[
            {
                "name": "update",
                "params": {
                    "percentage": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 100,
                    }
                },
            }
        ],
    )

    fake = SimpleNamespace(
        execute=AsyncMock(return_value="Executed")
    )
    coordinator = SkillExecutor(executors={"f04-test": fake})

    result = await coordinator.execute(
        skill,
        "Perform action",
        "UHUMAN",
        param_overrides={
            "action": "update",
            "percentage": 50,
        },
    )

    assert result.success
    delivered = fake.execute.call_args.args[0]
    assert delivered.params == {
        "action": "update",
        "percentage": 50,
    }
    fake.execute.assert_awaited_once()\

@pytest.mark.asyncio
async def test_f04_rejects_undeclared_content_factory_parameters():
    skill = Skill(
        name="content-factory",
        description="Test content factory callback",
        content="",
        path=Path("."),
        actions=[
            {
                "name": "publish_pr",
                "params": {
                    "domain": {"type": "string"},
                },
            }
        ],
    )

    fake = SimpleNamespace(
        execute=AsyncMock(return_value="Published")
    )
    coordinator = SkillExecutor(executors={"content-factory": fake})

    result = await coordinator.execute(
        skill,
        "Publish the approved article",
        "UHUMAN",
        param_overrides={
            "action": "publish_pr",
            "domain": "example.com",
            "job_id": "job-123",
            "confirmed": True,
        },
    )

    assert not result.success
    assert result.error == "invalid_action_parameters"
    fake.execute.assert_not_awaited()

@pytest.mark.asyncio
async def test_f04_content_factory_thread_follow_up_preserves_job_id():
    skill = Skill(
        name="content-factory",
        description="Test content factory thread follow-up",
        content="",
        path=Path("."),
        actions=[
            {
                "name": "publish_pr",
                "params": {
                    "domain": {"type": "string"},
                    "job_id": {"type": "string"},
                },
            }
        ],
    )

    fake = SimpleNamespace(
        execute=AsyncMock(return_value="Published")
    )
    coordinator = SkillExecutor(executors={"content-factory": fake})

    result = await coordinator.execute(
        skill,
        "Publish it as a PR",
        "UHUMAN",
        param_overrides={
            "action": "publish_pr",
            "domain": "example.com",
            "job_id": "job-123",
        },
    )

    assert result.success
    delivered = fake.execute.call_args.args[0]
    assert delivered.params["job_id"] == "job-123"
    fake.execute.assert_awaited_once()