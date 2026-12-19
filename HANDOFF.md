# Where the work stands, and what comes next

Handoff written 2026-12-19, about 17:30. Read `CLAUDE.md` (how we work), `DESIGN.md` (what and why, the decisions),
`ARCHITECTURE.md` (how it's built), `STORAGE-MODEL.md` (what's kept on disk), then this file. Backlog: `KANBAN.jsonl`
(cards `SES-n`). To resume: "Read HANDOFF.md and continue."

## Where we stopped (2026-12-19)

Nothing is half-done. SES-31 to SES-34 are merged into `development` (PR #1, then #5: #2–#4 had merged into their
stacked bases, whose branches weren't deleted, so #5 brought them in) and done:

| Card | What |
|---|---|
| SES-34 | the old `[read] verbosity` (1–5) is an unknown setting; kept rewrites carry no `scale` (our data cleaned once; backup `/tmp/sayit-session-sessions-backup-2026-12-19.tgz`) |
| SES-31 | TTS engines behind one protocol; voices `engine:voice@speed`; `[engines.NAME]`; `sayit-session engines`; `setup [ENGINE]` |
| SES-32 | `voices list [ENGINE]`, `voices --play ENGINE:VOICE…` |
| SES-33 | a local Qwen engine (Qwen3-TTS 0.6B CustomVoice, GPU, WSOLA for the speed); set up on this machine |

The user's settings file was moved to the new scheme (voices `kokoro:…`, `[engines.kokoro]`, `[engines.qwen]`
added; the old one in `/tmp/settings.toml.before-SES-31`). The worktree and the local feature branches are removed;
the five merged branches are still on GitHub (the user's to delete). 94 tests pass, 4 skipped (the WSOLA tests need
numpy; they pass in Qwen's own environment).

**Also merged (2026-12-19, evening):** SES-36 `sayit-session voices pick` (PR #6) and SES-35 `sayit-session init`
(PR #7), both done; the worktree and their local branches removed. Seen once: `tests/test_screen.py::
test_frame_lights_the_line_playing` fails now and then (a timing flake, older than these).

**Then (2026-12-19, night):** SES-37 (voices pick: one engine at a time, a clearer screen) and SES-38 (PyPI
`sayit-session`, Sayit's release workflows; RELEASING.md) merged and done. The user set up PyPI's pending publisher
and GitHub's Actions settings. CI runs on every push: `development` gets a `chore(dev): X.Y.Z-dev.N` commit each
time (pull before pushing). **v0.1.0 released** (2026-12-19): on PyPI (`uv tool install sayit-session`) and as a GitHub Release; `main` holds
it. The next release: RELEASING.md, on the user's word.

**Waiting on the user:** choosing a teacher voice (`af_bella` was the first idea): `sayit-session voices pick` (or
`voices --play kokoro:af_bella qwen:Aiden …`, then `set voices.teacher …`). Offered: `setup kokoro` again would
switch Kokoro to the GPU build (SES-12; 2 s of speech in 0.1 s here). A stacked set of pull requests: merge
with a merge commit and delete each branch after merging, or the next one merges into it (what happened with #2–#4).

Earlier (up to 2026-12-14): SES-2 … SES-30 done (see KANBAN); still waiting from then: whether space does nothing on a
PAUSED line (SES-7); offered, not answered: remembering the view as a setting (SES-26).

## How we work (agreed with the user)

- Commit after each logical change without asking; a card on `feature/<card id>-<slug>`, in the worktree, pushed,
  with a pull request into `development` (or the branch it builds on); the user merges (2026-12-19). `main` only on
  the user's word.
- No compatibility with old schemes while the user is the only user (2026-12-19): change settings and formats
  freely, then fix our own files once.
- Product questions go to the user with a recommendation (AskUserQuestion worked well; they picked every
  recommended option on 2026-12-10).
- Real-model checks (Haiku, Kokoro) are fine on this machine, read-only on the user's sessions; never play sound
  through their speakers unannounced (the test player command is `true`: `SAYIT_SESSION_PLAYER=true`).
- Don't stop the user's running sayit-session or its Kokoro (port 31632); stop only what you started.

## Decisions made (DESIGN.md §2)

The Teacher corrects, then You says the corrected message · one process, no HTTP API, `c` switches session · local git
for now · its own `sayit-session setup` · one global settings file plus `--preset`. Later, from feedback: one row per
spoken line, the line playing lit, its state as an icon, a dim line between replies, collapsed or expanded (x);
↑ ↓ lines, ← → sentences, + − speed; system events shown, not said; a turn is You (as written), Teacher, Corrected (in your voice, only when there was a mistake), Reader, all
spoken.

## What the screen looks like now

```
●  19:46  You        I attached a screenshot. Can we add zoom in…
–         Teacher    ✓ nothing to correct
–         Corrected  ✓ nothing to correct
●         Reader     A subagent is adding zoom to the Graph tab…
─────────────────────────────────────────────────────────────────
⋯  21:27  You        I attached a screenshot. While it's being built, Explain me…   (the line in focus, lit)
⋯         Teacher    checking your English…
○         Reader     The Graph tab can now zoom and pan…
⋯ PREPARING · turn 12/12 · You · 1.0×   keys…
```

Icons: ● voiced ○ not yet ⋯ preparing ◌ voicing ▶ playing ❚❚ paused – nothing to say ✗ failed.

## Next, in order

1. SES-7: hear from the user on space; reproduce in a test if it's real.
2. (SES-10 done 2026-12-14: the user linked `~/.local/bin/sayit-session` to the checkout's `.venv/bin/sayit-session`;
   README's Install says how. A version per release is still to come, with the first release.)
3. SES-8: say your message (and the Teacher) as soon as it's sent, not after the reply: the biggest gain for the
   Teacher, since replies can take minutes.
4. SES-9 (follow a folder's new sessions).
5. SES-15: storage, designed in STORAGE-MODEL.md (2026-12-11): the per-session audio index first, then
   `sayit-session storage`, then `clean`, then the `[storage]` limits. The recordings grow by ~170 MB an hour of
   speech.
6. Later: SES-13 (exact word timing), SES-16 (the Teacher's summary), SES-26 (the view as a setting), SES-27
   (system events spoken), SES-12 (GPU), SES-11 (GitHub and PyPI, the user's decision).

## Environment

- This machine: an RTX 4060 Laptop GPU, 8 GB (`nvidia-smi` works again on 2026-12-19). Kokoro is still set up for
  the CPU (`setup kokoro --gpu` would change it: SES-12); Qwen runs on the GPU (~2.3 GB, loads in 3.6 s, faster than
  real time). Kokoro's model files are hard links to `~/projects/talking-head.dev/talking-head-tts/models/kokoro`.
- Sayit (`~/projects/aiengtrainer`) is a separate project with its own HANDOFF.md; its Kokoro uses port 31622, ours
  31632, so both can run.
- `claude -p --model haiku` answers in 2–4 s; a reply prepared in ~4 s; Kokoro voices a line in 1.5–5 s on the CPU.
- Tests: `.venv/bin/pytest` (venv: `uv venv --python 3.14 .venv && uv pip install --python .venv/bin/python -e
  '.[dev]'`).
