"""Local dual deployment. Share a single application lifespan across both ports."""
import asyncio
import os
import socket
from contextlib import ExitStack
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.staticfiles import StaticFiles
from api.main import app

ROOT = Path(__file__).resolve().parents[1]
site = Starlette(routes=[
    Mount("/api", app=app),
    Mount("/", StaticFiles(directory=ROOT / "frontend" / "dist", html=True)),
])


async def dispatch(scope, receive, send):
    target = site if scope["type"] == "http" and scope["server"][1] == 5175 else app
    await target(scope, receive, send)


async def main():
    if os.environ.get("KNOWLEDGE_DB_MODE") != "dual":
        raise RuntimeError("Dual mode required")
    flag = ROOT / ".runtime" / "dual.state"
    server = uvicorn.Server(uvicorn.Config(dispatch, lifespan="on", proxy_headers=False))
    with ExitStack() as stack:
        sockets = []
        for port in (8010, 5175):
            listener = stack.enter_context(socket.socket())
            listener.bind(("127.0.0.1", port))
            listener.setblocking(False)
            sockets.append(listener)
        task = asyncio.create_task(server.serve(sockets=sockets))
        while not task.done():
            if flag.read_text(encoding="ascii").strip() == "stop":
                server.should_exit = True
            await asyncio.sleep(0.5)
        await task


if __name__ == "__main__":
    asyncio.run(main())
