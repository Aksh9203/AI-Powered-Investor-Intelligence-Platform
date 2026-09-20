import json
import logging
from typing import Dict, Set
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

logger = logging.getLogger("backend.routes.websocket")
router = APIRouter()


class WebSocketManager:
    """
    Manages real-time WebSocket connections to stream ingestion pipeline
    status updates directly to client browser sessions.
    """

    def __init__(self):
        # Maps task_id -> set of active WebSockets
        self.task_subscribers: Dict[str, Set[WebSocket]] = {}
        # Global subscribers (dashboard-wide)
        self.global_subscribers: Set[WebSocket] = set()

    async def connect(self, websocket: WebSocket, task_id: str = "global"):
        await websocket.accept()
        if task_id == "global":
            self.global_subscribers.add(websocket)
        else:
            if task_id not in self.task_subscribers:
                self.task_subscribers[task_id] = set()
            self.task_subscribers[task_id].add(websocket)
        logger.info(f"WebSocket client connected to channel: {task_id}")

    def disconnect(self, websocket: WebSocket, task_id: str = "global"):
        if task_id == "global":
            self.global_subscribers.discard(websocket)
        elif task_id in self.task_subscribers:
            self.task_subscribers[task_id].discard(websocket)
            if not self.task_subscribers[task_id]:
                del self.task_subscribers[task_id]
        logger.info(f"WebSocket client disconnected from channel: {task_id}")

    async def broadcast_status(self, task_id: str, status: str, progress: int, message: str, data: dict = None):
        """
        Pushes a progress update to both specific task listeners and global listeners.
        """
        payload = {
            "task_id": task_id,
            "status": status,
            "progress": progress,
            "message": message,
            "data": data or {}
        }
        text_data = json.dumps(payload)

        # Notify task subscribers
        subscribers = list(self.task_subscribers.get(task_id, set()))
        for ws in subscribers:
            try:
                await ws.send_text(text_data)
            except Exception:
                self.disconnect(ws, task_id)

        # Notify global subscribers
        for ws in list(self.global_subscribers):
            try:
                await ws.send_text(text_data)
            except Exception:
                self.disconnect(ws, "global")


ws_manager = WebSocketManager()


@router.websocket("/ws/ingestion/{task_id}")
async def ingestion_websocket_endpoint(websocket: WebSocket, task_id: str):
    """
    Subscribes client to real-time status updates for a specific ingestion task.
    """
    await ws_manager.connect(websocket, task_id)
    try:
        while True:
            # Keep-alive receive loop
            await websocket.receive_text()
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket, task_id)


@router.websocket("/ws/status")
async def global_status_websocket_endpoint(websocket: WebSocket):
    """
    Subscribes client to all global events across the platform.
    """
    await ws_manager.connect(websocket, "global")
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket, "global")
