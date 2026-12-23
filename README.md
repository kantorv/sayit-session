# sayit-session

Hear your own Claude Code session read aloud. Each of Claude's replies is rewritten for the ear (tables, lists, code
and paths turned into plain spoken sentences) and read as it finishes. Your own messages can be said too, in your
voice, and a Teacher can point out the mistakes in your English as you work.

Install it from PyPI (Linux, Python 3.11+, [uv](https://docs.astral.sh/uv/); details in [Install](#install)):

```bash
uv tool install sayit-session && sayit-session init
```

What it does, command by command:

```bash
sayit-session init                  # once: checks this machine, installs the voice engines you tick, then the voices
sayit-session setup kokoro          # or one engine by hand (setup qwen: Qwen3-TTS 0.6B on the GPU, voices qwen:Ryan …)
sayit-session engines               # the voice engines: set up or not, their device, running or not
sayit-session                       # pick one of this folder's sessions (Enter: the newest), then listen
sayit-session ~/projects/whatever   # pick one of that folder's sessions
sayit-session -y                    # this folder's newest session: no list, no question (also: FOLDER -y)
sayit-session --all                 # pick from every folder's sessions (--all -y: the newest anywhere)
sayit-session ea55d16c              # that session (an id or a unique prefix of one)
sayit-session ea55 --you --teacher  # your messages too, and the Teacher
sayit-session --preset english      # a settings preset laid over your global settings
sayit-session sessions              # the recent sessions
sayit-session storage               # the room the recordings and engines take (storage ea55: one session's)
sayit-session clean --older-than 14d --dry-run   # what removing the recordings not heard for 14 days would free
sayit-session settings              # what's in effect, and where each value comes from
sayit-session set verbosity.teacher 0   # change one setting (written into the global file)
sayit-session voices list           # every engine's voices (voices list kokoro: one engine's)
sayit-session voices --play kokoro:af_bella qwen:Aiden   # hear each say a sample, before choosing
sayit-session voices pick kokoro    # choose each role's voice from one engine: space plays it, Enter sets it, s saves
sayit-session set voices.teacher kokoro:af_bella@1.0   # a role's voice: engine:voice@speed
```

Run it in a terminal of its own, next to Claude Code. It starts the voice engines its voices use, follows the
session, and plays.
Nothing in the session or your project is touched: it only reads the transcript.

## Starting it

```
sayit-session [FOLDER | SESSION] [-y | --all] [options]
```

The folder (or session id) and the options go in any order: first, last or in between. One thing to watch: an option
that takes a value takes the next word, so give it one (`--preset ~/x` would take `~/x` as the preset's name).

| Option | Does | Setting it changes for this run |
|---|---|---|
| `FOLDER` | pick from the sessions started in that folder (none given: this folder; `.` is this folder too) | |
| `SESSION` | that session: an id, or a unique prefix of one (anything that isn't a folder) | |
| `-y`, `--yes` | the folder's newest session: no list, no question | |
| `--all` | pick from every folder's sessions (`--all -y`: the newest anywhere) | |
| `--you` / `--no-you` | your own messages said too, in your voice | `roles.you` |
| `--teacher` / `--no-teacher` | the Teacher: your English corrected when it's worth it | `roles.teacher` |
| `-v N`, `-v ROLE=N` | how much each says, 0 to 3; `N` for both, `reader=N` or `teacher=N` for one (repeatable) | `verbosity.*` |
| `--model M` | the model that rewrites the replies; `none`: read as written | `read.model` |
| `--speed X` | the speed you start at, 0.5 to 2.0 | `player.speed` |
| `--preset NAME` | a settings file laid over the global one: a name in the presets folder, or a path | |
| `--last` | play the last reply now, then wait for new ones | |
| `--cpu` | every engine on the CPU | `engines.NAME.device` |

Some whole lines:

```bash
sayit-session ~/projects/shop -y --you --teacher      # that folder's newest session, your messages and the Teacher
sayit-session --you --teacher ~/projects/shop -y      # the same: the order doesn't matter
sayit-session -y --last                               # this folder's newest, its last reply played straight away
sayit-session ~/projects/shop --preset english        # pick from that folder's sessions, with your "english" preset
sayit-session -y --teacher -v teacher=0 --no-you      # the Teacher in the fewest words, your messages not said
sayit-session ~/projects/shop -v 1 --speed 1.25       # brief Reader and Teacher, a bit faster
sayit-session -y --model none                         # Claude's replies read as written, no rewrite
sayit-session --all -y --you                          # the newest session anywhere, your messages too
sayit-session ea55 --teacher --cpu                    # session ea55…, the Teacher, the engines on the CPU
```

Flags change only this run; for every run, put them into the settings (`sayit-session set roles.teacher on`, or a
preset).

## Keys

| Key | Does |
|---|---|
| space | pause, resume |
| ↑ ↓ · n p | previous / next line · previous / next reply |
| ← → | previous / next sentence (← goes to the start of this one, or the one before if it has only just begun) |
| Home End | the first reply · the end (new replies play as they finish) |
| j l · r | 10 s back / forward · this line again |
| + − | faster / slower |
| y s t | your message again (the corrected one, if any) · slower · the Teacher again |
| u e | your messages on/off · the Teacher on/off (from the next reply) |
| c | another session |
| x | expand / collapse: each line's whole text, wrapped at words, or a row per line |
| w ? q | words lit on/off · the keys (again: the icons) · quit |

## A turn

1. **You** (`--you`): your message, as you wrote it.
2. **Teacher** (`--teacher`, only when there's something worth saying): a short spoken correction, from the English
   trainer's rubric: a more natural phrasing (level 1), a mistake and why (2), a mini-lesson for a mistake that hides
   the meaning or one you've made before in this session (3).
3. **Corrected** (with both): your message corrected, in your voice; silent ("✓ nothing to correct") when it was
   fine.
4. **Reader**: Claude's reply for the ear, at your verbosity.

**How much each says**, its verbosity, 0 to 3: `0` the fewest words (still correct sentences), `1` brief, `2` as
described (the default), `3` more descriptive. For the Reader: `0` headline, `1` brief, `2` faithful, `3` explained.
For the Teacher, only how long it talks, never what it corrects. `-v 1` sets both, `-v teacher=0` one; for every
start: `sayit-session set verbosity.teacher 0`.

## Recordings and disk room

Every line voiced is kept as a WAV (about 170 MB for an hour of speech), so it plays again at once. `sayit-session
storage` shows the room it takes; `sayit-session clean` removes one of these at a time. It says what goes and asks
first (`--yes`: no question; `--dry-run`: only says). A line whose recording is gone is voiced again when you next
hear it.

| Command | Removes |
|---|---|
| `clean SESSION` | all that's kept for a session, but for recordings it shares with others (`--audio`: its recordings only) |
| `clean --gone` | the same, for every session whose transcript Claude Code removed |
| `clean --redundant` | the parts of long lines whose whole is there too |
| `clean --speeds` | the copies at another speed than the voice's own |
| `clean --older-than 14d` | recordings not made or heard for that long (`12h`, `14d`, `2w`) |
| `clean --orphans` | recordings in no session's list (those made by 0.1.0, mostly) |
| `clean --all` | every recording, rewrite, verdict and session record |

The settings, the engines and Claude Code's transcripts are never touched. A session being played isn't cleaned: quit
it first.

## Install

### From PyPI

On Linux, with Python 3.11+ and [uv](https://docs.astral.sh/uv/) (no uv yet: `curl -LsSf
https://astral.sh/uv/install.sh | sh`):

```bash
uv tool install sayit-session && sayit-session init
```

`uv tool install` puts the command in `~/.local/bin` (`uv tool update-shell` adds it to your PATH if it isn't). The
package itself is standard library only; `pipx install sayit-session` works too, but init still needs uv: each voice
engine gets its own environment from it.

`sayit-session init` checks this machine (uv, `claude`, an audio command, the GPU, free disk), lists the voice engines
as checkboxes, ticked as this machine suits (Qwen only with an NVIDIA GPU and the room for it), installs the ones you
tick with progress bars (a download that stops goes on from there the next time), then offers to choose the voices
(`sayit-session voices pick`, one engine at a time; a sample plays only when you press space, or with autoplay on).
Run again, it does only what's missing. `init --yes` takes the recommended engines without a question; `init
--engines kokoro,qwen` names them. Without a terminal it asks for numbers. Kokoro takes about 500 MB, Qwen about
9 GB (its model and torch).

Upgrade: `uv tool upgrade sayit-session` (or `pipx upgrade sayit-session`); a running sayit-session keeps the code it
started with: quit it (`q`) and start it again. Releases: [RELEASING.md](RELEASING.md).

Uninstall: `uv tool uninstall sayit-session`. The engines, recordings and session records stay in
`~/.local/share/sayit-session`, the settings in `~/.config/sayit-session`: remove those folders to remove them too.

### From the checkout (to work on it)

Make its environment once, then link the command into a folder on your PATH. The link runs the checkout itself, so
`git pull` updates it (and `uv pip install --python .venv/bin/python -e .` after a dependency changes):

```bash
git clone git@github.com:kantorv/sayit-session.git ~/projects/sayit/sayit-session
cd ~/projects/sayit/sayit-session
uv venv --python 3.14 .venv && uv pip install --python .venv/bin/python -e '.[dev]'
ln -s "$PWD/.venv/bin/sayit-session" ~/.local/bin/sayit-session
sayit-session init
```

## Needs

Python 3.11+ (standard library only), Claude Code (`claude`, logged in: the rewrite and the Teacher are `claude -p
--model haiku`), `uv` (init and setup make each engine's environment with it), and `pw-play`, `paplay` or `aplay`.

## Settings

`~/.config/sayit-session/settings.toml`, written with comments the first time. A preset
(`~/.config/sayit-session/presets/NAME.toml`, or any path) holds only what it changes:

```toml
# ~/.config/sayit-session/presets/english.toml
[roles]
you = true
teacher = true

[verbosity]
reader = 1
```

`sayit-session set KEY VALUE` writes one setting into the global file, keeping its comments (`sayit-session set
roles.teacher on`, `sayit-session set player.speed 1.2`); `sayit-session settings` lists them all.

How it's built and why: [DESIGN.md](DESIGN.md). Working on it: [CLAUDE.md](CLAUDE.md).
