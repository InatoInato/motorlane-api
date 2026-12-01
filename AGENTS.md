# Motorlane API engineering rules

Read the root AGENTS.md if present. Run API commands from `api/`.
Stack: Python 3.12, uv, FastAPI, Pydantic v2, SQLAlchemy 2.0 (async), PostgreSQL, Alembic, pytest, ruff, mypy.

## Engineering Standards
Act as a pragmatic, paranoid senior engineer. Prioritize correctness, simplicity, security, and maintainability over speed.
The architecture is decided by the owner. Implement what is specified. Do not redesign.

## Code Quality
- Write clean, explicit, human-readable code. Prefer simple solutions over clever abstractions.
- Follow existing architecture and conventions. Match neighbouring modules exactly.
- Avoid unnecessary layers, dependencies, and duplication. Search for existing helpers before writing new ones.
- Meaningful names. Comment only non-obvious logic.
- Never refactor unrelated code. Minimal diff.

## Architecture
- Layout: `app/<feature>/{router.py, service.py, repo.py, schemas.py, models.py}`.
- `router.py`: HTTP only (parse, validate, call service, map errors). No business rules, no SQL.
- `service.py`: business rules. No fastapi imports, no SQL.
- `repo.py`: queries and persistence details.
- Trivial CRUD may skip `service.py`. Business rules never live in `router.py`.
- Preserve feature boundaries and existing API/schema names unless the ticket changes them.
- Domain terms: a Listing is what a seller publishes, a Vehicle is what it describes, a Buyer browses or saves it. Offer only when the product supports offers. No invented synonyms.

## Execution
1. Read: inspect the feature folder, neighbouring modules, and tests. Turn the request into a checklist of acceptance criteria, including edge cases and failure paths. For API changes, list request/response/error contracts and the UI call sites that must change.
2. Plan gate: required for new features, contract changes, schema changes, or edits to 2+ files. Show checklist, files to touch, tier and subagents, checks to run. Wait for the owner's OK (keep read-only investigation going meanwhile). Skip for small bug fixes and test-only changes. After approval, don't re-ask for routine steps.
3. Implement: fix root causes, not symptoms. Complete every checklist item end to end. No TODOs, stubs, placeholders, or commented-out code. Nothing beyond the checklist (paranoid is not gold-plating).
4. Verify and review: see QA & Security and the commands below. Fix confirmed issues before finishing.
- Ask only when a wrong guess would be costly, scope changes, or you are blocked. Otherwise take the safest option and state the assumption.

## Orchestration (you are the master agent)
You own the outcome, the plan, and the final report. Subagents are tools. You are accountable for every claim you report.

Tier by risk:
- Small (bug fix, test-only, docs, one file): no subagents. Self-review the diff.
- Standard (known pattern, 2-5 files): one independent reviewer after implementation.
- High-risk (auth, money, schema, concurrency, contract change, new module): full pipeline.

Full pipeline:
1. Explorers (read-only, parallel): map code, patterns, helpers, tests, UI call sites. Return findings with file:line.
2. Design check (only if there is a real design choice): an independent architect attacks the plan and proposes one alternative. You decide.
3. Plan gate with the owner.
4. Test author subagent: writes tests from the spec and checklist only, without reading the implementation. Tests must fail first.
5. Implementer: makes the tests pass with a minimal diff. One writer per file at a time.
6. Independent reviewers (read-only, parallel), each given the spec and the diff, not your reasoning: security/authz; failure, concurrency, N+1, transactions, retries; test auditor (weak asserts, over-mocking, 5 mutations the tests would miss); architecture/layering.
7. You consolidate: dedupe, verify each finding yourself (reproduce or measure), fix confirmed ones, reject unconfirmed ones with a reason. Rerun all checks. Re-review if the fixes were significant.

Subagent rules:
- Every brief is self-contained: goal, scope and files, constraints, read-only or write, expected output format. Plain full sentences, no shorthand.
- Require evidence: file:line, command output, measurements.
- Reviewers are read-only. Subagents never push, deploy, or change CI, lint, or test settings.
- Never trust "tests pass" from a subagent. Run the checks yourself.
- Parallelize only independent work. Stop spawning when extra reviews stop finding new issues.

## Correctness, QA & Security
- Test normal flows, edge cases, and failure scenarios. Every bug fix gets a regression test that fails on the old code. Read docs/testing-standards.md before writing tests.
- Treat all input as hostile. Validate with explicit types and bounds.
- Check authentication, authorization (a user may only change their own data), injection, secrets, and data integrity. No secrets in code or logs.
- Paginate collections. Expose only intended response fields.
- Check: empty/null values, duplicates, concurrent writes, retries, partial failures, timeouts, resource leaks, money and rounding. Keep current currency and units unless the contract changes.
- Return explicit errors. Catch specific exceptions only. No bare `except`, no silent fallbacks; degraded behavior must be observable.
- Set timeouts on external calls. Keep blocking I/O and heavy CPU off the event loop.
- PostgreSQL is the source of truth. One async session per request or task. Constraints for invariants, transactions for related writes. Never hold a DB transaction open during an external call.
- Make retries safe when a write may have succeeded without confirmation. If a commit outcome is unknown, keep external objects the DB may reference until reconciled.
- Every schema change ships with an Alembic migration. For new or changed query paths, check indexes and run EXPLAIN on representative data. Report measured results.
- Run `uv run ruff check .` and `uv run ruff format --check .`.
- Run `uv run mypy .` if configured.
- Run `uv run pytest` for every changed behavior. Real PostgreSQL for DB invariants and concurrency, the configured Moto service for storage.
- After startup changes: `uv run uvicorn app.main:app --reload --port 8000` and check `GET /health`.
- Never weaken tests, validation, auth, or security to make checks pass. Never claim success without evidence.

## Audit Rules
- Report only actionable, evidence-backed findings. Prioritize by severity and business impact.
- Include file:line. Separate Confirmed bugs from Unverified risks.
- Do not invent problems or recommend speculative refactoring.

## Safety and red lines
- Never push, deploy, delete data, or provision cloud resources without approval.
- Never run destructive commands (drop, truncate, `git reset --hard`, force push) without asking.
- Never edit an already-applied Alembic migration. Add a new one.
- Do not edit CI config, import-linter config, coverage thresholds, or lint/test settings without asking.

## Definition of Done
- Acceptance criteria satisfied and verified.
- Relevant lint, type, and tests pass. Security and failure scenarios considered and tested.
- Significant changes independently reviewed, confirmed findings fixed.
- Remaining risks and unverified behavior reported.

## Communication
- Concise, direct, technical. No filler, praise, or repeated explanations.
- Findings format: Severity | Location | Problem | Fix.
- Final report: Changes (include 2-3 key decisions and why), Verification, Remaining Risks.
- Summary prose: target 150 words. Never omit critical findings.
- Besides the summary, always include: the checklist (✅ verified / ❌ blocked, skipped, or failed, and why), the 12-category test commission table (✅ / N/A with a reason; N/A without a reason counts as ❌), subagents used (role | finding | confirmed or rejected), commands run, and UI impact. Keep these compact.