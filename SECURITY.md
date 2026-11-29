# Security policy

## Reporting a vulnerability
Please report privately (do not open a public issue) to the maintainers via the repository's private security advisory feature. Include reproduction steps and affected version. We aim to acknowledge within 5 working days.

## Threat model summary
| Threat | Mitigation |
|---|---|
| Agent/page content hijacks actions | Skills are typed data over a closed action set; untrusted page text never selects actions; injection patterns are detected and surfaced |
| Runaway or unauthorised actions | Per-application domain allow-list and permission grants; HIGH-risk/irreversible steps need a per-run approval; never auto-retried |
| Crash mid-step repeats an irreversible action | Step events are persisted *before* execution; restart marks the task NEEDS_INTERVENTION; a retry needs explicit acknowledgement from an admin and, where the policy requires approval, a new approval |
| Malicious `.skill` package | Path traversal, executables, extra files and hash mismatches rejected; import creates an untrusted DRAFT needing approval + sandbox validation |
| False success claims | Independent verification in a fresh browser context; four separate facts; mock output never verifies |
| Secret leakage | Keys redacted from traces/logs/exports; provider secrets Fernet-encrypted at rest and never returned; tokens stored as SHA-256 hashes |
| Tampered history | Audit log is a hash chain, verified on `/audit` |
| Cross-tenant access | Every query is workspace-scoped; other workspaces get 404 |
| Abuse | Per-user rate limit (429); body-size limits on import |

## Known gaps
`AUTH_MODE=local` has no authentication and must stay on localhost. No TLS termination is provided (use a reverse proxy). The CSRF surface is limited because auth uses bearer tokens, not cookies. Docker images are unreviewed. See docs/KNOWN_LIMITATIONS.md.

## Skill package trust
Packages are data and are never executed. Imports always create an untrusted DRAFT that needs validation and human approval. A SHA-256 manifest detects tampering; an optional Ed25519 signature proves which key produced the manifest. Trust in a key is local (`TRUSTED_SIGNERS`); there is no key registry or revocation yet. Keep `DATA_DIR/.signing.key` and `.secret.key` private and backed up.
