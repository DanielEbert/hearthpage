# Voice Agent Home Project – Plan

Dec 6, 2026

## Goal and scope

Talk to an opencode agent on the home server (Minisforum UM890 Pro) from a web page on the MacBook Air, with phone support later. The agent owns that page. It writes and rewrites the page's HTML, CSS and TypeScript while you talk, and the page reloads after each edit. No new hardware is needed.

### Rule one: as simple as possible, as few lines as possible

- Write the least code that works. No frameworks, no bundler config, no database, no build step beyond one esbuild call.
- One file per part where possible. Targets: `shell.html` under 150 lines, `server.py` under 300 lines.
- Use what already exists. opencode's built-in file editing replaces custom display tools; a file watcher replaces a display protocol.
- Add a feature only when daily use shows it's missing. Security, phone support and noise filters wait until then.
- Keep `AGENTS.md` to a few lines. A good model keeps the page simple by itself.

### In v1

- Python backend (`server.py`) on the home network, opened directly on port 8000
- A fixed shell page: the agent's canvas fills the whole window, with a small talk dock floating in one corner
- Conversation mode, toggled with the dock's mic button
- Speech-to-text with MAI-Transcribe 2.5 through OpenRouter
- opencode V2 running as `opencode serve` and editing the canvas files directly
- The canvas reloads by itself when its files change
- Speech said while the agent is busy is queued; Stop cancels a run

**Later (TODO):** phone support, Tailscale and security, background-noise filters, push-to-talk on Space, spoken replies, wake word. See the Later (TODO) section.

**Out of scope:** room mic, physical display or buttons, local transcription, frontend frameworks.

## Architecture

Two processes run on the UM890 Pro. The browser shows the agent's canvas, with the talk dock floating on top.

```text
Laptop and server on the same home network; plain HTTP on port 8000

┌─ shell.html in the browser · never reloads ─────────────────────┐
│ ┌─ Canvas iframe · agent-owned ───────────────────────────────┐ │
│ │ Fills the whole window                                      │ │
│ │ Plain HTML, CSS, TypeScript                                 │ │
│ │ Reloads after every edit           ┌─ Talk dock (on top) ─┐ │ │
│ │                                    │ Mic, Stop, last line,│ │ │
│ │                                    │ queue                │ │ │
│ │                                    └──────────────────────┘ │ │
│ └─────────────────────────────────────────────────────────────┘ │
└───────▲──────────────────────────────────────────▲──────────────┘
        │ served as static files                   │ clips up; transcript, reload down
┌───────┴──────── Home server · Minisforum UM890 Pro ─┴────────────┐
│ ┌ agent/canvas/ files ┐  ┌ opencode serve (V2) ┐  ┌ server.py ──┐ │
│ │ index.html,         │◀─│ Works only inside   │◀▶│ Clips, queue│ │
│ │ style.css, app.ts   │  │ agent/              │  │ WebSocket,  │ │
│ │ Edited by the agent │  │ 127.0.0.1           │  │ watcher,    │ │
│ └─────────┬───────────┘  └─────────────────────┘  │ esbuild     │ │
│           │                                       └──▲───────▲──┘ │
└───────────┼──────────────────────────────────────────┼───────┼────┘
            └──── watches canvas/, esbuild, reload ────┘       │
                                               ┌───────────────▼────┐
                                               │ OpenRouter (cloud) │
                                               │ MAI-Transcribe 2.5 │
                                               │ Clip in, text back │
                                               └────────────────────┘
```

The shell never reloads, so the mic and the conversation survive every canvas edit. Audio leaves home only as speech clips sent to OpenRouter, and opencode is never exposed to the network.

## Key behaviours

The agent's canvas fills the window. The only fixed parts are the small dock floating over one corner and the server behind it.

| Behaviour | Rule |
| --- | --- |
| Talk dock | A small floating panel in the bottom-right corner, on top of the canvas: mic button with live state, Stop, the last transcribed line, and the number of queued messages. Collapses to just the mic button. |
| Canvas | A full-window iframe under the dock, showing `canvas/index.html`. The agent may use every pixel; the dock simply floats over it. |
| Page refresh | When a file in `canvas/` changes, the server compiles `app.ts` and sends `reload`. The shell reloads only the iframe, so the mic and the conversation keep running. |
| Conversation mode | Click the mic to open it, click again to close. It closes on its own after 60 s of silence. |
| Utterance end | The browser VAD ends an utterance after about 1 s of silence. Only speech is uploaded. |
| Merging | Utterances less than 1.5 s apart are joined before they go to the agent. |
| Agent busy | New utterances wait in a queue. When the run ends, everything queued goes out as one message, marked as said during the last run. |
| Stop | The dock's Stop button, or saying only "stop", cancels the run and sends the queue straight away. |
| Cancel queue | A queued message that is only "never mind" or "cancel that" clears the queue instead of being sent. |
| Sessions | One opencode session at a time. A new one starts after 10 minutes without activity. |
| Several clients | Every open browser tab gets the same dock state and the same reloads. |

Timings (1 s, 1.5 s, 60 s, 10 min) are starting values to tune in phase 2.

## Tech choices and APIs

Two processes run on the UM890 Pro as systemd services: `server.py` and `opencode serve`. The frontend is plain HTML, CSS and TypeScript with no framework.

| Part | Choice | Notes |
| --- | --- | --- |
| Backend | Python 3: FastAPI + uvicorn, httpx, watchfiles | One file, `server.py`. Serves the shell and canvas, takes clips, calls OpenRouter, keeps the queue, watches `canvas/`, runs the WebSocket. |
| Shell page | One `shell.html` with inline CSS and script | Never edited by the agent. Holds the mic, the VAD, the dock and the canvas iframe. |
| Canvas | `canvas/index.html`, `style.css`, `app.ts` | Owned by the agent. Plain HTML/CSS/TS. |
| TypeScript | esbuild (single binary) | `esbuild canvas/app.ts --outfile=canvas/app.js` on each change; takes milliseconds. |
| Browser VAD | Silero VAD web build (`@ricky0123/vad-web`) | Loaded with a script tag, no npm build. Gives finished utterances as 16 kHz audio; encode as WAV before upload. |
| Speech-to-text | [MAI-Transcribe 2.5](https://openrouter.ai/microsoft/mai-transcribe-2.5) via OpenRouter | $0.10 per hour of audio, median 0.5 s for a full transcript, 60 languages, no streaming. |
| Agent | [opencode V2](https://opencode.ai/docs/server/), `opencode serve` | Runs in `agent/` on `127.0.0.1` and edits the canvas with its built-in file tools. No custom tools, no password in v1. |
| Access | Plain HTTP on the home network, port 8000 | Browsers only allow the mic on HTTPS or `localhost`. Easiest: `ssh -L 8000:localhost:8000 <server>` on the Mac, then open `http://localhost:8000`. Or add the server's URL to Chrome's "Insecure origins treated as secure" flag. |

### Project layout

```text
voice-agent/
  server.py          # the whole backend
  shell.html         # mic, VAD, dock, canvas iframe; the agent never touches it
  agent/             # opencode's working directory; the agent can't see above it
    AGENTS.md        # rules for the agent
    canvas/
      index.html
      style.css
      app.ts         # compiled to app.js on change
```

### Page refresh

The shell never reloads; only the iframe does. That keeps the mic stream, the WebSocket and the queue alive through every edit.

1. `server.py` watches `agent/canvas/` with `watchfiles` (`awatch`, debounce of about 300 ms so one multi-file edit gives one reload).
2. If `app.ts` changed, it runs esbuild. On a compile error it sends `build_error` to the dock and doesn't reload, so a broken page never replaces a working one.
3. It sends `{"type": "reload"}` over the WebSocket.
4. The shell sets `iframe.src = "canvas/index.html?v=" + Date.now()`. Canvas files are served with `Cache-Control: no-store`.

This is about 20 lines of Python and 3 lines of shell script.

### AGENTS.md (starting point)

```markdown
You're a voice assistant. The user's speech arrives as messages.
Answer by editing the web page in canvas/ (index.html, style.css, app.ts).
It's shown full-screen and reloads automatically when you save.
```

### Transcription call

`server.py` sends each clip to `POST https://openrouter.ai/api/v1/audio/transcriptions` with a JSON body ([docs](https://openrouter.ai/docs/guides/overview/multimodal/stt)):

```json
{
  "model": "microsoft/mai-transcribe-2.5",
  "input_audio": { "data": "<raw base64, no data: prefix>", "format": "wav" },
  "provider": { "options": { "azure": { "phraseList": { "phrases": ["opencode", "<project names>"] } } } }
}
```

The response has `text` and `usage`. Use the phrase list for words the model would otherwise mishear.

### opencode V2 calls

Four calls cover v1; no event stream needed ([API reference](https://opencode.ai/v2/docs/api)).

1. Start a session: `POST /api/session`
2. Send a message: `POST /api/session/{id}/prompt`. It returns once the message is queued, not when the agent is done.
3. Wait for the run to end: `POST /api/experimental/session/{id}/wait`. It returns when the agent is idle; then `server.py` sends the queue.
4. Stop: `POST /api/session/{id}/interrupt`

The session routes are marked experimental, so keep these four calls in one small group of functions and check `/doc` on your installed version.

### WebSocket messages (server → page)

| Type | Payload |
| --- | --- |
| `transcript` | utterance id, text, state (`sent` or `queued`) |
| `agent_status` | `busy` or `idle` |
| `reload` | none |
| `build_error` | esbuild error text |
| `queue_cleared` | ids of dropped utterances |

Page → server: audio clips go over HTTP POST; `stop` and `mode` (open / closed) go over the WebSocket.

## Build phases

Five phases, each ending in something you can use. Phases 1–4 are v1, and phase 5 follows right after. Phone and security are in Later (TODO). In every phase, write the shortest version that works before adding anything.

### 1. Page that transcribes a clip

- [ ] Write a minimal `server.py` (FastAPI) that serves `shell.html` on `0.0.0.0:8000`
- [ ] Open port 8000 in the server's firewall
- [ ] Open the page on the Mac through the SSH tunnel (or the Chrome flag) so the browser allows the mic
- [ ] Add a record button: record a clip, POST it, call MAI-Transcribe, show the text
- [ ] Keep the OpenRouter key in a server env file only

Done when: you press record on the Mac and see your words on the page.

### 2. Dock and conversation mode

- [ ] Build the dock: a small fixed panel in the bottom-right corner with the mic button and the last transcribed line
- [ ] Add browser VAD so each utterance is sent on its own
- [ ] Mic button toggles the mode; it closes by itself after 60 s of silence
- [ ] Show a clear "mic live" state on the mic button
- [ ] Merge utterances less than 1.5 s apart; tune the VAD silence time

Done when: you can talk for a minute with natural pauses and the transcript reads correctly.

### 3. Agent owns the canvas

- [ ] Create `agent/` with the short `AGENTS.md` and a starter canvas (`index.html`, `style.css`, `app.ts`)
- [ ] Install opencode V2 and run `opencode serve` as a service in `agent/`
- [ ] Shell: full-window iframe on the canvas, with the dock floating above it
- [ ] `server.py`: watch `canvas/`, run esbuild, send `reload`
- [ ] Send each message with `prompt`, then `wait` for the run to end; show busy/idle on the dock
- [ ] Start a new session after 10 minutes of quiet

Done when: you say "show me a big clock" and a clock fills the screen while the dock keeps working above it.

### 4. Queue and Stop

- [ ] Queue utterances while the agent is busy; show the count on the dock
- [ ] When the run ends, send the queue as one message with a "said while you were working" note
- [ ] Stop button and the spoken "stop": interrupt the run, then send the queue
- [ ] Clear the queue on "never mind" / "cancel that"

Done when: a correction said mid-run is handled after the run, and Stop cancels right away.

### 5. Safety net for the canvas

- [ ] Commit `agent/canvas/` to git after each run, so "undo that" can revert the last change
- [ ] Show esbuild errors on the dock instead of reloading a broken page
- [ ] Reset button on the dock that restores the starter canvas

Done when: no edit can leave you with a broken page you can't recover by voice or one click.

## Later (TODO)

None of this is in v1. v1 runs only on the home network, with no login. Pick these up once v1 is in daily use.

### Phone support

- [ ] Make the dock work on a phone screen (bigger mic button)
- [ ] Web app manifest so the page can be added to the home screen
- [ ] Reconnect the WebSocket on its own after sleep or a network change

The phone needs HTTPS for the mic, which Tailscale (below) provides. iOS Safari uses the mic only while the page is in the foreground with the screen on.

### Security

- [ ] Tailscale on server, Mac and phone; serve the page with `tailscale serve` for real HTTPS and access from outside home
- [ ] Close port 8000 on the home network once Tailscale works
- [ ] Set `OPENCODE_SERVER_PASSWORD`
- [ ] Run opencode as a separate Linux user limited to `agent/`; set shell commands to "ask" or "deny"
- [ ] Sandbox the canvas iframe (`sandbox="allow-scripts allow-forms"`, no `allow-same-origin`)
- [ ] Review privacy: speech clips go to Azure through OpenRouter, with no EU in-region routing for this model right now
- [ ] Decide how long transcripts are kept

### Background talk and noise

- [ ] Only if the TV or other people turn out to be a problem: shorter auto-close, ignore very short utterances, or a speaker check

### Other ideas

- Push-to-talk on Space (keys typed inside the iframe need forwarding to the shell)
- Spoken replies
- Wake word on a dedicated room mic
- Log each request with transcript, timings and cost

## Risks and open questions

| Risk | Effect | Fallback |
| --- | --- | --- |
| Agent breaks the page | Blank or broken canvas | The dock sits outside the canvas, so you can always still talk; git snapshot per run for "undo that"; compile errors block the reload |
| Page grows complicated | More code, slower edits, more breakage | Ask the agent to simplify the page now and then |
| Slow replies | Each turn = ~1 s silence wait + ~0.5 s transcription + model time + one reload | Fast model; the agent puts a short answer on the page first |
| State lost on reload | Each edit resets the canvas's scroll and inputs | Fine for v1; the agent keeps lasting content in the files |
| opencode V2 API changes | The session routes are marked experimental | Keep the four opencode calls in one small group of functions |

**Open questions**

- [ ] Which model will opencode use for voice turns (speed vs. quality)?
- [ ] Which languages will you speak? Auto-detect, or pin one?
- [ ] One canvas that gets rewritten, or a few pages the agent switches between?

## Sources

- [MAI-Transcribe 2.5 on OpenRouter](https://openrouter.ai/microsoft/mai-transcribe-2.5)
- [OpenRouter speech-to-text guide](https://openrouter.ai/docs/guides/overview/multimodal/stt)
- [opencode server docs](https://opencode.ai/docs/server/)
- [opencode V2 HTTP API reference](https://opencode.ai/v2/docs/api)
