# Where the work stands, and what comes next

Handoff written 2026-12-23 (SES-15: storage, clean); the rest is from 2026-12-19, after the first release, v0.1.0.
Read `CLAUDE.md` (how we work), `DESIGN.md` (what and why), `ARCHITECTURE.md` (how it's built), `STORAGE-MODEL.md`
(what's kept on disk), `RELEASING.md` (releases), then this file. Backlog: `KANBAN.jsonl` (cards `SES-n`).
To resume: "Read HANDOFF.md and continue."

## Where we stopped

**SES-15 (storage) has one step left**, the `[storage]` limits in the settings (STORAGE-MODEL.md §8 and §9, step 4).
Two pull requests into `development` wait for the user, in this order (worktree `../sayit-session-wt`):
`feature/SES-15-storage` (#11: the per-session audio index, last-heard times, `sayit-session storage`), then
`feature/SES-15-clean` (`sayit-session clean`; it holds #11's commits until that's merged). The user's data: 3.0 GB of
recordings, all in no session's list (made before the index): `clean --orphans` or `--older-than` frees them, the
user's to run. A sayit-session started before this code holds no lock: quit it before a clean.

sayit-session **0.1.0 is released** (2026-12-19): on PyPI as `sayit-session`
(`uv tool install sayit-session && sayit-session init`) and as the GitHub Release `v0.1.0`; `main` holds it.
`development` is pushed (its tip is always CI's latest dev stamp, `0.1.0-dev.N`). The last change was the
README's Install section (`26a532b`), which PyPI's page will show from the next release.

The user chose SES-15 on 2026-12-23. The backlog's other open cards are in "To do" below.

## How we work (agreed with the user)

- **A branch and a pull request per card** (2026-12-19): `feature/<card id>-<slug>` from `development`, pushed, a PR
  into `development`; **the user merges** (never merge it yourself). Commit after each logical change. Bump the card
  (`status`, `updated`) in the commit that changes its state (in-progress at the start, review with the PR, done after
  the merge).
- **Work in a git worktree** (`git worktree add ../sayit-session-wt -b feature/… development`, its own `.venv`): the
  user's `sayit-session` command runs this checkout's code (an editable install), so this checkout stays on
  `development`. Remove the worktree and the local branch once the PR is merged.
- **PRs that build on each other:** target `development` directly (the diff shows the earlier card's commits until
  it's merged). Don't stack PRs on each other's branches: #2–#4 merged into their stacked bases (their branches
  weren't deleted, so GitHub didn't retarget), and #5 had to bring them in.
- **Ask to merge with "Create a merge commit"**, never squash or rebase.
- **CI stamps `development`** on every push (`chore(dev): X.Y.Z-dev.N [skip ci]`): `git pull --rebase=merges origin
  development` before pushing again.
- **Releases only on the user's word** (RELEASING.md): Actions → Cut release → review the draft PR → merge.
  Don't push to `development` between a cut and its merge (the back-merge would conflict on the version line).
- **No compatibility with old schemes** while the user is the only user (2026-12-19): change settings and formats
  freely, then fix our own files once (as with `[engine]` → `[engines.kokoro]`).
- Small doc fixes (HANDOFF, RELEASING, README when asked) have gone straight to `development`.
- Product questions go to the user with a recommendation. Never play sound through their speakers unannounced
  (tests and checks: `SAYIT_SESSION_PLAYER=true`). Don't stop their running sayit-session or its Kokoro (port 31632).

## Git state

- Pushed: `development` (tip: CI's latest `chore(dev): 0.1.0-dev.N`), `main` at `5b65918` (`v0.1.0`). Nothing
  uncommitted, no stash, two worktrees (this checkout, and SES-15's).
- On GitHub, merged and not deleted: 10 branches (`feature/SES-31-…` to `feature/SES-38-…`,
  `feature/SES-31-33-into-development`). Locally, 16 old `feature/*` and `fix/*` branches, all merged.

## Open decisions (waiting on the user)

1. Delete the 10 merged feature branches on GitHub (offered three times, not answered), and the 16 merged local ones?
   Recommended, not yet agreed: yes, all merged (`git branch -d` refuses anything that isn't).
2. Switch Kokoro to the GPU build (SES-12)? `sayit-session setup kokoro` would do it now that `nvidia-smi` works: a
   fresh setup on this machine voiced 2 s of speech in 0.1 s on cuda. Their Kokoro is still the CPU build.
   Recommended, not yet agreed: yes.
3. From 2026-12-11, never answered: does space still do nothing on a PAUSED line (SES-7)? Remember the view
   (collapsed or expanded) as a setting (SES-26)?

## Done (2026-12-19)

| Card | What | Where |
|---|---|---|
| SES-34 | the old `[read] verbosity` (1–5) is an unknown setting | `settings.py` |
| SES-31 | TTS engines behind one protocol (`/health`, `/options`, `/speak`); voices `engine:voice@speed`; `[engines.NAME]`; `sayit-session engines`; `setup [ENGINE]` | `tts.py`, `settings.py`, `setup.py` |
| SES-32 | `voices list [ENGINE]`, `voices --play ENGINE:VOICE…` | `cli.py` |
| SES-33 | a local Qwen engine: Qwen3-TTS 0.6B CustomVoice on the GPU, 9 speakers, WSOLA for the speed (the user chose local over the cloud API) | `qwen/qwen_service.py`, `tts.Qwen` |
| SES-35 | `sayit-session init`: machine checks, engine checkboxes, install with progress bars, then the voices | `cli.cmd_init`, `setup.Report`/`watch`, `picker.Checklist` |
| SES-36, SES-37 | `voices pick [ENGINE]`: one engine at a time; roles as tabs, space plays, `a` autoplay, Enter sets, `s` saves | `picker.py` |
| SES-38 | PyPI package and Sayit's release workflows (tests, dev builds, cut release, release) | `.github/workflows/`, RELEASING.md |
| SES-11 | the GitHub repository (private, `kantorv/sayit-session`) and the PyPI name `sayit-session` | |

The user's settings were moved to the engines scheme (voices `kokoro:…`, `[engines.kokoro]`, `[engines.qwen]`);
their teacher voice is now `kokoro:af_bella@1`. Both engines are set up on this machine (Kokoro CPU, Qwen GPU).

## To do, in order (the backlog, not yet chosen by the user)

1. Answer the open decisions above.
2. SES-8 (P2): say your message (and the Teacher) as soon as it's sent, not after the reply.
3. SES-9 (P2): follow a folder's new sessions (after `/clear` or a new `claude`).
4. SES-15 (P2), in progress: the `[storage]` limits (see "Where we stopped"); recordings grow ~170 MB
   per hour of speech.
5. Later (P3): SES-12 (Kokoro on the GPU), SES-13 (exact word timing), SES-16 (the Teacher's summary), SES-26, SES-27.

## Environment and gotchas

- This machine: RTX 4060 Laptop GPU, 8 GB. Kokoro (CPU build) on port 31632, Qwen on 31633 (~2.3 GB of GPU memory,
  loads in 3.6 s). Data: `~/.local/share/sayit-session` (Qwen's model 2.4 GB, its torch environment 6.2 GB).
- Backups from 2026-12-19 in `~/.local/share/sayit-session/backups/`: the sessions folder before SES-34's cleanup,
  the settings file before SES-31.
- Tests: `.venv/bin/pytest` (172 passed, 4 skipped, exit 0 on 2026-12-23). The 4 skipped are Qwen's WSOLA tests: they
  need numpy and pass in Qwen's environment (`~/.local/share/sayit-session/runtime/qwen/bin/python -m pytest
  tests/test_qwen.py -k stretch`, with pytest installed there for the run). Tests use free ports, never 31632/31633.
- Flaky when the machine is busy: `tests/test_screen.py` (3 to 6 of its 20 failed at a load of 14 to 22, on
  `development` as on SES-15's branch, 2026-12-23; all pass when it's quiet). The fake audio player is `true`, which
  ends at once, and these tests look at a line while it's still playing.
- Checking a full-screen picker for real: run it in a pseudo-terminal (Python's `pty.fork`), send keys on a timer,
  strip ANSI from the output; the helper written for this lived in `/tmp/sayit-voice-preview/drive.py` and will be
  gone after a reboot (a few lines to write again).
- `main` didn't exist on GitHub until the first release (only local): Cut release made its branch but couldn't open
  the PR; `main` was pushed and the PR opened by hand (#10). Fine from now on.
- The repository's *Workflow permissions* stays on read: each workflow declares its own `permissions:`.
- Sayit (`~/projects/aiengtrainer`) is a separate project (its Kokoro on port 31622); its release flow is the one
  copied here.
