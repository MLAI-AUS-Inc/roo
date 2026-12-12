"""Lab steps that run inside the backend checkout, through the backend's own code.

Run with the backend's Python and settings. Creates one fixture owner
(example.invalid address), one installation and grants with no channel access;
it never touches another account and refuses a database that has any.
"""
import json
import sys
from datetime import timedelta
from pathlib import Path

import django

django.setup()

from django.conf import settings  # noqa: E402
from django.contrib.auth import get_user_model  # noqa: E402
from django.utils import timezone  # noqa: E402

from agent_runtime import runtime  # noqa: E402
from agent_runtime.models import (  # noqa: E402
    AgentArtifact, AgentAuditEvent, AgentCredential, AgentGrant, AgentInstallation, AgentTask)

OWNER = "fixture-owner@example.invalid"
NAME = "Fixture agent kangaroo-7421"
command, args = sys.argv[1], sys.argv[2:]
users = get_user_model().objects
if users.exclude(email=OWNER).exists():
    raise SystemExit("Refusing: this database holds accounts other than the lab fixture. Use a throwaway database.")
if command == "guard":
    print(json.dumps({"database": settings.DATABASES["default"]["NAME"], "accounts": users.count()}))
elif command == "grant":
    owner, _ = users.get_or_create(email=OWNER, defaults={"first_name": "Fixture", "last_name": "Owner"})
    installation, _ = AgentInstallation.objects.get_or_create(owner=owner, name=NAME, runtime="hermes")
    grant = AgentGrant.objects.create(installation=installation, resources=[],
                                      scopes=["artifacts:write", "tasks:read", "tasks:write"],
                                      expires_at=timezone.now() + timedelta(hours=2))
    print(json.dumps({"grant_id": str(grant.pk), "installation_id": str(installation.pk)}))
elif command == "task":
    grant = AgentGrant.objects.get(pk=args[0])
    spec = {"instruction": "Read this agent's profile with the task tool and save what it names to artifacts/report.md."
                           + (" " + args[2] if len(args) > 2 else ""),
            "idempotency_key": args[1], "limits": {"max_seconds": 240}}
    first, again = runtime.enqueue_task(grant, **spec), runtime.enqueue_task(grant, **spec)
    try:
        runtime.enqueue_task(grant, **{**spec, "instruction": "A different instruction under the same key."})
        other = "accepted"
    except runtime.AgentRuntimeError as error:
        other = error.code
    print(json.dumps({"task_id": str(first.pk), "same_key_same_task": first.pk == again.pk,
                      "same_key_other_input": other, "limits": first.limits}))
elif command == "revoke":
    grant = AgentGrant.objects.get(pk=args[0])
    runtime.revoke_grant(grant.pk, owner=grant.installation.owner)
    print(json.dumps({"revoked": str(grant.pk)}))
elif command == "state":
    rows = {}
    for task in AgentTask.objects.filter(idempotency_key__startswith=args[0]).order_by("created_at"):
        files = []
        for artifact in AgentArtifact.objects.filter(task=task):
            path = Path(settings.AGENT_RUNTIME_ARTIFACT_ROOT) / artifact.storage_key
            files.append({"name": artifact.name, "text": path.read_text()[:200] if path.is_file() else None})
        rows[task.idempotency_key[len(args[0]):]] = {
            "status": task.status, "error": task.error_code, "attempts": task.attempts, "lease_epoch": task.lease_epoch,
            "lease_cleared": task.lease_token is None, "model_calls": task.model_calls,
            "tokens_used": task.model_tokens_used, "tokens_reserved": task.reserved_model_tokens,
            "result_text": task.result.get("text", "") if isinstance(task.result, dict) else "",
            "credentials": [{"kind": c.kind, "epoch": c.lease_epoch, "revoked": c.revoked_at is not None}
                            for c in AgentCredential.objects.filter(task=task).order_by("created_at")],
            "audit": [[e.event_type, e.metadata] for e in AgentAuditEvent.objects.filter(task=task).order_by("id")],
            "files": files}
    print(json.dumps(rows))
else:
    raise SystemExit("unknown command")
