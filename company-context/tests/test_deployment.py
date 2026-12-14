"""Static release checks: render/inspect only; never boot databases or migrate."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_compose_keeps_admin_provider_and_database_authority_separate():
    compose = yaml.safe_load((ROOT / 'infra/docker-compose.company-context.yml').read_text())
    assert compose['name'] == 'roo-company-context'
    services = compose['services']
    assert not services['postgres'].get('ports')
    assert not services['hindsight'].get('ports')
    assert services['company-context']['ports'] == ['127.0.0.1:8090:8010']
    assert set(services['company-context']['networks']) == {'default','roo-admin-gateway'}
    assert not services['postgres'].get('networks') and not services['hindsight'].get('networks')
    assert services['hindsight']['environment']['HINDSIGHT_API_RUN_MIGRATIONS_ON_STARTUP'] == 'false'
    assert 'CONTEXT_AUTH_BACKEND_URL' not in services['hindsight']['environment']
    assert 'CONTEXT_ADMIN_TOKENS' not in services['company-context']['environment']
    assert 'CONTEXT_AUTH_BACKEND_URL' in services['company-context']['environment']
    assert 'HINDSIGHT_API_LLM_API_KEY' not in services['company-context']['environment']
    assert 'POSTGRES_PASSWORD' not in services['company-context']['environment']
    assert all('env_file' not in service for service in services.values())


def test_deployment_requires_exact_reviewed_schema_and_never_applies_it():
    workflow = yaml.safe_load((ROOT / '.github/workflows/company-context.yml').read_text())
    deploy = workflow['jobs']['deploy']
    assert deploy['environment'] == 'company-context-production'
    assert deploy['concurrency']['group'] == 'roo-production-deploy'
    script = deploy['steps'][0]['with']['script']
    assert 'git checkout --detach "$RELEASE_SHA"' in script
    assert 'bash company-context/scripts/deploy.sh' in script
    bootstrap = (ROOT / 'company-context/scripts/deploy.sh').read_text()
    assert 'Refusing to initialize a nonempty, unversioned database.' in bootstrap
    assert 'actual==expected' in bootstrap
    assert 'up -d --no-build hindsight company-context' in bootstrap
    assert 'down -v' not in bootstrap and '--remove-orphans' not in bootstrap
    old = yaml.safe_load((ROOT / '.github/workflows/deploy-admin-production.yml').read_text())
    triggers = old.get('on', old.get(True))
    assert triggers['workflow_run']['workflows'] == ['Deploy to Digital Ocean']
    assert 'workflow_dispatch' in triggers
    public = (ROOT / '.github/workflows/deploy.yml').read_text()
    assert 'upsert_env "ROO_UNIFIED_ADMIN_ROUTING_ENABLED" "false"' not in public
    assert 'upsert_env "COMPANY_CONTEXT_URL"' not in public
