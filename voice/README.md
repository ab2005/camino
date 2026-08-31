# micclaude

Listens to your microphone, transcribes everything locally, and forwards a
question to **Claude Code** only when you address it by name. The reply is
printed and spoken back.

```
  · the integration tests are timing out again
  · hey claude, what usually causes that here?

▸ asking Claude: what usually causes that here?
◂ Most likely the test database container isn't up yet — the suite waits 5s...
```

Nothing is sent anywhere until a wake word is heard. The rest of the
conversation is transcribed on your machine and stays there.

## How it works

```
microphone ──► segmenter ──► transcriber ──► trigger ──► Claude Code CLI ──► speech
 sounddevice   VAD, silence   faster-whisper  "hey        claude -p           say /
               boundaries     (local)         claude..."  --output-format json espeak
```

1. `audio.py` cuts the stream into utterances at silence boundaries, so the
   transcriber only ever sees whole phrases.
2. `transcribe.py` turns each phrase into text (locally by default).
3. `trigger.py` decides whether you were talking *to* Claude or merely near it.
4. `claude_client.py` runs `claude -p` headlessly and reuses the session id, so
   spoken follow-ups keep their context.
5. `tts.py` speaks the answer with whatever the OS already provides.

## Install

```bash
cd voice
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

You also need the [Claude Code CLI](https://claude.com/claude-code) on your
PATH, already logged in (`claude` once, interactively).

PortAudio is required by `sounddevice`:

| Platform | Install |
| --- | --- |
| macOS | `brew install portaudio` |
| Debian/Ubuntu | `sudo apt install libportaudio2` |
| Windows | bundled with the wheel |

Text-to-speech uses `say` on macOS, `espeak-ng` or `spd-say` on Linux, and
SAPI on Windows. If none is present, replies are printed only.

## Run

```bash
python -m micclaude                      # start listening
python -m micclaude --list-devices       # find your microphone
python -m micclaude --device 2 -v        # pick one, show what's happening
python -m micclaude --text               # type instead of talk (no mic needed)
python -m micclaude --dry-run            # show what would be asked, ask nothing
```

Then talk. Say **"claude, ..."** or **"hey claude, ..."** to ask something:

- `hey claude, what does this stack trace mean?` — asks immediately.
- `claude` — arms; whatever you say next is the question.
- `never mind` — cancels a pending question.

Everything else you say is transcribed, logged, and ignored.

## Giving Claude your project

By default Claude runs in the current directory. Point it at a repository and
let it read files:

```bash
python -m micclaude \
  --claude-dir ~/code/my-project \
  --claude-model claude-sonnet-5
```

Then: *"claude, why does the login test fail?"*

Claude Code will ask for permission before using tools, and those prompts are
invisible over a voice link. For hands-free use, either restrict it to
read-only tools or allow edits explicitly, in `micclaude.toml`:

```toml
[claude]
working_dir = "~/code/my-project"
allowed_tools = ["Read", "Grep", "Glob"]   # answers questions, changes nothing
# permission_mode = "acceptEdits"          # or let it write, if you trust it
```

Grant only what you are willing to have triggered by a misheard sentence.

## Configuration

Command line flags cover the common cases (`--help` lists them). For anything
else, copy `micclaude.example.toml` to `./micclaude.toml` or `~/.micclaude.toml`;
it documents every setting. `--print-config` shows the resolved result.

Useful knobs:

| Setting | Why you'd change it |
| --- | --- |
| `transcribe.model` | `tiny.en` for speed on a laptop, `small.en`/`medium` for accuracy |
| `audio.silence_ms` | Raise it if you are cut off mid-sentence |
| `audio.energy_threshold` | Raise it in a noisy room (fallback detector only) |
| `trigger.wake_words` | Call it something else entirely |
| `trigger.require_prefix` | Require "hey claude", never a bare "claude" |
| `claude.include_context_lines` | How much of the recent transcript Claude sees |
| `transcript_file` | Keep a JSON-lines log of everything heard |

## Accuracy notes

Whisper spells names inconsistently, so `cloud`, `claud`, `clawed` and `clod`
count as the wake word, and near-misses are matched within one edit. Similar
but distinct words (`loud`, `clouds`, `claudia`) deliberately do not trigger.
Setting `transcribe.initial_prompt` to a sentence containing the name biases
the decoder and helps further.

If `webrtcvad` is installed it is used for speech detection; otherwise a plain
energy threshold takes over, which is more easily fooled by fan noise — lower
`audio.energy_threshold` if phrases are missed, raise it if silence triggers.

## Tests

No test dependencies; everything runs on the standard library.

```bash
cd voice && python -m unittest discover -s tests -t .
```

The audio, trigger and CLI layers are covered with synthetic frames and a stub
`claude` executable, so the suite needs neither a microphone nor an API key.
