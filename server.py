from __future__ import annotations

import asyncio
import base64
import itertools
import json
import os
import re
import shutil
import subprocess
import time
from collections.abc import AsyncIterator
from collections.abc import Awaitable
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi import Request
from fastapi import Response
from fastapi import WebSocket
from fastapi import WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from watchfiles import awatch

ROOT = Path(__file__).parent
AGENT = ROOT / 'agent'
CANVAS = AGENT / 'canvas'
load_dotenv(ROOT / '.env')
OPENROUTER_KEY = os.environ['OPENROUTER_API_KEY']
OPENCODE_PORT = os.environ.get('OPENCODE_PORT', '29111')
OPENCODE = f'http://127.0.0.1:{OPENCODE_PORT}'
OPENCODE_AUTH = ('opencode', os.environ.get('OPENCODE_SERVER_PASSWORD', ''))
PHRASES = [p.strip() for p in os.environ.get('PHRASES', 'opencode').split(',') if p.strip()]
ESBUILD = os.environ.get('ESBUILD') or shutil.which('esbuild') or 'esbuild'
MERGE_NOTE = '(Said while you were working:)'

clients: set[WebSocket] = set()
queue: list[tuple[int, str]] = []
ids = itertools.count(1)
busy = False
session: str | None = None
session_last = 0.0
http = httpx.AsyncClient(timeout=None)


async def broadcast(msg: dict[str, Any]) -> None:
    for ws in list(clients):
        try:
            await ws.send_json(msg)
        except Exception:
            clients.discard(ws)


def status_msg() -> dict[str, Any]:
    return {'type': 'agent_status', 'status': 'busy' if busy else 'idle', 'queue': len(queue)}


async def status() -> None:
    await broadcast(status_msg())


def git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ['git', '-c', 'user.name=hearthpage', '-c', 'user.email=hearthpage@localhost', '-C', str(AGENT), *args],
        capture_output=True, text=True,
    )


# --- opencode V2 (session routes are experimental; keep all calls here) ---

async def oc(method: str, path: str, **kw: Any) -> Any:
    r = await http.request(method, OPENCODE + path, auth=OPENCODE_AUTH, **kw)
    r.raise_for_status()
    return r.json() if r.content else None


async def session_id() -> str:
    global session, session_last
    if session is None or time.time() - session_last > 600:
        body = {'title': 'voice', 'location': {'directory': str(AGENT.resolve())}}
        session = (await oc('POST', '/api/session', json=body))['data']['id']
    session_last = time.time()
    return session


async def prompt(text: str) -> None:
    global session_last
    sid = await session_id()
    await oc('POST', f'/api/session/{sid}/prompt', json={'text': text})
    await oc('POST', f'/api/experimental/session/{sid}/wait')
    session_last = time.time()


async def interrupt() -> None:
    if session is not None:
        await oc('POST', f'/api/session/{session}/interrupt')


# --- conversation ---

async def run(text: str) -> None:
    """Send text to the agent; when the run ends, send whatever was queued meanwhile."""
    global busy
    busy = True
    while text:
        await status()
        try:
            await prompt(text)
        except Exception as e:
            await broadcast({'type': 'error', 'text': f'opencode: {e}'})
        git('add', '-A', 'canvas')
        git('commit', '-qm', text[:70])
        text = f'{MERGE_NOTE}\n' + '\n'.join(t for _, t in queue) if queue else ''
        queue.clear()
    busy = False
    await status()


def transcript(uid: int, text: str, state: str) -> dict[str, Any]:
    return {'type': 'transcript', 'id': uid, 'text': text, 'state': state}


async def handle(text: str) -> None:
    uid = next(ids)
    words = re.sub(r'[^\w\s]', '', text.lower()).strip()
    if words == 'stop':
        await broadcast(transcript(uid, text, 'command'))
        if busy:
            await interrupt()
    elif words in ('never mind', 'nevermind', 'cancel that'):
        dropped = [i for i, _ in queue]
        queue.clear()
        await broadcast(transcript(uid, text, 'command'))
        await broadcast({'type': 'queue_cleared', 'ids': dropped, 'queue': 0})
    elif busy:
        queue.append((uid, text))
        await broadcast({**transcript(uid, text, 'queued'), 'queue': len(queue)})
    else:
        await broadcast(transcript(uid, text, 'sent'))
        asyncio.create_task(run(text))


async def transcribe(wav: bytes) -> str:
    r = await http.post(
        'https://openrouter.ai/api/v1/audio/transcriptions',
        headers={'Authorization': f'Bearer {OPENROUTER_KEY}'},
        json={
            'model': 'microsoft/mai-transcribe-2.5',
            'input_audio': {'data': base64.b64encode(wav).decode(), 'format': 'wav'},
            'provider': {'options': {'azure': {'phraseList': {'phrases': PHRASES}}}},
        },
    )
    r.raise_for_status()
    text: str = r.json().get('text', '')
    return text.strip()


# --- canvas: git safety net, esbuild, watcher ---

def init_canvas() -> None:
    if not AGENT.exists():
        shutil.copytree(ROOT / 'starter', AGENT)
    if not (AGENT / '.git').exists():
        git('init', '-q')
        (AGENT / '.gitignore').write_text('canvas/app.js\n')
        git('add', '-A')
        git('commit', '-qm', 'starter canvas')
        git('tag', 'starter')


async def build() -> str | None:
    p = await asyncio.create_subprocess_exec(
        ESBUILD, str(CANVAS / 'app.ts'), f"--outfile={CANVAS / 'app.js'}", '--log-level=error',
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await p.communicate()
    return out.decode() if p.returncode else None


async def watch() -> None:
    await build()
    async for changes in awatch(CANVAS, debounce=300, watch_filter=lambda _, path: not path.endswith('app.js')):
        if any(path.endswith('.ts') for _, path in changes) and (err := await build()):
            await broadcast({'type': 'build_error', 'text': err})
        else:
            await broadcast({'type': 'reload'})


def reset_canvas() -> None:
    git('restore', '--source=starter', '--staged', '--worktree', 'canvas')
    git('clean', '-fdq', 'canvas')
    git('commit', '-qm', 'reset to starter')


# --- web ---

@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    init_canvas()
    opencode = subprocess.Popen(['opencode', 'serve', '--hostname', '127.0.0.1', '--port', OPENCODE_PORT], cwd=AGENT)
    task = asyncio.create_task(watch())
    yield
    task.cancel()
    opencode.terminate()


app = FastAPI(lifespan=lifespan)


@app.middleware('http')
async def no_store(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.get('/')
def shell() -> FileResponse:
    return FileResponse(ROOT / 'shell.html')


@app.post('/clip')
async def clip(request: Request) -> dict[str, Any]:
    try:
        text = await transcribe(await request.body())
    except Exception as e:
        await broadcast({'type': 'error', 'text': f'transcription: {e}'})
        return {'ok': False}
    if text:
        await handle(text)
    return {'ok': True, 'text': text}


@app.websocket('/ws')
async def ws(socket: WebSocket) -> None:
    await socket.accept()
    clients.add(socket)
    await socket.send_json(status_msg())
    try:
        while True:
            msg = json.loads(await socket.receive_text())
            if msg['type'] == 'stop' and busy:
                await interrupt()
            elif msg['type'] == 'reset':
                reset_canvas()
    except WebSocketDisconnect:
        clients.discard(socket)


app.mount('/canvas', StaticFiles(directory=CANVAS, html=True, check_dir=False), name='canvas')

if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app, host='0.0.0.0', port=29110)
