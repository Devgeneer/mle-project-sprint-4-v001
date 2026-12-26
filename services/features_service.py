import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

sys.path.insert(0, str(Path(__file__).resolve().parent))

from recsys_store import load_similar_items

logger = logging.getLogger("uvicorn.error")

similar_store = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global similar_store
    logger.info("Starting features service")
    similar_store = load_similar_items()
    logger.info(
        "features ready: %s tracks from %s",
        similar_store.n_items,
        similar_store.source,
    )
    yield
    logger.info("Stopping features service")
    similar_store = None


app = FastAPI(title="features", lifespan=lifespan)


@app.post("/similar_items")
async def similar_items(item_id: int, k: int = 10):
    """Похожие треки из similar.parquet, score по убыванию."""
    if similar_store is None:
        return {"item_id_2": [], "score": []}
    ids, scores = similar_store.get(item_id, k)
    return {"item_id_2": ids, "score": scores}
