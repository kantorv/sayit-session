# sayit-session: rules for working on it

Hear your own Claude Code session read aloud (README.md); the design and the decisions behind it: DESIGN.md; how
it's built and where to change what: ARCHITECTURE.md; releases: RELEASING.md; the backlog: KANBAN.jsonl (cards `SES-n`, rules in its first
line); where the work stands: HANDOFF.md (read it first when resuming); what's kept on disk, and the cleanup's design:
STORAGE-MODEL.md (a change to what's stored updates it). Derived
from Sayit (`~/projects/aiengtrainer`, its `sayit read --you`) and the `/sayit` skill (`~/projects/sdlctools/sayit`);
code copied from them is ours now (each copy says where it came from).

## Git

A private GitHub repository (`origin`, kantorv/sayit-session). `main` holds releases, `development` is where work
lands. Each card gets a branch `feature/<card id>-<slug>` (`feature/SES-31-tts-engines`) and a pull request into
`development` once its tests pass (the user merges; never merge it yourself). A card that builds on another's open
branch branches from it and its pull request targets that branch (stacked). Commit after each logical change.
The user's `sayit-session` command runs this checkout's code (an editable install): do branch work in a git worktree
(`../sayit-session-wt`, its own `.venv`) and leave this checkout on `development`. Each push to `development` gets a
dev-build commit from CI (`chore(dev): X.Y.Z-dev.N`): pull before pushing it again (`git pull --rebase=merges origin
development`). Releases (PyPI `sayit-session`): RELEASING.md, only when the user asks. Bump a card (`status`, `updated`) in the same commit that changes its state. `HANDOFF.md` is
committed: update it when the work stops.

## Code

- `sayit_session/` is standard library only: it runs with any Python 3.11+. Kokoro runs in its own environment
  (`sayit-session setup`), as a process (`kokoro/kokoro_service.py`, imports nothing of ours).
- ARCHITECTURE.md describes the code: a change to how it works updates it.
- One process: `cli.py` (the command, the picker, the banner), `core.py` (turns, preparing, voicing), `player.py`
  (the deck), `screen.py` (the transcript view), `picker.py` (choosing on a screen: the voices, init's engines), `transcript/` (the only code that knows Claude Code's transcript format: `last_message.py`),
  `ear.py` (cleanup, `claude -p`, the rewrite), `teacher.py`, `tts.py` (Kokoro), `setup.py`, `storage.py`
  (which recordings are a session's, the room everything takes), `settings.py`, `paths.py`.
- The models' instructions are `prompts/reader.md` and `prompts/teacher.md`. Your own words are never given to the
  rewrite (a model asked to voice a request answers it); only the Teacher reads them, and returns JSON.
- Every folder can be moved by a `SAYIT_SESSION_*` variable (`paths.py`); the tests move them all.

## Tests

`.venv/bin/pytest` (set up: `uv venv --python 3.14 .venv && uv pip install --python .venv/bin/python -e '.[dev]'`).
No GPU, no network, no real model: `claude` and Kokoro are faked (`tests/conftest.py`). Every feature comes with
tests.
