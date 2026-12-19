# Where the work stands, and what comes next

Handoff written 2026-12-19, about 17:30. Read `CLAUDE.md` (how we work), `DESIGN.md` (what and why, the decisions),
`ARCHITECTURE.md` (how it's built), `STORAGE-MODEL.md` (what's kept on disk), then this file. Backlog: `KANBAN.jsonl`
(cards `SES-n`). To resume: "Read HANDOFF.md and continue."

## Where we stopped (2026-12-19)

Four cards built, each on its own branch with a pull request, all in `review`, stacked (merge in this order; GitHub
retargets the next one when a merged branch is deleted, else retarget it to `development` by hand):

| PR | Card | Branch | What |
|---|---|---|---|
| #1 | SES-34 | `feature/SES-34-drop-old-verbosity` → development | the old `[read] verbosity` (1–5) is an unknown setting; kept rewrites carry no `scale` (our data cleaned once: 295 old rewrites dropped; backup `/tmp/sayit-session-sessions-backup-2026-12-19.tgz`) |
| #2 | SES-31 | `feature/SES-31-tts-engines` → #1 | TTS engines behind one protocol; voices `engine:voice@speed`; `[engines.NAME]`; `sayit-session engines`; `setup [ENGINE]` |
| #3 | SES-32 | `feature/SES-32-voices-list-play` → #2 | `voices list [ENGINE]`, `voices --play ENGINE:VOICE…` |
| #4 | SES-33 | `feature/SES-33-qwen-engine` → #3 | a local Qwen engine (Qwen3-TTS 0.6B CustomVoice, GPU, WSOLA for the speed); already set up on this machine |

Branch work happens in the worktree `../sayit-session-wt` (on `feature/SES-33-qwen-engine`, its own `.venv`); this
checkout stays on `development`, because the user's `sayit-session` runs its code. 94 tests pass on SES-33 (4 skipped:
the WSOLA tests need numpy, they pass in Qwen's own environment).

**Waiting on the user:** to review and merge #1–#4. **Then, at once** (the new code refuses the old file): our
`~/.config/sayit-session/settings.toml` needs its voices as `kokoro:af_heart@1.0` … and `[engine]` renamed
`[engines.kokoro]` (PR #2 shows the text); ask, then edit it. The user was choosing a teacher voice (`af_bella` was
the first idea): `sayit-session voices --play kokoro:af_bella qwen:Aiden …` once merged. After merging: remove the
worktree (`git worktree remove ../sayit-session-wt`) and the merged branches.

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
