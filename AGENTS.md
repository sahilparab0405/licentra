# Licentra project rules
Spec: docs/blueprint.md (single source of truth). Progress: docs/progress.md.
 
## Before changing anything
- Read the spec sections and acceptance criteria named in the task, and progress.md.
- Inspect existing code, tests, migrations and git status. Reuse what exists.
- Reply with a plan: files, migrations, tests, open questions. Wait for approval.
 
## While changing
- One task only. Keep the diff small (aim under 400 lines, excluding generated files).
- No unrelated refactors, upgrades or new dependencies without approval.
- Never weaken, skip or delete a test to make it pass.
- No destructive commands, pushes or edits to applied migrations without approval.
- No secrets or real personal or contract data in the repo or logs.
 
## Invariants
- rights_engine is pure: no database, network, clock or LLM.
- Only published, human-confirmed terms affect decisions.
- Uncertain or conflicting information never yields a permitted result.
- Runtime database role never bypasses RLS. Tenant context is transaction-local.
- AI output is untrusted and schema-validated.
- If the spec is ambiguous or wrong, stop and ask. Do not invent behaviour.
 
## After changing
- Run ruff, mypy, pytest, and web lint, typecheck, test, build.
- Report commands, pass and fail counts, what was not run and why, and files changed.
- Show evidence for each acceptance criterion addressed. Update progress.md. Stop.
