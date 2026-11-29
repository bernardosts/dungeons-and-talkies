# AGENTS.md

This file provides context for AI agents working on this project.

## Continuation Artifact

When starting a new session, read `CONTINUATION_PROMPT.md` first for full context.

- **CONTINUATION_PROMPT.md** - Continuation prompt to resume the project in a new session

## Adversarial Review (Cross-Session Invariant)

Every handover unit -- at most one source file plus its own tests -- must be reviewed by an **independent agent** before it is merged. The unit's author must NOT be the reviewer.

The reviewer:

- Reviews **against the requirements** (`docs/mcp-interface.md`, `docs/data-model.md`, `docs/mcp-handover.md`) -- never against the author's tests.
- Writes **its own throwaway break-tests** under `/tmp/` and runs them; it does not trust the author's tests (a small author model can produce tests that pass without proving the contract).
- Judges code correctness, author-test quality (vacuous or biased tests), and ASCII-only compliance.
- Returns **PASS** (proceed) or **BLOCK** (fix required; state the defect).

Mechanics (branch -> delegate -> review -> commit -> merge) live in the `localdev` skill. This rule states the invariant; the skill states the workflow.

## Character Encoding

No Unicode characters. ASCII only, extended ASCII (Latin-1) at most. No emoji, no decorative symbols.
