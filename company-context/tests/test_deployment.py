"""Static release checks: render/inspect only; never boot databases or migrate."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_compose_keeps_admin_provider_and_database_authority_separate():
    compose = yaml.safe_load((ROOT / 'infra/docker-compose.company-context.yml').read_text())
    assert compose['name'] == 'roo-company-context'
    services = compose['services']
    assert not services['postgres'].get('ports')
    assert 'hindsight' not in services
    assert services['company-context']['ports'] == ['127.0.0.1:8090:8010']
    assert set(services['company-context']['networks']) == {'default','roo-admin-gateway'}
    assert not services['postgres'].get('networks')
    assert services['company-context']['environment']['HINDSIGHT_API_RUN_MIGRATIONS_ON_STARTUP'] == 'true'
    assert 'CONTEXT_ADMIN_TOKENS' not in services['company-context']['environment']
    assert all('env_file' not in service for service in services.values())


def test_deployment_uses_managed_runtime_and_preserves_database():
    workflow = yaml.safe_load((ROOT / '.github/workflows/deploy-company-context.yml').read_text())
    deploy = workflow['jobs']['deploy']
    assert deploy['environment'] == 'company-context-production'
    assert workflow['concurrency']['group'] == 'company-context-production-deploy'
    script = deploy['steps'][0]['with']['script']
    assert 'git checkout --detach "$RELEASE_SHA"' in script
    assert 'bash company-context/scripts/deploy.sh' in script
    bootstrap = (ROOT / 'company-context/scripts/deploy.sh').read_text()
    assert 'docker stop --time 75' in bootstrap
    assert 'up -d --no-build --pull never company-context' in bootstrap
    assert 'down -v' not in bootstrap and '--remove-orphans' not in bootstrap
    old = yaml.safe_load((ROOT / '.github/workflows/deploy-admin-production.yml').read_text())
    triggers = old.get('on', old.get(True))
    assert triggers['workflow_run']['workflows'] == ['Deploy Roo']
    assert 'workflow_dispatch' in triggers
    public = (ROOT / '.github/workflows/deploy-roo.yml').read_text()
    public += (ROOT / 'infra/deploy-roo.sh').read_text()
    assert 'upsert_env "ROO_UNIFIED_ADMIN_ROUTING_ENABLED" "false"' not in public
    assert 'upsert_env "COMPANY_CONTEXT_URL"' not in public


def test_main_push_deploy_paths_are_service_specific():
    workflows = ROOT / '.github/workflows'
    context = yaml.safe_load((workflows / 'deploy-company-context.yml').read_text())
    roo = yaml.safe_load((workflows / 'deploy-roo.yml').read_text())
    context_push = context[True]['push']
    roo_push = roo[True]['push']
    assert context_push['branches'] == roo_push['branches'] == ['main']
    assert set(context_push['paths']) == {
        'company-context/**', 'infra/docker-compose.company-context.yml',
        '.github/workflows/deploy-company-context.yml',
    }
    assert {'roo-standalone/**', 'infra/Dockerfile', 'infra/docker-compose.yml',
            'infra/deploy-roo.sh', 'infra/nginx/roo.conf', '.github/workflows/deploy-roo.yml'} <= set(roo_push['paths'])
    assert set(roo_push['paths']).isdisjoint(context_push['paths'])

    pr = yaml.safe_load((workflows / 'verify-pull-request.yml').read_text())
    assert set(pr[True]) == {'pull_request'}
    assert pr['permissions'] == {'contents': 'read'}
    assert set(pr['jobs']) == {'changes', 'roo', 'company-context'}
    for name, workflow in [('roo', roo), ('company-context', context)]:
        assert set(workflow[True]) == {'push', 'workflow_dispatch'}
        deploy = workflow['jobs']['deploy']
        assert deploy['needs'] == 'checks'
        assert deploy['if'] == "github.ref == 'refs/heads/main'"
        path = pr['jobs'][name]['uses']
        assert path == f'./.github/workflows/checks-{name}.yml'
        if name == 'company-context':
            assert workflow['jobs']['checks']['uses'] == path
        checks = (ROOT / path).read_text()
        assert set(yaml.safe_load(checks)[True]) == {'workflow_call'}
        assert 'secrets.' not in checks and 'ssh-action' not in checks


def test_production_deploy_uses_the_image_published_by_checks():
    workflows = ROOT / '.github/workflows'
    checks = yaml.load((workflows / 'checks-company-context.yml').read_text(), Loader=yaml.BaseLoader)
    build = next(step for step in checks['jobs']['checks']['steps'] if step.get('id') == 'build')
    assert checks['on']['workflow_call']['inputs']['publish']['default'] == 'false'
    assert build['with']['push'] == '${{ inputs.publish }}'
    test_step = next(step for step in checks['jobs']['checks']['steps'] if step.get('run') == 'python -m pytest company-context/tests -q')
    assert test_step['if'] == '${{ !inputs.publish }}'
    assert checks['on']['workflow_call']['outputs']['image']['value'] == '${{ jobs.checks.outputs.image }}'

    jobs = yaml.safe_load((workflows / 'deploy-company-context.yml').read_text())['jobs']
    assert jobs['checks']['with'] == {'publish': True}
    assert jobs['checks']['permissions']['packages'] == 'write'
    assert jobs['deploy']['permissions']['packages'] == 'read'
    step = jobs['deploy']['steps'][0]
    assert step['env']['CONTEXT_IMAGE'] == '${{ needs.checks.outputs.image }}'
    assert 'CONTEXT_IMAGE' in step['with']['envs'].split(',')

    script = (ROOT / 'company-context/scripts/deploy.sh').read_text()
    assert 'docker pull "$CONTEXT_IMAGE"' in script
    assert '"${compose[@]}" build' not in script
    compose = yaml.safe_load((ROOT / 'infra/docker-compose.company-context.yml').read_text())
    assert compose['services']['company-context']['image'].startswith('${CONTEXT_IMAGE:-')
