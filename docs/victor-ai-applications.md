# Victor applicant reporting retirement

Retired on 12 October 2026. Roo no longer routes Victor applicant reporting
requests or calls the Victor application reporting API. Deployment no longer
requires the Victor feature flags or signing credential, and readiness no
longer depends on Victor contracts.

No database migration or stored-data deletion accompanies this retirement.
The public founder-games Slack channel and its history are separate from
Victor applicant reporting.

Deployment removes `victor-ai-applications` from any explicit
`ROO_ENABLED_SKILLS` allowlist and preserves the remaining names. A list
containing only the retired skill becomes `[]`, which enables no skills.
Existing unset/blank values retain the public defaults. Other unknown
skill names still cause startup to fail.
