"""WebSocket routes for live pipeline progress."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from api.dependencies import get_pipeline_state, _STATUS_PREFIX

router = APIRouter(tags=["websocket"])


@router.websocket("/ws/pipeline")
async def pipeline_websocket(websocket: WebSocket) -> None:
    """Stream live pipeline log messages to connected clients."""
    await websocket.accept()
    state = get_pipeline_state()
    queue = state.subscribe()

    # Send current status immediately on connect
    try:
        await websocket.send_text(
            json.dumps({"type": "status", "data": state.status.model_dump(mode="json")})
        )
    except Exception:
        state.unsubscribe(queue)
        return

    try:
        while True:
            try:
                # Wait for a new log message with timeout for heartbeat
                message = await asyncio.wait_for(queue.get(), timeout=15.0)
                if message.startswith(_STATUS_PREFIX):
                    status_json = message[len(_STATUS_PREFIX):]
                    await websocket.send_text(
                        json.dumps({"type": "status", "data": json.loads(status_json)})
                    )
                else:
                    await websocket.send_text(
                        json.dumps({"type": "log", "message": message})
                    )
            except asyncio.TimeoutError:
                # Send heartbeat to keep connection alive
                try:
                    await websocket.send_text(json.dumps({"type": "ping"}))
                    # Also send current status on heartbeat
                    await websocket.send_text(
                        json.dumps(
                            {"type": "status", "data": state.status.model_dump(mode="json")}
                        )
                    )
                except Exception:
                    break
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        state.unsubscribe(queue)
