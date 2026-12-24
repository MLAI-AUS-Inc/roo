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
from roo.skills.action_validation import validate_action_params
from roo.skills.registry import EXECUTORS, EVENT_EXECUTORS
from roo.skills.executors.prompt import PromptExecutor
from roo.skills.executors.tone_of_voice import ToneOfVoiceExecutor
from roo.skills.contracts import ContentFactoryCallbackContext
from roo.skills.executors.content_factory import ContentFactoryExecutor


def test_repeat_scan_card_carries_bound_generation_without_model_parameters():
    import json
    from roo.skills.executors.publishing_support import PublishingSupport

    card = PublishingSupport()._build_existing_scan_confirmation(
        domain="example.com", repo_name="org/repo", last_scanned="yesterday",
        user_id="UOWNER", channel_id="C123", thread_ts="1.2",
        workflow_identity_revision=7, prerequisite_card_id="trusted-card-id",
    )
    value = json.loads(card["blocks"][1]["elements"][0]["value"])
    assert card["workflow_confirmation_pending"] is True
    assert value["rescan"] is True
    assert value["identity_revision"] == 8
    assert value["prerequisite_card_id"] == "trusted-card-id"
    assert value["requested_by_slack_user_id"] == "UOWNER"
    assert value["effective_slack_user_id"] == "UOWNER"


def request(name='test', **overrides):
    return SkillRequest(skill=Skill(name, 'Description', 'Style rules', Path('.')),
                        text='Original text', user_id='UHUMAN', **overrides)


def test_action_validation_enforces_required_admin_fields_and_array_items():
    repo_root = Path(__file__).resolve().parents[2]
    from roo.skills.loader import load_skill_from_directory

    reconciliation = load_skill_from_directory(
        repo_root / "roo-standalone/skills/reconciliation_report",
        import_client=False,
    )
    admin_actions = load_skill_from_directory(
        repo_root / "roo-standalone/skills/admin_actions",
        import_client=False,
    )
    assert reconciliation is not None and admin_actions is not None

    with pytest.raises(ValueError, match="Missing required parameter"):
        validate_action_params(
            reconciliation,
            {
                "action": "decide_reconciliation_rule_candidate",
                "candidate_version": "v1",
                "decision": "promote",
            },
            strict=True,
        )

    with pytest.raises(ValueError, match="array item"):
        validate_action_params(
            admin_actions,
            {"action": "draft_gmail", "to": ["valid@example.com", 42]},
            strict=True,
        )

    with pytest.raises(ValueError, match="Undeclared action parameter"):
        validate_action_params(
            admin_actions,
            {"action": "draft_gmail", "subject": "Draft", "unexpected": "value"},
            strict=True,
        )

    action, params = validate_action_params(
        reconciliation,
        {
            "action": "decide_reconciliation_rule_candidate",
            "candidate_id": "candidate-1",
            "candidate_version": "v1",
            "decision": "promote",
            "reason": "Reviewed",
        },
        strict=True,
    )
    assert action == "decide_reconciliation_rule_candidate"
    assert params["reason"] == "Reviewed"

    legacy_skill = Skill("legacy", "Description", "", Path("."))
    assert validate_action_params(legacy_skill, {"legacy_option": "kept"}, strict=True) == (
        None,
        {"legacy_option": "kept"},
    )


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

@pytest.mark.asyncio
async def test_f04_rejects_untrusted_confirmation_flag():
    skill = Skill(
        name="content-factory",
        description="Content Factory",
        content="",
        path=Path("."),
        actions=[
            {
                "name": "write",
                "params": {
                    "domain": {"type": "string"},
                    "topic": {"type": "string"},
                },
            }
        ],
    )

    fake = SimpleNamespace(
        execute=AsyncMock(return_value="Article generated")
    )
    coordinator = SkillExecutor(
        executors={"content-factory": fake}
    )

    result = await coordinator.execute(
        skill,
        "Write an article",
        "UHUMAN",
        param_overrides={
            "action": "write",
            "domain": "example.com",
            "topic": "AI",
            "confirmed": True,
        },
    )

    assert result.success is False
    assert result.error == "invalid_action_parameters"
    fake.execute.assert_not_awaited()

@pytest.mark.parametrize(
    ("requester_id", "channel_id", "thread_ts"),
    [
        ("UOTHER", "C123", "111.222"),
        ("UHUMAN", "COTHER", "111.222"),
        ("UHUMAN", "C123", "999.999"),
    ],
)
def test_f04_callback_context_rejects_identity_mismatch(
    requester_id, channel_id, thread_ts
):
    callback = ContentFactoryCallbackContext(
        requester_id=requester_id,
        channel_id=channel_id,
        thread_ts=thread_ts,
        confirmed=True,
    )

    with pytest.raises(ValueError, match="Callback .* mismatch"):
        SkillRequest(
            skill=Skill(
                name="content-factory",
                description="Test",
                content="",
                path=Path("."),
            ),
            text="Write an article",
            user_id="UHUMAN",
            channel_id="C123",
            thread_ts="111.222",
            callback_context=callback,
        )

@pytest.mark.asyncio
async def test_f04_executor_forwards_authorized_callback_context():
    skill = Skill(
        name="content-factory",
        description="Content Factory",
        content="",
        path=Path("."),
        actions=[
            {
                "name": "write",
                "params": {
                    "domain": {"type": "string"},
                },
            }
        ],
    )

    fake = SimpleNamespace(
        execute=AsyncMock(return_value="Continued")
    )
    coordinator = SkillExecutor(
        executors={"content-factory": fake}
    )

    callback = ContentFactoryCallbackContext(
        requester_id="UHUMAN",
        channel_id="C123",
        thread_ts="111.222",
        confirmed=True,
    )

    result = await coordinator.execute(
        skill,
        "Write an article",
        "UHUMAN",
        channel_id="C123",
        thread_ts="111.222",
        param_overrides={
            "action": "write",
            "domain": "example.com",
        },
        callback_context=callback,
    )

    assert result.success
    delivered = fake.execute.call_args.args[0]
    assert delivered.callback_context is callback
    assert delivered.params == {
        "action": "write",
        "domain": "example.com",
    }

@pytest.mark.asyncio
async def test_f04_content_factory_consumes_separate_callback_context(monkeypatch):
    executor = ContentFactoryExecutor()
    captured = {}

    async def fake_execute_content_factory(
        skill, text, params, user_id, channel_id, thread_ts,
        thread_history, *, request_context=None, publish_submission=None,
        workflow_establishment=None, workflow_identity_revision=None, prerequisite_card_id=None,
    ):
        assert publish_submission is None
        assert workflow_establishment == {}
        captured.update(params)
        return "Continued"

    monkeypatch.setattr(
        executor,
        "_execute_content_factory",
        fake_execute_content_factory,
    )

    callback = ContentFactoryCallbackContext(
        requester_id="UHUMAN",
        channel_id="C123",
        thread_ts="111.222",
        confirmed=True,
    )

    request_obj = SkillRequest(
        skill=Skill(
            name="content-factory",
            description="Test",
            content="",
            path=Path("."),
        ),
        text="Write an article",
        user_id="UHUMAN",
        channel_id="C123",
        thread_ts="111.222",
        params={
            "action": "write",
            "domain": "example.com",
        },
        callback_context=callback,
    )

    result = await executor.execute(request_obj)

    assert result == "Continued"
    assert captured["action"] == "write"
    assert captured["domain"] == "example.com"
    assert captured["confirmed"] is True

    # The request's original action parameters remain unchanged.
    assert "confirmed" not in request_obj.params


@pytest.mark.asyncio
async def test_model_parameters_cannot_claim_workflow_establishment():
    handler = SimpleNamespace(execute=AsyncMock(return_value="backend unavailable"))
    skill = Skill("content-factory", "Test", "", Path("."))
    result = await SkillExecutor(executors={"content-factory": handler}).execute(
        skill, "write an article", "UHUMAN",
        param_overrides={"workflow_established": True,
                         "workflow_confirmation_pending": True},
    )
    assert result.success is True  # Legacy strings still normalize this way.
    assert result.workflow_established is False
    assert result.workflow_confirmation_pending is False
