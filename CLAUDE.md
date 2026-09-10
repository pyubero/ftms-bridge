## Principles (do not remove or weaken these)
1. **Think Before Coding** — surface assumptions, ambiguity, and simpler alternatives before writing anything; stop and ask if something's unclear.
2. **Simplicity First** — write the minimum code the problem needs, no speculative features or unrequested flexibility.
3. **Surgical Changes** — touch only what the task requires; don't refactor, "improve," or clean up unrelated code.
4. **Goal-Driven Execution** — turn tasks into verifiable success criteria (usually tests) and loop until they pass, rather than stopping at "looks right."

## Project Notes
*(Project-specific facts Claude has learned go here — commands, gotchas, conventions. Keep entries short, one line each.)*

- Env: `conda env create -f environment.yml` then `conda activate ftms-bridge` (deps pinned in environment.yml).
- Entry point: `python main.py` (Phase 0 bridge; still a no-op scaffold after M0.1).
- Gotcha: pyftms 0.2.20 imports `typing.override`, so it needs Python **3.12** despite declaring `>=3.11`; env is pinned to 3.12.

## Architecture Decisions
*(Log of important architecture/approach discussions with the programmer. One line per decision: what was decided and why, not the full discussion.)*

Format: `YYYY-MM-DD — decision — reason`

- 2026-09-10 — deps pinned via conda `environment.yml` (not requirements.txt/pyproject) — matches existing conda workflow; clean `conda env create` is the M0.1 install check.

## Self-Update Rule
Before finishing your turn:
- If you learned something project-specific that would've helped you at the start of a task (a build command, a gotcha, a convention), add a one-line entry to **Project Notes**.
- If you and the programmer discussed and settled on an architecture or approach (chose a pattern, rejected an alternative, set a constraint), add a one-line entry to **Architecture Decisions**. Log the decision, not the conversation.

Don't ask permission to do this — just do it. Never edit the Principles section. Keep each section under ~30 lines; if a section grows past that, prune the stalest or most redundant entries rather than appending forever.