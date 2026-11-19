import asyncio
import json
import logging
from typing import Set
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool

from backend.config.security import accept_authorized_websocket
from backend.database import tasks

logger = logging.getLogger("backend.routes.websocket")
router = APIRouter()

POLL_SECONDS = 1.0


class WebSocketManager:
    """
    Fans ingestion status updates out to /ws/status subscribers connected to this worker process.
    """

    def __init__(self):
        self.global_subscribers: Set[WebSocket] = set()

    def connect(self, websocket: WebSocket):
        self.global_subscribers.add(websocket)
        logger.info("WebSocket client connected to global status channel")

    def disconnect(self, websocket: WebSocket):
        self.global_subscribers.discard(websocket)
        logger.info("WebSocket client disconnected from global status channel")

    async def broadcast_status(self, task_id: str, status: str, progress: int, message: str, data: dict = None):
        payload = {
            "task_id": task_id,
            "status": status,
            "progress": progress,
            "message": message,
            "data": data or {}
        }
        text_data = json.dumps(payload)

        for ws in list(self.global_subscribers):
            try:
                await ws.send_text(text_data)
            except Exception:
                self.disconnect(ws)


ws_manager = WebSocketManager()


@router.websocket("/ws/ingestion/{task_id}")
async def ingestion_websocket_endpoint(websocket: WebSocket, task_id: str):
    """
    Streams the persisted task row: sent on connect and on every change, then the socket
    closes (code 1000) after a terminal state. Reads the database, so it works on any worker.
    """
    if not await accept_authorized_websocket(websocket):
        return
    last_sent = None
    try:
        while True:
            task = await run_in_threadpool(tasks.get_task, task_id)
            if task is None:
                await websocket.send_json({"task_id": task_id, "error": "Unknown task"})
                await websocket.close(code=4404)
                return
            if task != last_sent:
                await websocket.send_json(task)
                last_sent = task
            if task["status"] in tasks.TERMINAL_STATUSES:
                await websocket.close(code=1000)
                return
            # Doubles as the poll interval and as disconnect detection; client messages are ignored.
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=POLL_SECONDS)
            except asyncio.TimeoutError:
                pass
    except WebSocketDisconnect:
        pass


@router.websocket("/ws/status")
async def global_status_websocket_endpoint(websocket: WebSocket):
    """
    Subscribes client to all global events across the platform.
    """
    if not await accept_authorized_websocket(websocket):
        return
    ws_manager.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
