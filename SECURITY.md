# Security Policy

OriaHS takes supply-chain and service security seriously (Production Stage PS-11, PS-19).

## Supported versions

| Version | Supported |
|---|---|
| `main` (current development line) | ✅ Security fixes |
| Latest tagged release `vX.Y.Z` | ✅ Security fixes |
| Older releases / forks | ❌ Upgrade to `main` or the latest tag |

## Reporting a vulnerability

**Do not open a public issue for a security bug.**

- Use GitHub **Report a vulnerability** (private security advisory) on this repository, or
- Contact the maintainer privately via the profile listed in [`CONTRIBUTING.md`](./CONTRIBUTING.md).

Include: affected component (API / Docker image / Python package / installer), affected version,
steps to reproduce, potential impact, and any suggested mitigation. Do not include real credentials
or customer data in the report.

### Response SLA

| Severity | First response | Triage / mitigation target |
|---|---|---|
| **Critical** | ≤ 24 hours | Fix or mitigation ≤ 7 days |
| **High** | ≤ 48 hours | Fix or mitigation ≤ 30 days |
| **Medium / Low** | ≤ 5 business days | Best-effort, tracked in an issue |

A CVE is treated as **Critical** when it allows unauthenticated remote code execution,
authentication/tenant-isolation bypass, or leakage of secrets/PII across tenants.

## Scope

- API service (`app/`), including authentication, tenant isolation, rate limiting and PII redaction.
- Container image built from [`Dockerfile`](./Dockerfile).
- Python package `oriahs` on PyPI and the one-file installers (`install.py`, `install.sh`, `install.ps1`, PS-13..PS-15; see [`docs/installer.md`](./docs/installer.md)).
- CI/CD workflows and dependency lockfile (`uv.lock`).

## Supply-chain controls (PS-11)

CI runs `.github/workflows/security.yml` on PRs, pushes, tags and weekly:

- **`pip-audit`** against the frozen `uv.lock` export; findings at `HIGH`/`CRITICAL` (or without a CVSS
  rating — fail-closed) fail the job. The gate is [`scripts/pip_audit_gate.py`](./scripts/pip_audit_gate.py).
- **Secret scanning** with pinned `gitleaks` CLI and [`.gitleaks.toml`](./.gitleaks.toml) — redacted SARIF artifact.
- **Trivy** scan of the built Docker image (OS + library, `HIGH`/`CRITICAL` → fail) and **Syft**
  CycloneDX SBOM artifact.
- **Dependabot** (`.github/dependabot.yml`) opens weekly grouped update PRs for `uv`, GitHub Actions
  and Docker base images.

### Vulnerability allowlist policy

Ignoring a finding is allowed **only** when there is no fix or upgrading is blocked, and only via
an entry in [`.github/security-allowlist.json`](./.github/security-allowlist.json) containing:

- `id` — vulnerability ID,
- `reason` — documented justification (≥ 10 characters),
- `expires_on` — `YYYY-MM-DD` expiry date (must be in the future; reviewed every quarter),
- `issue` — link to a tracking issue.

Missing, malformed or expired allowlist entries fail the gate. Never disable security jobs
(`continue-on-error`) or silently suppress advisories.

## Additional references

- [README](./README.md)
- [Contributing guide](./CONTRIBUTING.md)
- [Production Stage hardening prompts](./analitics/PROD-STAGE-PROMPTS.md)
- [Changelog](./CHANGELOG.md)
