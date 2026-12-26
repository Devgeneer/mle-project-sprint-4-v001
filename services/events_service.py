import logging
from collections import defaultdict, deque
from contextlib import asynccontextmanager

from fastapi import FastAPI

logger = logging.getLogger("uvicorn.error")

MAX_EVENTS_PER_USER = 100
events_store: dict[int, deque[int]] = defaultdict(lambda: deque(maxlen=MAX_EVENTS_PER_USER))


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting events service")
    yield
    logger.info("Stopping events service")


app = FastAPI(title="events", lifespan=lifespan)


@app.post("/put")
async def put(user_id: int, item_id: int):
    """Сохраняет онлайн-событие пользователя, последнее событие самое новое"""
    events_store[int(user_id)].append(int(item_id))
    return {"result": "ok"}


@app.post("/get")
async def get(user_id: int, k: int = 10):
    """Возвращает последние k событий, сначала самые новые"""
    history = events_store.get(int(user_id))
    if not history or k <= 0:
        return {"events": []}
    events = list(history)[-int(k) :]
    events.reverse()
    return {"events": events}
