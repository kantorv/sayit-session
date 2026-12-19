# sayit-session: the storage model

What sayit-session keeps on disk, under which keys, how one line ends up as several recordings (parts, speeds), how
much it takes, and how to see and clean it: per session or globally. Sections 1 to 6 describe how it works now
(0.1.0, `development` on 2026-12-11); sections 7 to 9 are the design of what's missing (the `storage` and `clean`
commands, the per-session index they need), not built yet (KANBAN SES-15).

**Contents.** 1 Where things live · 2 What's kept, by kind · 3 Recordings: one key per voice, speed and text · 4
Parts and speeds: several records for one line · 5 The session record · 6 What it costs · 7 What a cleanup needs ·
8 The commands · 9 Building it

---

## 1. Where things live

| Folder | Variable | Holds |
|---|---|---|
| `~/.config/sayit-session/` | `SAYIT_SESSION_CONFIG` | `settings.toml`, `presets/*.toml`: yours, never cleaned |
| `~/.local/share/sayit-session/` (`<data>`) | `SAYIT_SESSION_DATA` | everything below |
| `~/.claude/projects/<folder>/<session>.jsonl` | `SAYIT_SESSION_CLAUDE_PROJECTS` | Claude Code's transcripts: only read, never written or cleaned |

```
<data>/
├── models/<engine>/        kokoro/: kokoro-v1.0.onnx, voices-v1.0.bin      setup        354 MB (hard links here)
├── runtime/<engine>/       each engine's Python environment (kokoro/)      setup        153 MB (Kokoro's)
│                           qwen/: Python 3.12, qwen-tts, torch (SES-33)    setup qwen   6.2 GB
├── models/qwen/…           Qwen3-TTS-12Hz-0.6B-CustomVoice                 setup qwen   2.4 GB
├── cache/
│   ├── audio/<key>.wav     every recording                                 voicing      429 MB after one day
│   ├── rewrites/<key>.txt  replies rewritten for the ear                   the model    116 kB
│   └── teacher/<key>.json  the Teacher's verdicts                          the model    200 kB
├── sessions/<id>.jsonl     what preparing found, per session               preparing    a few kB each
└── logs/<engine>.log       each engine's service's output (kokoro.log)     the engine   grows slowly
```

Sizes measured on the development machine on 2026-12-11, after a day of use on one long session.

## 2. What's kept, by kind

| Kind | Made by | Key | Primary or derived | Lost, it costs |
|---|---|---|---|---|
| model files | `setup` | file name, checked by size and SHA-256 | derived (downloadable, or linked) | a 350 MB download, or a relink |
| runtime | `setup` (uv) | — | derived | a minute of `uv pip sync` |
| recordings | `core.Reader.recording`, `_voicer` | `audio_key(text, voice, speed)` | derived | voicing again: 1.5 to 5 s a line on a CPU |
| rewrites | `ear.rewrite` | `ear.key("rewrite", model, verbosity, instructions, input)` | derived | a model call (2 to 4 s, and its cost) |
| verdicts | `teacher.check` | `ear.key("teacher", model, instructions, input)`; the input holds the session's mistake types so far and the Teacher's verbosity | derived | a model call |
| session records | `core.Reader.remember` | the session id; a line per turn id | derived, but the only place a verdict is found again after a restart (its cache key depends on the session's history) | the Teacher asked again for every reply |
| logs | Kokoro | — | — | nothing |

**The transcript is the record.** Turns themselves are never stored: each attach reads Claude Code's transcript
again. Everything sayit-session keeps can be made again from it, at a cost in time and model calls. Claude Code
removes transcripts after its cleanup period (30 days by default); then the session can't be attached any more, and
whatever sayit-session kept for it is only taking room.

**Keys are content hashes**, so nothing is made twice: the same text in the same voice at the same speed is one
file, whichever session or turn asks for it; the same reply rewritten at the same verbosity is one rewrite. The flip
side: a file doesn't know who uses it (section 7).

## 3. Recordings: one key per voice, speed and text

```python
audio_key(text, spec) = sha256(f"{spec.engine}\0{spec.voice}\0{spec.speed:g}\0{text}").hexdigest()[:20]
```

- **The engine, voice and speed** come from the settings (`[voices] reader = "kokoro:af_heart@1.0"`, `you =
  "kokoro:am_michael@0.9"`, `teacher = "kokoro:bf_emma@1.0"`; Corrected speaks in You's voice). Another engine's
  recording of the same words is another key (SES-31; Kokoro's keys are the ones it had before). Changing a voice or its speed in the settings makes
  new keys: the old recordings stay, unused.
- **The text** is what's said: the rewrite for a reply, your words without `[quote]`/`[code]` for You, the
  Teacher's words. A new rewrite (another verbosity, another model) makes new keys too.
- **The format** is Kokoro's (and Qwen's): WAV, mono, 16-bit, 24 kHz, about 48 kB per second of speech, uncompressed.
- Written through `<key>.part`, then renamed: a crash never leaves a half file under a real key. One lock per key
  (`Reader.key_locks`): the voicer, the player's worker and the prefetcher never voice the same key at once.
- Nothing else is stored with a recording: no text, no session, no date but the file's own times.

## 4. Parts and speeds: several records for one line

One line on screen can be several files on disk. Two things multiply them.

### Parts (a new line, voiced to play sooner)

A new reply's line of 160 characters or more is voiced in parts (`core.parts_of`): the first sentence alone (it
starts playing while the rest is voiced), then the rest packed into parts of about 300 characters. Each part is a
recording of its own (its own text, so its own key). When the last part is done, the parts are joined (0.25 s of
silence between them) into the line's **whole** recording, under the key of the whole text; that's what a replay, a
seek or a restart uses.

```
line "First sentence. Second … Ninth."  (900 characters)
  part 1  key(first sentence)                   played at once
  part 2  key(sentences 2–4)                    played next
  part 3  key(sentences 5–9)
  whole   key(the whole text)  = parts joined    used from then on
```

So a long line is kept **twice** (its parts, then its whole). Lines from the history, voiced when you go back to
them, are voiced whole at once (no parts).

### Speeds (+ and −)

The player's speed is a tempo (0.5× to 2.0×) laid on each voice's own speed. A line at another tempo is voiced
again (`Reader.voice(seg, speed=voice speed × tempo, rounded to 0.01)`): another key, a full recording of its own.
The player keeps which recording it used for each (line, tempo) in memory (`Deck.variants`) for the run; on disk
every tempo you've listened at stays, one file per line per tempo. At 1.3×, everything you hear is a second copy
of what was voiced at 1.0× (the voicer and the history voice at 1.0× first, then the player asks for 1.3×).

### In short, for one line

| What | Files |
|---|---|
| a short line, heard at 1.0× | 1 |
| a long new line, heard at 1.0× | parts (2 to 5) + 1 whole |
| a long new line, heard at 1.3× | parts + whole at 1.0×, + 1 at 1.3× |
| the same, after changing the voice | all of the above again, under new keys |

## 5. The session record

`<data>/sessions/<session id>.jsonl`, one JSON line each time a turn is prepared (`core.SessionStore`):

```json
{"turn": "<the reply's transcript entry id>",
 "rewrite": {"model": "haiku", "verbosity": 2, "text": "…"},
 "verdict": {"level": 2, "type": "tense", "teacher": "…", "others": ["…"], "corrected": "…", "you": "…",
             "strayed": false},
 "teacher_model": "haiku", "teacher_verbosity": 2}
```

- **Append only, the last line for a turn wins**: preparing a turn again (another verbosity) adds a line. A line cut
  short by a crash is skipped when reading.
- **Restored at attach**, turn by turn in order (`Reader.restore`): the rewrite if its model and verbosity are the
  ones in effect, the verdict if its model and verbosity are (SES-34: kept rewrites from before the 0 to 3 scale were
  cleared from the data folder once, and the verdicts from then given their verbosity, 2); the Teacher's memory of the session's mistake types is rebuilt as
  the verdicts are applied. A line whose recording exists (section 3, at the voice's own speed) is marked voiced.
- It holds **no audio keys**: what was voiced is found by computing the keys again from the texts and the current
  voices. Recordings at other speeds, parts, and recordings made with other voices can't be found from it.

## 6. What it costs

On the development machine, after one day on one long session (2026-12-10 to 11): 390 recordings, 448 MB, 155
minutes of speech. At 48 kB a second:

| Listening | Recordings, about |
|---|---|
| an hour of speech | 170 MB |
| the same, also heard at another speed | 340 MB |
| long replies (parts kept with the whole) | up to twice that |

Text is negligible: rewrites, verdicts and session records together are under a megabyte. The models and the
runtime are a fixed 500 MB for Kokoro (the model files are hard links when setup found them on the machine: they
take no room twice, but a cleanup must never delete through them, section 8), and 8.6 GB more with Qwen (`setup
qwen`, SES-33: its model 2.4 GB, its environment with torch 6.2 GB).

**Nothing is ever deleted today.** The recordings grow with every hour you listen, every speed you try, every voice
you change.

## 7. What a cleanup needs

To clean **one session**, we must know which recordings are its own. Today nothing says so (sections 3 and 5): the
keys are content hashes, shared across sessions when the text is the same, and the session record holds texts, not
keys. Computing the keys again from the texts finds only the recordings at the current voices' own speeds.

**The per-session audio index** (to add): `<data>/sessions/<id>.audio.jsonl`, a line per recording made or used for
the session:

```json
{"key": "1c64…", "turn": "<id>", "speaker": "reader", "voice": "af_heart", "speed": 1.3,
 "kind": "whole | part | tempo", "bytes": 481234, "at": "2026-12-11T01:02:03"}
```

- Written by `Reader.recording` (and the voicer for parts), when a recording is made **or found in the cache** for
  this session: so two sessions sharing a file both list it.
- `kind` says why it exists: `whole` (a line at its voice's speed), `part` (a piece of a long new line; its whole
  is listed too once joined), `tempo` (another speed).
- **Last heard**: when the player plays a recording, it touches the file (`os.utime`): the file's modified time is
  when it was last made or heard, which an age-based cleanup goes by.

With it, a recording is:

| State | Meaning | A per-session clean | A global clean |
|---|---|---|---|
| owned | listed by this session only | deleted | deleted when its rule says so |
| shared | listed by this session and others | kept (only this session's index line goes) | by its rule |
| orphan | listed by no session (made before the index existed, or its sessions were cleaned) | — | deleted |
| redundant | a `part` whose `whole` exists | deleted | deleted |

Recordings made before the index exists are orphans to it: a global clean is what removes them (section 8).

## 8. The commands

### Seeing the state: `sayit-session storage`

What it would print (the totals are this machine's on 2026-12-11; the split by kind and by session is made up, since
nothing records it yet):

```
$ sayit-session storage
data      ~/.local/share/sayit-session
models    354 MB  (linked from ~/projects/talking-head.dev/talking-head-tts/models/kokoro: not counted twice)
runtime   153 MB  (cpu)
audio     429 MB  390 recordings · 155 min of speech
          by kind: whole 230 MB · parts 120 MB (redundant: 96 MB) · other speeds 79 MB
          orphans 429 MB (made before the index)
text      0.3 MB  rewrites 27 · verdicts 49 · session records 1

sessions (by room taken)
  491c10ed  Jira SDLC lead handover …   ~/src/skills-dev/jira-sdlc   20 replies   312 MB  last heard 2 h ago
  cc000000  Real check                  /tmp/x                         3 replies     2 MB  last heard 1 d ago  (transcript gone)

$ sayit-session storage 491c10ed
  20 replies · 17 prepared · 61 recordings, 312 MB
  at 1.0×  41 recordings 198 MB · at 1.3×  14 recordings 79 MB · parts 6 recordings 35 MB (all redundant)
  shared with other sessions: 2 recordings, 0.4 MB
```

`(transcript gone)`: Claude Code removed the session's transcript; what's kept for it can't be used any more.

### Cleaning: `sayit-session clean`

Every form says what it will remove and how much, and asks; `--yes` skips the question, `--dry-run` only says.

| Command | Removes | Keeps |
|---|---|---|
| `clean SESSION` | the session's own recordings, its index, its record | shared recordings; everything of other sessions |
| `clean SESSION --audio` | the session's own recordings and its index | its record: verdicts and rewrites come back at once, lines are voiced again when heard |
| `clean --gone` | everything kept for sessions whose transcript Claude Code removed | the rest |
| `clean --redundant` | every `part` whose `whole` exists | — |
| `clean --speeds` | every `tempo` recording (another speed than the voice's own) | the recordings at the voices' speeds |
| `clean --older-than 14d` | recordings not made or heard for 14 days (by file time), and index lines naming them | the rest; records (text, tiny) |
| `clean --orphans` | recordings no session lists | — |
| `clean --all` | the whole cache (audio, rewrites, verdicts), every index and record | settings, presets, models, runtime |

Rules for all of them:

- **Never** the settings, the presets, the models or the runtime: those belong to `setup` (a future `setup
  --remove`). A model file that's a hard link is only ever unlinked by `setup --remove`, and that removes our link,
  not the file it shares with another folder.
- **Never** a transcript: they're Claude Code's.
- **Not while playing**: a clean run while a sayit-session is attached to that session refuses it (a lock file per
  running session: `<data>/sessions/<id>.lock`, with its process id); `--all` refuses while any runs.
- **Compaction**: a clean rewrites the session records it touches with only their last line per turn.

### Without asking: limits in the settings

```toml
[storage]
max_audio = "2 GB"       # past this, the recordings heard longest ago go first (at start, and once an hour)
drop_redundant = true    # a part is deleted as soon as its whole is joined and has played
keep_speeds = false      # other-speed recordings are deleted when the session is left (c, q)
```

`drop_redundant` alone halves the room long new replies take; `keep_speeds = false` stops the second copy that
listening at 1.3× makes.

## 9. Building it

In order, each with its tests (a tmp data folder, the fake engine; nothing touches the user's data):

1. **The index and last-heard times**: `Reader.recording` and the voicer write `sessions/<id>.audio.jsonl`; the deck
   touches a recording when it plays it. No behaviour changes.
2. **`sayit-session storage`** (global, and per session): read-only, from the folders, the indexes and the session
   records; `(transcript gone)` from `transcript.find_transcript`.
3. **`sayit-session clean`** with `--dry-run` first, then each scope; the lock file; compaction.
4. **`[storage]` limits**: `drop_redundant` and `keep_speeds` in the player and the voicer, `max_audio` at start.
5. Later, perhaps: recordings compressed (Opus or FLAC, a tenth to a half of the room) where `ffmpeg` is installed;
   the player would then need a command that plays them (`pw-play` and `paplay` play FLAC; `aplay` doesn't).
