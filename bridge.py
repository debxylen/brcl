import json
import uuid
import asyncio
import logging

import uvicorn
from config import load_config
from contextlib import asynccontextmanager
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("brcl_bridge")

PORT = int(load_config()["port"])

# ==================================================
# bridge manager
# ==================================================

class BridgeState:
    def __init__(self):
        self.ws: WebSocket | None = None
        self.pending: dict[str, asyncio.Queue] = {}

    def is_connected(self) -> bool:
        return self.ws is not None

    async def connect(self, websocket: WebSocket):
        self.ws = websocket
        logger.info("extension connected")

    async def send(self, message: dict):
        if not self.ws: raise RuntimeError("extension not connected")
        await self.ws.send_json(message)

    async def request(self, message: dict, timeout: float) -> dict:
        request_id = f"{message['type']}_{uuid.uuid4().hex}"
        message["request_id"] = request_id

        queue = asyncio.Queue()
        self.pending[request_id] = queue

        try:
            await self.send(message)
            return await asyncio.wait_for(queue.get(), timeout=timeout)

        except asyncio.TimeoutError: raise HTTPException(504, "timeout")
        finally: self.pending.pop(request_id, None)

    async def resolve(self, request_id: str, payload: dict):
        if request_id in self.pending: await self.pending[request_id].put(payload)

    async def disconnect(self):
        logger.info("cleaning up bridge state...")

        for q in self.pending.values():
            await q.put({
                "status": "error",
                "message": "extension disconnected"
            })

        self.pending.clear()
        self.ws = None

# ==================================================
# helpers
# ==================================================

def require(payload: dict, *keys: str):
    missing = [key for key in keys if not payload.get(key)]

    if missing: raise HTTPException(400, f"{', '.join(missing)} required")
    if not bridge.is_connected(): raise HTTPException(503, "extension not connected")

async def fetch_tabs(timeout: int = 5) -> list[dict]:
    response = await bridge.request({"type": "list_tabs"}, timeout)
    return response.get("tabs", [])

# ==================================================
# setup
# ==================================================

async def backend_heartbeat():
    while True:
        await asyncio.sleep(5)
        if not bridge.is_connected(): continue

        try: await bridge.send({"type": "backend_ping"})
        except Exception: await bridge.disconnect()

@asynccontextmanager
async def lifespan(_):
    task = asyncio.create_task(backend_heartbeat())

    try: yield
    finally: task.cancel()

bridge = BridgeState()
app = FastAPI(title="BrCl Bridge", lifespan=lifespan)

# ==================================================
# API
# ==================================================

@app.get("/status")
async def get_status():
    tabs = []
    if bridge.is_connected():
        try: tabs = await fetch_tabs()
        except: pass

    return {
        "name": "brcl_bridge",
        "ws_connected": bridge.is_connected(),
        "tab_count": len(tabs)
    }

@app.get("/tabs")
async def list_tabs():
    if not bridge.is_connected(): raise HTTPException(503, "extension not connected")

    tabs = await fetch_tabs()
    return {"tabs": tabs, "count": len(tabs)}

@app.post("/execute")
async def execute_code(payload: dict):
    require(payload, "tab_id", "code")

    code = payload.get("code")
    tab_id = payload.get("tab_id")
    timeout = payload.get("timeout", 60)

    tabs = await fetch_tabs()
    if str(tab_id) not in {str(t["id"]) for t in tabs}:
        raise HTTPException(404, f"tab {tab_id} not found")

    return await bridge.request({
        "type": "execute",
        "tab_id": tab_id,
        "code": code,
        "timeout": int(timeout * 1000),
    }, timeout + 5)

@app.post("/navigate")
async def navigate_tab(payload: dict):
    require(payload, "tab_id", "url")

    tab_id = payload.get("tab_id")
    url = payload.get("url")

    tabs = await fetch_tabs()
    if str(tab_id) not in {str(t["id"]) for t in tabs}:
        raise HTTPException(404, f"tab {tab_id} not found")

    return await bridge.request({
        "type": "navigate",
        "tab_id": tab_id,
        "url": url
    }, 10)

@app.post("/new_tab")
async def new_tab(payload: dict):
    require(payload, "url")
    url = payload.get("url")

    return await bridge.request({
        "type": "new_tab",
        "url": url
    }, 10)

@app.post("/close")
async def close_tab(payload: dict):
    require(payload, "tab_id")
    tab_id = payload.get("tab_id")

    tabs = await fetch_tabs()
    if str(tab_id) not in {str(t["id"]) for t in tabs}:
        raise HTTPException(404, f"tab {tab_id} not found")

    return await bridge.request({
        "type": "close",
        "tab_id": tab_id
    }, 5)

@app.post("/screenshot")
async def take_screenshot(payload: dict):
    require(payload, "tab_id")

    tab_id = payload.get("tab_id")
    timeout = payload.get("timeout", 10)

    tabs = await fetch_tabs()
    if str(tab_id) not in {str(t["id"]) for t in tabs}:
        raise HTTPException(404, f"tab {tab_id} not found")

    return await bridge.request({
        "type": "screenshot",
        "tab_id": tab_id,
        "timeout": int(timeout * 1000),
    }, timeout + 5)

# ==================================================
# websocket
# ==================================================

@app.websocket("/brcl_bridge")
async def websocket_endpoint(websocket: WebSocket):
    if bridge.is_connected():
        try: await bridge.ws.close() # type: ignore
        except Exception: pass

    await websocket.accept()
    await bridge.connect(websocket)

    try:
        while True:
            data = await websocket.receive_text()
            message = json.loads(data)

            req_id = message.get("request_id")
            await bridge.resolve(req_id, message)

    except WebSocketDisconnect:
        logger.info("extension disconnected")
        await bridge.disconnect()

    except Exception as e:
        logger.error(f"bridge error: {e}")
        await bridge.disconnect()

# ==================================================

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="info")
