"""Hearthpage backend: serves the shell and canvas, transcribes clips, drives opencode, reloads the canvas."""
import asyncio, base64, itertools, json, os, re, shutil, subprocess, time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from watchfiles import awatch

ROOT = Path(__file__).parent
AGENT = ROOT / "agent"
CANVAS = AGENT / "canvas"
load_dotenv(ROOT / ".env")
OPENROUTER_KEY = os.environ["OPENROUTER_API_KEY"]
OPENCODE_PORT = os.environ.get("OPENCODE_PORT", "29111")
OPENCODE = f"http://127.0.0.1:{OPENCODE_PORT}"
OPENCODE_AUTH = ("opencode", os.environ.get("OPENCODE_SERVER_PASSWORD", ""))
PHRASES = [p.strip() for p in os.environ.get("PHRASES", "opencode").split(",") if p.strip()]
ESBUILD = os.environ.get("ESBUILD") or shutil.which("esbuild") or "esbuild"
MERGE_NOTE = "(Said while you were working:)"

clients: set[WebSocket] = set()
queue: list[tuple[int, str]] = []
ids = itertools.count(1)
busy = False
session = {"id": None, "last": 0.0}
http = httpx.AsyncClient(timeout=None)


async def broadcast(msg: dict):
    for ws in list(clients):
        try:
            await ws.send_json(msg)
        except Exception:
            clients.discard(ws)


async def status():
    await broadcast({"type": "agent_status", "status": "busy" if busy else "idle", "queue": len(queue)})


def git(*args):
    return subprocess.run(["git", "-c", "user.name=hearthpage", "-c", "user.email=hearthpage@localhost", "-C", str(AGENT), *args],
                          capture_output=True, text=True)


# --- opencode V2 (session routes are experimental; keep all calls here) ---

async def oc(method: str, path: str, **kw):
    r = await http.request(method, OPENCODE + path, auth=OPENCODE_AUTH, **kw)
    r.raise_for_status()
    return r.json() if r.content else None


async def session_id() -> str:
    if not session["id"] or time.time() - session["last"] > 600:
        body = {"title": "voice", "location": {"directory": str(AGENT.resolve())}}
        session["id"] = (await oc("POST", "/api/session", json=body))["data"]["id"]
    session["last"] = time.time()
    return session["id"]


async def prompt(text: str):
    sid = await session_id()
    await oc("POST", f"/api/session/{sid}/prompt", json={"text": text})
    await oc("POST", f"/api/experimental/session/{sid}/wait")
    session["last"] = time.time()


async def interrupt():
    if session["id"]:
        await oc("POST", f"/api/session/{session['id']}/interrupt")


# --- conversation ---

async def run(text: str):
    """Send text to the agent; when the run ends, send whatever was queued meanwhile."""
    global busy
    busy = True
    while text:
        await status()
        try:
            await prompt(text)
        except Exception as e:
            await broadcast({"type": "error", "text": f"opencode: {e}"})
        git("add", "-A", "canvas")
        git("commit", "-qm", text[:70])
        text = f"{MERGE_NOTE}\n" + "\n".join(t for _, t in queue) if queue else ""
        queue.clear()
    busy = False
    await status()


async def handle(text: str):
    uid = next(ids)
    words = re.sub(r"[^\w\s]", "", text.lower()).strip()
    if words == "stop":
        await broadcast({"type": "transcript", "id": uid, "text": text, "state": "command"})
        if busy:
            await interrupt()
    elif words in ("never mind", "nevermind", "cancel that"):
        dropped = [i for i, _ in queue]
        queue.clear()
        await broadcast({"type": "transcript", "id": uid, "text": text, "state": "command"})
        await broadcast({"type": "queue_cleared", "ids": dropped, "queue": 0})
    elif busy:
        queue.append((uid, text))
        await broadcast({"type": "transcript", "id": uid, "text": text, "state": "queued", "queue": len(queue)})
    else:
        await broadcast({"type": "transcript", "id": uid, "text": text, "state": "sent"})
        asyncio.create_task(run(text))


async def transcribe(wav: bytes) -> str:
    r = await http.post("https://openrouter.ai/api/v1/audio/transcriptions",
                        headers={"Authorization": f"Bearer {OPENROUTER_KEY}"},
                        json={"model": "microsoft/mai-transcribe-2.5",
                              "input_audio": {"data": base64.b64encode(wav).decode(), "format": "wav"},
                              "provider": {"options": {"azure": {"phraseList": {"phrases": PHRASES}}}}})
    r.raise_for_status()
    return r.json().get("text", "").strip()


# --- canvas: git safety net, esbuild, watcher ---

def init_canvas():
    if not AGENT.exists():
        shutil.copytree(ROOT / "starter", AGENT)
    if not (AGENT / ".git").exists():
        git("init", "-q")
        (AGENT / ".gitignore").write_text("canvas/app.js\n")
        git("add", "-A")
        git("commit", "-qm", "starter canvas")
        git("tag", "starter")


async def build() -> str | None:
    p = await asyncio.create_subprocess_exec(ESBUILD, str(CANVAS / "app.ts"), f"--outfile={CANVAS / 'app.js'}", "--log-level=error",
                                             stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _ = await p.communicate()
    return out.decode() if p.returncode else None


async def watch():
    await build()
    async for changes in awatch(CANVAS, debounce=300, watch_filter=lambda _, path: not path.endswith("app.js")):
        if any(path.endswith(".ts") for _, path in changes) and (err := await build()):
            await broadcast({"type": "build_error", "text": err})
        else:
            await broadcast({"type": "reload"})


def reset_canvas():
    git("restore", "--source=starter", "--staged", "--worktree", "canvas")
    git("clean", "-fdq", "canvas")
    git("commit", "-qm", "reset to starter")


# --- web ---

@asynccontextmanager
async def lifespan(_):
    init_canvas()
    opencode = subprocess.Popen(["opencode", "serve", "--hostname", "127.0.0.1", "--port", OPENCODE_PORT], cwd=AGENT)
    task = asyncio.create_task(watch())
    yield
    task.cancel()
    opencode.terminate()


app = FastAPI(lifespan=lifespan)


@app.middleware("http")
async def no_store(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/")
def shell():
    return FileResponse(ROOT / "shell.html")


@app.post("/clip")
async def clip(request: Request):
    try:
        text = await transcribe(await request.body())
    except Exception as e:
        await broadcast({"type": "error", "text": f"transcription: {e}"})
        return {"ok": False}
    if text:
        await handle(text)
    return {"ok": True, "text": text}


@app.websocket("/ws")
async def ws(socket: WebSocket):
    await socket.accept()
    clients.add(socket)
    await socket.send_json({"type": "agent_status", "status": "busy" if busy else "idle", "queue": len(queue)})
    try:
        while True:
            msg = json.loads(await socket.receive_text())
            if msg["type"] == "stop" and busy:
                await interrupt()
            elif msg["type"] == "reset":
                reset_canvas()
    except WebSocketDisconnect:
        clients.discard(socket)


app.mount("/canvas", StaticFiles(directory=CANVAS, html=True, check_dir=False), name="canvas")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=29110)
