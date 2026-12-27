import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str((Path(__file__).resolve().parents[2] / "roo-standalone")))

from roo.admin_pilot_config import admin_pilot_config_report
from roo.config import Settings


SERVICE_PRINCIPAL_TOKEN = f"mlai_sp_{'a' * 32}.{'s' * 48}"
DISPATCH_SECRET = "dispatch-secret-" + ("s" * 32)


def configured_settings(**overrides):
    values = {
        "_env_file": None,
        "SLACK_BOT_TOKEN": None,
        "SLACK_SIGNING_SECRET": None,
        "OPENAI_API_KEY": None,
        "MLAI_BACKEND_URL": "https://backend.test",
        "ROO_SURFACE": "admin",
        "ROO_ADMIN_INTERNAL_ONLY": True,
        "ROO_ENABLED_SKILLS": "admin-brain",
        "ORG_BRAIN_ENABLED": True,
        "ORG_BRAIN_ACTIONS_ENABLED": False,
        "ORG_BRAIN_API_KEY": SERVICE_PRINCIPAL_TOKEN,
        "ROO_ADMIN_DISPATCH_SECRET": DISPATCH_SECRET,
    }
    return Settings(**{**values, **overrides})


def approval_manifest(now):
    return {
        "schema_version": 1,
        "organization_domain": "mlai.au",
        "approval_status": "approved",
        "approved_at": (now - timedelta(days=1)).isoformat(),
        "review_due_at": (now + timedelta(days=30)).isoformat(),
        "approvers": {
            "data": "Data Owner",
            "security": "Security Owner",
            "review": "Review Owner",
            "operations": "Operations Owner",
        },
        "pilot_admin_refs": ["slack:UADMIN123"],
        "allowed_slack_contexts": [
            "dm:UADMIN123",
            "channel:GADMIN123",
        ],
        "approved_providers": ["google_drive"],
        "approved_source_scopes": {
            "google_drive": ["folder:approved-root"],
        },
        "controls": {
            "data_processing_terms_approved": True,
            "retention_and_deletion_approved": True,
            "backup_restore_tested": True,
            "incident_response_runbook_approved": True,
            "freshness_latency_cost_slos_approved": True,
            "public_roo_isolation_verified": True,
        },
    }


def test_exact_private_binding_is_ready_and_content_free():
    now = datetime.now(timezone.utc)
    report = admin_pilot_config_report(
        configured_settings(),
        approval_manifest(now),
        organization_domain="mlai.au",
        now=now,
    )

    assert report["ready"]
    assert report["blockers"] == []
    assert "UADMIN123" not in str(report)
    assert "GADMIN123" not in str(report)


def test_backend_manifest_is_authoritative_and_actions_fail_closed():
    now = datetime.now(timezone.utc)
    report = admin_pilot_config_report(
        configured_settings(
            ORG_BRAIN_ACTIONS_ENABLED=True,
            ROO_ENABLED_SKILLS="admin-brain admin-actions",
        ),
        approval_manifest(now),
        organization_domain="mlai.au",
        now=now,
    )

    assert not report["ready"]
    assert "admin_actions_must_remain_disabled" in report["blockers"]
    assert "admin_skill_allowlist_not_exact" in report["blockers"]
    assert "roo_channel_allowlist_mismatch" not in report["blockers"]


def test_shadow_mode_fails_the_production_config_gate():
    now = datetime.now(timezone.utc)
    configured = configured_settings()
    object.__setattr__(configured, "ROO_CONTEXTUAL_SHADOW_MODE", True)

    report = admin_pilot_config_report(
        configured,
        approval_manifest(now),
        organization_domain="mlai.au",
        now=now,
    )

    assert not report["ready"]
    assert "admin_shadow_mode_must_remain_disabled" in report["blockers"]


def test_literal_public_channel_id_and_expiry_fail_closed():
    now = datetime.now(timezone.utc)
    manifest = approval_manifest(now)
    manifest["allowed_slack_contexts"] = ["channel:CPUBLIC123"]
    manifest["review_due_at"] = (now - timedelta(seconds=1)).isoformat()

    report = admin_pilot_config_report(
        configured_settings(
            ROO_ALLOWED_CHANNEL_IDS="GADMIN123",
            ROO_ALLOWED_DM_USER_IDS="",
        ),
        manifest,
        organization_domain="mlai.au",
        now=now,
    )

    assert not report["ready"]
    assert "approval_not_current" in report["blockers"]
    assert "approval_private_contexts_invalid" in report["blockers"]


def test_actor_bound_public_channel_scope_is_valid():
    now = datetime.now(timezone.utc)
    manifest = approval_manifest(now)
    manifest["allowed_slack_contexts"].append(
        "public_channels:pilot_admins"
    )

    report = admin_pilot_config_report(
        configured_settings(),
        manifest,
        organization_domain="mlai.au",
        now=now,
    )

    assert report["ready"]
    assert report["blockers"] == []


def _run_deploy_preflight(raw_manifest):
    workflow = Path(__file__).resolve().parents[2] / ".github/workflows/deploy-admin-production.yml"
    steps = yaml.safe_load(workflow.read_text())["jobs"]["deploy"]["steps"]
    preflight = steps[0]
    assert set(preflight["env"]) == {"ADMIN_ROO_APPROVAL_MANIFEST"}
    assert preflight["env"]["ADMIN_ROO_APPROVAL_MANIFEST"] == "${{ secrets.ADMIN_ROO_APPROVAL_MANIFEST }}"
    remote = next(step["with"]["script"] for step in steps if "script" in step.get("with", {}))
    for gate in ("check_admin_pilot_config", "check_admin_pilot_access", "check_unified_admin_route"):
        assert remote.index(f"{gate}.py") < remote.index("admin_started=1")
    # Run the actual local step with a synthetic policy, never the SSH step.
    result = subprocess.run(
        ["bash", "-ec", preflight["run"]],
        env={"PATH": os.environ["PATH"], "ADMIN_ROO_APPROVAL_MANIFEST": raw_manifest},
        capture_output=True, text=True, timeout=10,
    )
    assert "UADMIN123" not in result.stdout + result.stderr
    assert "GADMIN123" not in result.stdout + result.stderr
    return result


@pytest.mark.parametrize(
    "status,due",
    [
        ("approved", "2999-01-01T00:00:00Z"),
        ("approved", "2999-01-01T00:00:00+11:00"),
        ("approved", "2000-01-01T00:00:00Z"),
        ("approved", "2999-01-01T00:00:00"),
        ("approved", "invalid"),
        ("approved", None),
        ("approved", 1234),
        ("revoked", "2999-01-01T00:00:00Z"),
    ],
)
def test_runner_checks_currency_before_ssh_like_worker(status, due):
    now = datetime.now(timezone.utc)
    manifest = dict(approval_manifest(now), approval_status=status, review_due_at=due)
    report = admin_pilot_config_report(
        configured_settings(), manifest, organization_domain="mlai.au", now=now,
    )
    result = _run_deploy_preflight(json.dumps(manifest))
    assert (result.returncode == 0) == report["ready"]
    if not report["ready"]:
        assert "approval_not_current" in result.stderr


@pytest.mark.parametrize("raw", ['{"user":"UADMIN123"', '[]', '{"organization_domain":"other.test"}'])
def test_runner_rejects_unreadable_or_wrong_organisation_before_ssh(raw):
    result = _run_deploy_preflight(raw)
    assert result.returncode != 0
    assert "Admin deployment blocked" in result.stderr
