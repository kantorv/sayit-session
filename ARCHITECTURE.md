# sayit-session: architecture

How sayit-session is built, as it is in 0.1.0: what runs, how a reply travels from Claude Code's transcript to your
ears, the code's modules, the screen, and where to change what. The *why* is [DESIGN.md](DESIGN.md); how to use it
is [README.md](README.md); how to work on it is [CLAUDE.md](CLAUDE.md); the backlog is [KANBAN.jsonl](KANBAN.jsonl).

**Contents.** 1 In one paragraph · 2 Processes and threads · 3 A reply, step by step · 4 The modules · 5 Data · 6 The
screen · 7 Keys · 8 Settings and folders · 9 Tests · 10 Where to change what

---

## 1. In one paragraph

You run `sayit-session` in a terminal next to Claude Code. It starts the Kokoro voice service (a child process with
its own Python), lets you pick a session, and follows that session's transcript file. Each finished reply becomes a
**turn** of up to four **lines**: You (your message as you wrote it), the Teacher (your English, judged by Haiku),
Corrected (your message corrected, in your voice, when there was something to correct) and the Reader (Claude's
reply, rewritten for the ear by Haiku). The lines are voiced by Kokoro, kept
in a cache, and played by the **deck** (pw-play / paplay / aplay), drawn as a full-screen transcript with the line
playing lit and its words running as they're said. Nothing in Claude Code is touched: the transcript is only read.

## 2. Processes and threads

| What | Runs as | Does |
|---|---|---|
| `sayit-session` | your Python (3.11+, standard library only) | everything below, in one process |
| an engine's service (Kokoro) | child process, one per engine the voices use: `<data>/runtime/kokoro/bin/python kokoro/kokoro_service.py --port 31632` | holds the voice model warm; `POST /speak` → WAV. Started at launch (or one already on the port is used), stopped at quit |
| `claude -p --model haiku` | a short child process per question, no tools, no session kept, in the temp folder | the rewrite for the ear, the Teacher's verdict |
| the audio command | a child process per recording played | plays one WAV; pausing kills it and resuming starts it from the position |

Inside the process:

| Thread | In | Does |
|---|---|---|
| main | `player.Deck.run` | reads keys, applies events, moves through the playlist, draws the screen (10 a second) |
| engine start | `cli.run` | `Engines.start()` (a thread per engine, then each voice checked against its engine), then an `_engine` event |
| follower | `transcript.Transcript.start` | `last_message.follow` on the file; each finished turn → `Reader.on_record` (which prepares it here, so a slow model delays only new turns) |
| Teacher | `core.Reader._prepare` | the Teacher's question, side by side with the rewrite |
| voicer | `core.Reader._voicer` | voices new turns' lines in order; a long line in parts, first sentence first |
| deck worker | `player.Deck.worker` | voices a line the deck needs now (history, another speed) |
| prefetch | `player.Deck.prefetch` | voices the next two lines while one plays |

They meet in the turn and segment dicts (shared, guarded by `Reader.lock` where it matters) and in one events queue
(`View.events`) read only by the main thread, the only thread that writes to the terminal.

## 3. A reply, step by step

```
Claude Code writes ~/.claude/projects/<folder>/<session>.jsonl
  └─ follower: last_message.follow → a record {id, text, said, time, session}
       └─ Reader.on_record → make_turn: segments by the switches (you? teacher? corrected? reader)
            ├─ event "preparing"
            ├─ prepare: ┬ teacher.check(said)   → verdict {level, type, teacher, others, corrected, you, strayed}
            │           └ ear.rewrite(reply)    → the reply for the ear
            ├─ submit: each line queued → voicer → Kokoro → <cache>/audio/<key>.wav (parts first)
            └─ event "turn" → Deck.add_turn → plays (live: at once, if waiting at the end)
```

1. **The record.** `transcript/last_message.py` (copied from Sayit, the only code that knows the format) yields a
   record when a turn ends (`stop_reason: end_turn`, then `turn_duration` or 1.5 s of quiet). `said` is your message
   cleaned (`clean_prompt`: no slash-command noise). Claude Code writes events as user entries too (a background
   agent finishing, a subagent reporting back, the session going on by itself): `origin_of` tells them apart, and
   such a turn has `said` "" and `event` (`event_text`, its first paragraph), shown as a dim "system" row, not
   said, not judged.
2. **The turn.** `make_turn` fixes which lines it has from the switches at that moment (`u`, `e` act from the next
   turn): You with `u`, the Teacher with `e`, Corrected with both, the Reader always. Until prepared, the Reader's
   text is the reply cleaned (`ear.speakable`); You's is your words from the start; Corrected's is empty.
3. **Preparing.** The rewrite and the Teacher run side by side (`claude -p`, about 4 s together). Each answer is
   cached by a key of everything that went into it (model, instructions, input). A failed rewrite reads the reply as
   written; a failed Teacher is silent; both leave a warning on the turn.
4. **The Teacher's verdict** (`teacher.py`, `prompts/teacher.md`): JSON. Level 0 says nothing (unless an upgrade);
   one point per message, the other fixes in `others` (shown, not said). The Corrected line says `corrected` only
   when there was a mistake and it's close to what you wrote (`difflib` ratio ≥ 0.6); else it's silent (and
   `strayed` when it wasn't close). Corrected is voiced in your voice (`core.VOICE`). Pasted code blocks and quoted lines
   (`>`) are replaced by placeholders, `[code]` and `[quote]`, before anyone reads your words (`ear.mark_pasted`):
   shown on screen (a segment's `shown`), kept in place by the Teacher, left out of speech (`ear.spoken`: a pause). The types already
   made (`Reader.seen`) go back to the Teacher: a repeat becomes a lesson.
5. **Voicing.** `Reader.recording(text, spec)` → `<cache>/audio/<sha(voice, speed, text)>.wav`, one lock per key
   so two threads never voice the same thing. A long line (≥ 160 characters) is voiced first sentence first, then in
   300-character parts (`core.parts_of`); the deck can start the first part while the rest are voiced; the parts are
   joined into the line's own recording for replays.
6. **Playing.** The deck loads a line's recording (or its parts as they come), plays it, and moves on. A silent line
   (a Teacher with nothing to say) is skipped. Another speed is voiced again (`Reader.voice(seg, speed=…)`) and the
   deck carries on from the same point of the text.

**History.** At attach, the session's earlier replies become turns. What was prepared for them before is restored
from `sessions/<id>.jsonl` (`Reader.restore`, in order, so the Teacher's memory of your mistakes is rebuilt), where
the settings still match (the rewrite's model and verbosity, the Teacher's model and verbosity); a line whose recording is in the
cache is marked voiced. The rest is prepared (models) and voiced only when the deck reaches it, or the prefetcher
does (two lines ahead of the one playing): `_prepare` asks only for what's missing (a rewrite at a new verbosity, a
Teacher switched on later or at a new verbosity). Starting at the
end, the prefetcher starts past the history, so nothing is asked until you go back.

## 4. The modules

| Module | Does | Notes |
|---|---|---|
| `cli.py` | the command and subcommands, `choose` (a folder, this one by default, or a session id), the session picker (a folder's sessions, or every folder's with `--all`; `-y` or no terminal: the newest), `View` (the banner, events, the switch keys), `run` (the loop: pick → attach → play → maybe pick again), `cmd_init` (the first run; `numbered_choice` without a terminal), `cmd_engines`, `cmd_voices` (`voices list [ENGINE]`; `pick_voices`: `voices pick [ENGINE]`, only that engine started (`which_engine` asks without one), the choices written with `set_value`; `play_voices`: `voices --play`, a sample per voice through the deck's audio command, nothing played if one can't be said) | `show_turn` prints turns when the output isn't a terminal |
| `core.py` | `Reader`: attach, turns, prepare, voice, the voicer | segment audio status: none · queued · voicing · ready · failed · silent |
| `player.py` | `Playback` (one WAV, pause/seek by restarting), `Deck` (the playlist, keys, jobs, prefetch, line states, the bar), `Keys`, `estimate`/`ticker` | copied from Sayit; its backend is `Reader` (`voice`, `audio_path`), not HTTP |
| `picker.py` | `Menu` (a list's focus and scrolling), `Checklist` (init's engines), `VoicePicker` (one engine's voices for each role, the roles as tabs, autoplay: keys in, lines out), `Sampler` (a sample voiced and played in the background; its state and the audio command's failure shown), `show` (a picker on the alternate screen) | `sayit-session voices pick`; init's voices step (SES-35) |
| `screen.py` | `TranscriptDeck`: the full-screen frame (`rows`, `window`, `frame`, `draw`) | only changed rows are written; the alternate screen |
| `transcript/` | `list_sessions`, `find_transcript`, `Transcript` (history, follow) | `last_message.py` is the only code that knows Claude Code's JSONL |
| `ear.py` | `speakable`, `your_words`, `ask` (`claude -p`), `rewrite` | `SAYIT_SESSION_CLAUDE` names the command |
| `teacher.py` | `check`, `parse`, `settle` | |
| `tts.py` | `Engine` (start, health, options, voices, problem, synthesize), its kinds in `KINDS` (`Kokoro`: `launch`, `auto_device`), `Engines` (a session's, by name), `Spec` (engine:voice@speed), WAV helpers | every engine's service speaks the same protocol: `GET /health`, `/options`, `POST /speak` |
| `kokoro/kokoro_service.py` | the Kokoro service | run by its own Python; imports nothing of ours |
| `qwen/qwen_service.py` | the Qwen service: Qwen3-TTS 0.6B CustomVoice, `stretch` (WSOLA) for the speed | run by its own Python (qwen-tts, torch); imports nothing of ours |
| `setup.py` | per engine (`SETUPS`, `STATUS`): model files (linked or downloaded, checksums), the environment (uv), a test sentence; `Report` (lines, a bar, a spinner), `watch` (a command run while its folder's size is shown); for init: `ENGINES` (what each takes), `gpu`, `free_disk`, `recommend`, `machine` (the checks) | |
| `storage.py` | `AudioIndex` (which recordings are a session's), `survey` (the room by kind and by session), `folder_room` (hard links told apart), `plan` and `clean` (what a clean removes, then removing it), `hold` and `only_us` (the locks between playing and cleaning) | `sayit-session storage`, `clean`; the design, and what's not built yet: STORAGE-MODEL.md |
| `settings.py` | defaults, the global file, presets, flags; types checked (a voice parsed as `engine:voice@speed`); names of two or three parts (`engines.kokoro.port`: `get`, `put`, `flat`); `set_value` (`sayit-session set`), comments kept | |
| `paths.py` | every folder, each movable by a variable | |
| `prompts/` | `reader.md` (the rewrite, verbosity 0–3, from Sayit), `teacher.md` (the rubric; `<verbosity>` 0–3: how long it talks) | package data |

## 5. Data

`<data>` is `~/.local/share/sayit-session`:

| Path | Holds |
|---|---|
| `models/kokoro/` | `kokoro-v1.0.onnx`, `voices-v1.0.bin` (hard links to files already on the machine when setup found them) |
| `runtime/kokoro/` | Kokoro's Python environment; `variant.txt`: cpu or gpu |
| `models/qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice/` | Qwen's model, from Hugging Face (setup qwen) |
| `runtime/qwen/` | Qwen's Python 3.12 environment (qwen-tts, torch); `variant.txt`: cpu or gpu |
| `cache/audio/<key>.wav` | every recording, by (engine, voice, speed, text) |
| `cache/rewrites/<key>.txt` | the rewrites for the ear |
| `cache/teacher/<key>.json` | the Teacher's verdicts (before `settle`) |
| `sessions/<session id>.jsonl` | what was done for each turn of a session: its rewrite (with the model and verbosity) and the Teacher's verdict (with its model and verbosity); a line per prepared turn, the last one wins (`core.SessionStore`) |
| `sessions/<session id>.audio.jsonl` | the recordings made or used for a session, a line each: whole, part or another speed (`storage.AudioIndex`, written by `Reader.list_recording`) |
| `sessions/<session id>.lock`, `running.lock` | held (flock) by a running sayit-session, `Reader.attach` to `detach`: a clean keeps off |
| `logs/<engine>.log` | an engine's service's output (`kokoro.log`) |

Nothing is deleted by itself: `sayit-session storage` shows the room it takes, `sayit-session clean` removes it. A
recording's modified time is when it was last made or heard (`Playback.play` touches it). The turns themselves aren't stored: the transcript is the
record, read again at each attach; `sessions/` keeps only what preparing them found.

## 6. The screen

```
╭─ sayit-session 0.1.0 ─────────────────────────────╮   View.lines(): session, engine, reading, switches
│ session  …   engine  …   reading  …   switches     │
╰────────────────────────────────────────────────────╯
●  16:29  You        Let's try this one, but make…     rows(): one per line; time on a reply's first row
❚❚         Teacher    …we say explain it to me, not…    the line in focus: lit, its words running
–          Corrected  ✓ nothing to correct               icons: ● voiced ○ not yet ⋯ preparing ◌ voicing
○          Reader     Yes. XState already allows…              ▶ playing ❚❚ paused – nothing to say ✗ failed
─────────────────────────────────────────────────    a dim line between two replies
                      also fixed: …                     rows with no line (others, warnings, you wrote)
  a new reply: preparing it…                            the note line (Deck.say), 12 s
❚❚ PAUSED · turn 4/4 · You · 0:01/0:10 · 1.0×  keys     Deck.status_line(words=False)
```

`Deck.line_state(n)` decides a line's state (shown as an icon on its row, `Deck.STATES`; in words only in the bar): from the playback for the line loaded (playing, paused, ready), else
the turn's `preparing` flag, the segment's audio status, or a deck job for it. The list scrolls so the line in focus
sits a third from the top (`window`); with nothing playing it shows the end. Wide characters count two columns.

**Two views** (`x`, `TranscriptDeck.expanded`): collapsed, a row per line cut with … (the line playing shows its
words running in the row, `Deck.ticker_line`); expanded, each line's whole text wrapped at words under its role
(`wrap_words`, paragraphs kept, `row_lines`), the line playing with its words lit in place (`current_word`: the
recording's estimated word times, offset by the earlier parts when a long line plays in parts) and the list scrolled
to keep the word being said in view. A row shows more than it says (the Teacher's tag, `[quote]`, `[code]`): the word said is matched into the row past
them (`shown_index`).

## 7. Keys

Handled in `Deck.key` (playing) and `View.on_key` (the switches, which sees each key first): space pause/resume (or
why it can't) · ↑ ↓ lines · ← → sentences (`Deck.sentence`, times from `estimate`; a colon ends a sentence too) · n p
turns · Home End · j l 10 s · + − speed · r again · x expand/collapse · y s your message, the corrected one when there's one (slower) · t the Teacher · w words · u e the
switches · c another session · ? keys · q quit.

## 8. Settings and folders

`settings.resolve(preset, overrides)`: `DEFAULTS` ← `~/.config/sayit-session/settings.toml` (written with comments on
first run) ← the preset (`presets/NAME.toml` or a path) ← flags. Each value keeps its source (`sayit-session
settings`). Variables: `SAYIT_SESSION_CONFIG`, `SAYIT_SESSION_DATA`, `SAYIT_SESSION_CLAUDE_PROJECTS`,
`SAYIT_SESSION_CLAUDE` (the claude command), `SAYIT_SESSION_PLAYER` (the audio command).

## 9. Tests

`.venv/bin/pytest`, about 2.5 s, no GPU, no network, no real model. `tests/conftest.py` moves every folder into the
test's tmp path and fakes: a transcript writer (`Transcript.turn`), a `claude` script (the Teacher's verdicts from a
JSON file, the rewrite as "For the ear: …", a log of calls, a switch to fail), an engine (`FakeEngine`), an engine's HTTP
service (`FakeKokoro`, its voices and speed range settable). The deck is driven without a terminal (`NoKeys`, `status=False`) and frames are checked as
text (`TranscriptDeck.frame`).

## 10. Where to change what

| To change | Look in |
|---|---|
| how a reply is said (lists, code, verbosity) | `prompts/reader.md` |
| what the Teacher corrects and how | `prompts/teacher.md`; the checks after it in `teacher.settle` |
| how much each says (verbosity 0–3) | `settings.py` (`[verbosity]`), `prompts/reader.md`, `prompts/teacher.md` (its Verbosity section) |
| which lines a turn has, their order | `core.Reader.make_turn` |
| what the transcript yields | `transcript/last_message.py` (and its records in `transcript/__init__.record`) |
| keys | `player.Deck.key`, `cli.View.on_key`; the help in `cli.KEYS_HELP`, the hints, README |
| the screen | `screen.py` (rows, frame), `cli.View.lines` (the banner), `player.Deck.status_line` |
| what's kept on disk, the room it takes | `storage.py`, `cli.cmd_storage`, `cli.cmd_clean`; STORAGE-MODEL.md |
| a setting | `settings.DEFAULTS`, `TYPES`, `GLOBAL_TEXT`, `check_value`; DESIGN.md §4 |
| the voice engine | `tts.Kokoro`, `kokoro/`, `tts.Qwen`, `qwen/`, `setup.py` |
| the package, releases | `pyproject.toml` (its `version` line: CI's), `.github/workflows/`, `tests/test_packaging.py`, RELEASING.md |
| another engine | a service speaking the protocol (`<name>/<name>_service.py`, imports nothing of ours), a kind in `tts.KINDS` (`launch`), its setup in `setup.SETUPS`/`STATUS`, `[engines.<name>]` in `settings.DEFAULTS`/`TYPES`/`GLOBAL_TEXT` |
