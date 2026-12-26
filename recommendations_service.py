import logging
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import requests
from fastapi import FastAPI

sys.path.insert(0, str(Path(__file__).resolve().parent / "services"))

from recsys_store import load_offline_recommendations, load_top_popular

logger = logging.getLogger("uvicorn.error")

EVENTS_URL = os.getenv("EVENTS_URL", "http://127.0.0.1:8020")
FEATURES_URL = os.getenv("FEATURES_URL", "http://127.0.0.1:8010")
ONLINE_EVENTS_K = 3
SIMILAR_K = 10
REQUEST_TIMEOUT = 5

top_popular: list[int] = []
offline_store = None
http = requests.Session()


def dedupe(items: list[int]) -> list[int]:
    seen = set()
    result = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result


def blend(online: list[int], offline: list[int], k: int) -> list[int]:
    """Онлайн на нечетных позициях, офлайн на четных, затем хвост длинного списка"""
    mixed: list[int] = []
    i = 0
    j = 0
    while i < len(online) and j < len(offline):
        mixed.append(online[i])
        i += 1
        mixed.append(offline[j])
        j += 1
    mixed.extend(online[i:])
    mixed.extend(offline[j:])
    return dedupe(mixed)[: max(0, int(k))]


def get_offline_recs(user_id: int, k: int) -> list[int]:
    personal = None if offline_store is None else offline_store.get(user_id, k)
    if personal is None:
        return top_popular[: max(0, int(k))]
    return personal


def get_last_events(user_id: int, k: int = ONLINE_EVENTS_K) -> list[int]:
    response = http.post(
        f"{EVENTS_URL}/get",
        params={"user_id": int(user_id), "k": int(k)},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    payload = response.json()
    return [int(item) for item in payload.get("events", [])]


def get_similar_items(item_id: int, k: int = SIMILAR_K) -> tuple[list[int], list[float]]:
    response = http.post(
        f"{FEATURES_URL}/similar_items",
        params={"item_id": int(item_id), "k": int(k)},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    payload = response.json()
    ids = payload.get("item_id_2") or payload.get("track_id_2") or []
    scores = payload.get("score") or []
    if not scores:
        scores = [0.0] * len(ids)
    return [int(item) for item in ids], [float(score) for score in scores]


def get_online_recs(user_id: int, k: int) -> list[int]:
    events = get_last_events(user_id, ONLINE_EVENTS_K)
    if not events:
        return []

    listened = set(events)
    candidates: list[tuple[int, float]] = []
    for item_id in events:
        similar_ids, similar_scores = get_similar_items(item_id, SIMILAR_K)
        for track_id, score in zip(similar_ids, similar_scores):
            if track_id in listened:
                continue
            candidates.append((track_id, score))

    candidates.sort(key=lambda pair: pair[1], reverse=True)
    online = dedupe([track_id for track_id, _ in candidates])
    return online[: max(0, int(k))]


@asynccontextmanager
async def lifespan(app: FastAPI):
    # код ниже (до yield) выполнится только один раз при запуске сервиса
    global top_popular, offline_store
    logger.info("Starting")
    top_popular, popular_path = load_top_popular()
    offline_store = load_offline_recommendations()
    logger.info(
        "recommendations ready: popular=%s tracks from %s; offline=%s users from %s",
        len(top_popular),
        popular_path,
        offline_store.n_users,
        offline_store.source,
    )
    yield
    # этот код выполнится только один раз при остановке сервиса
    logger.info("Stopping")
    offline_store = None
    top_popular = []


# создаем приложение FastAPI
app = FastAPI(title="recommendations", lifespan=lifespan)


@app.post("/recommendations_offline")
async def recommendations_offline(user_id: int, k: int = 100):
    """Офлайн top-k: персональные рекомендации или top_popular для холодного пользователя."""
    recs = get_offline_recs(user_id, k)
    return {"recs": recs}


@app.post("/recommendations_online")
async def recommendations_online(user_id: int, k: int = 100):
    """Онлайн top-k по последним событиям и похожим трекам."""
    recs = get_online_recs(user_id, k)
    return {"recs": recs}


@app.post("/recommendations")
async def recommendations(user_id: int, k: int = 100):
    """
    Возвращает список рекомендаций длиной k для пользователя user_id
    """
    offline = get_offline_recs(user_id, k)
    online = get_online_recs(user_id, k)
    if not online:
        recs = offline[: max(0, int(k))]
    else:
        recs = blend(online, offline, k)
    return {"recs": recs}
