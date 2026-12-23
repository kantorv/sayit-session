# sayit-session: design

Hear your own Claude Code session as it goes: each reply rewritten for the ear and read aloud, your own messages too
if you want, and a Teacher who points out the mistakes in your English. One command, one terminal.

It's derived from two projects: the `/sayit` skill (`~/projects/sdlctools/sayit`, the spike: the transcript reader,
the rewrite for the ear, Kokoro) and Sayit (`~/projects/aiengtrainer`, `sayit read --you`: the reader as a program,
its player, its Kokoro service, its Teacher's rubric). Sayit is a trainer with programs, rooms, lessons, a server
and a dashboard; sayit-session keeps only reading a session aloud, as a product of its own.

## 1. What it does

```
sayit-session                     # pick one of this folder's sessions, then hear it
sayit-session ~/projects/x        # pick one of that folder's sessions (-y: its newest, no question)
sayit-session --all               # pick from every folder's sessions
sayit-session ea55d16c            # that session (an id or a unique prefix of one)
sayit-session ea55 --you          # your messages too, in your voice
sayit-session ea55 --teacher      # the Teacher: your English, corrected when it's worth it
sayit-session --preset english    # another settings file over the global one
```

It starts the voice engine (Kokoro, in its own process), follows the session's transcript, and plays in the same
terminal. Nothing in the session or the project is touched: it only reads the transcript. Replies already in the
session are history (Home, ←, p go back to them); new ones play as they finish.

A turn is said in this order:

1. **You** (with `--you`): your message, as you wrote it.
2. **Teacher** (with `--teacher`, only when there's something worth saying): a short spoken correction of your
   message.
3. **Corrected** (with both): your message corrected, in your voice; silent when there was nothing to correct (the
   user, 2026-12-10: original, Teacher, corrected, reply, all four spoken).
4. **Reader**: Claude's reply, rewritten for the ear.

## 2. Decisions (agreed with the user, 2026-12-10)

| Question | Decision |
|---|---|
| The Teacher | Corrects, then your message is said corrected (as in the English trainer); since the same day your original is said first: You, Teacher, Corrected, Reader |
| Shape | One process: engine, session, player in one terminal; no HTTP API; c switches the session |
| Repository | Local git only for now; GitHub and a PyPI name later |
| The engine | Its own setup (`sayit-session setup`): its own Kokoro environment and files, reusing files already on the machine |
| Engines (2026-12-19, SES-31) | More than one TTS engine: each a service of its own, in its own environment, speaking Kokoro's protocol (`/health`, `/options`, `/speak`); a voice names its engine (`kokoro:af_bella@1.0`, a bare name refused); `[engines.NAME]` per engine; only the engines the voices use are started; a voice or speed the engine can't do fails it at start |
| Storage (2026-12-23, SES-15) | Recordings are kept until the user removes them: `sayit-session storage` shows the room they take, `sayit-session clean` removes what's named, after asking. No automatic deletion, no size limit (the user's choice, over a 2 GB limit) |
| Onboarding (2026-12-19, SES-35, SES-36) | `sayit-session init`: the machine checked, the engines as checkboxes ticked by what the machine suits, installed with progress (bars where the size is known, a spinner where it isn't), then the voices on a screen (`voices pick`, samples only on a key). A wrapper over `setup ENGINE`, which stays the scriptable step; run again, it does only what's missing; `sayit-session` with no engine set up points at it |
| Qwen (2026-12-19, SES-33) | The second engine, local (the user's choice over the cloud API): Qwen3-TTS-12Hz-0.6B-CustomVoice on the GPU (fits an 8 GB laptop GPU beside Kokoro; the 1.7B would be tight), its 9 built-in speakers as the voices (Ryan, Aiden: English); its own Python 3.12 with qwen-tts and torch; no speed of its own, so the service time-stretches (WSOLA, pitch kept) |
| Settings | One global file; `--preset FILE` (or a name in the presets folder) laid over it |
| Verbosity (2026-12-14, SES-28) | Sayit's scale for the Reader and the Teacher: 0 the fewest words (still correct sentences), 1 brief, 2 as now, 3 more descriptive; the Reader's 1 to 5 moved onto it; `sayit-session set` writes a setting. No compatibility with old schemes while we're the only user (2026-12-19, SES-34): an old `[read] verbosity` is an unknown setting |

## 3. How it works

```
transcript (.jsonl) ─► transcript/ ─► a turn {said, reply}
                                       ├─ teacher.check(said)      claude -p --model haiku: level, type, correction, corrected
                                       └─ ear.rewrite(reply)       claude -p --model haiku: the reply for the ear
                                     ─► voicer (Kokoro over HTTP, first sentence first) ─► cache/audio/<key>.wav
                                     ─► player (pw-play / paplay / aplay; pause, seek, speed, words lit)
```

- **One process, a few threads**: the follower (new turns), the preparer (model calls; the Teacher and the rewrite
  of a turn run side by side), the voicer (one at a time, Teacher, You, Reader in order; a long line voiced first
  sentence first so it plays sooner), and the main loop (keys, the screen, playing).
- **Kokoro** is a child process (`kokoro/kokoro_service.py`, run by its own Python): the model loads once and stays
  warm. If a Kokoro service already answers on the port, it's used as it is. It stops when sayit-session quits.
- **The model** is `claude -p` with no tools, no session kept, in a neutral folder: Claude Code is the one thing
  needed besides `uv`. The rewrite's instructions are `prompts/reader.md` (verbosity 0 to 3, from Sayit); the
  Teacher's are `prompts/teacher.md` (the English trainer's rubric: levels 0 to 3, one point per turn, repeats
  become lessons; `<verbosity>` 0 to 3 sets how long it talks, never what it judges).
- **Your words are never given to the rewrite**: asked to voice a request, a model answers it. The Teacher reads
  them only to judge the English, and returns JSON; a corrected message that strays too far from yours is not used.
- **Caches** (`~/.local/share/sayit-session/cache/`): recordings by (voice, speed, text), rewrites and the Teacher's
  verdicts by everything that went into them. Nothing is voiced or asked twice.
- **History**: replies already there when you attach are prepared and voiced only when you go to them. What was
  prepared is kept per session (`sessions/<id>.jsonl`: rewrites and the Teacher's verdicts), so a restart shows
  and plays it at once, without asking a model again (the user, 2026-12-11).

## 4. Settings

`~/.config/sayit-session/settings.toml`, written with comments on the first run; `--preset NAME` reads
`~/.config/sayit-session/presets/NAME.toml` (or a path), laid over the global file key by key; flags over both.
`sayit-session settings` prints what's in effect and where each value comes from; `sayit-session set KEY VALUE`
writes one into the global file, its comments kept (SES-28).

```toml
[read]
model = "haiku"         # the model that rewrites replies for the ear ("none": read as written)

[verbosity]             # how much each says: 0 the fewest words · 1 brief · 2 as described · 3 more descriptive
reader = 2              # 0 headline · 1 brief · 2 faithful · 3 explained
teacher = 2             # how long the Teacher talks; never what it corrects

[roles]
you = false             # your messages said too (--you)
teacher = false         # the Teacher (--teacher)

[teacher]
model = "haiku"

[voices]                # engine:voice@speed; each role may use another engine
reader  = "kokoro:af_heart@1.0"
you     = "kokoro:am_michael@0.9"
teacher = "kokoro:bf_emma@1.0"

[engines.kokoro]        # one section per engine
port = 31632            # the Kokoro service's port
device = "auto"         # auto | cpu | cuda
models = ""             # a folder with kokoro-v1.0.onnx and voices-v1.0.bin (default: the data folder's)

[player]
speed = 1.0
audio = ""              # the command that plays a WAV (default: chosen by the sound server)
```

## 5. Left out, on purpose (for now)

Programs, rooms, lessons, the HTTP API and the dashboard, exports, stats, the aligner (words are lit by an estimate
from the text), following a folder's new sessions on their own (c picks another session). Voicing your message as
soon as you send it, before Claude replies, is a natural next step.
