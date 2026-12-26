"""Компактная загрузка уже посчитанных рекомендаций из parquet."""

from __future__ import annotations

import gc
import logging
import os
from pathlib import Path

import boto3
import numpy as np
import pyarrow.parquet as pq

logger = logging.getLogger("uvicorn.error")

SERVICES_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SERVICES_DIR.parent
RECS_DIR = PROJECT_ROOT / "data" / "recommendations"
S3_PREFIX = "recsys/recommendations"

TOP_POPULAR_FILE = "top_popular.parquet"
RECOMMENDATIONS_FILE = "recommendations.parquet"
SIMILAR_FILE = "similar.parquet"

RECS_PER_USER = 100
SIMILAR_PER_TRACK = 10


def load_env() -> None:
    """Читает .env так же просто, как load_env() в ноутбуке. Секреты не печатает."""
    candidates = [
        PROJECT_ROOT / ".env",
        Path(".env"),
        SERVICES_DIR / ".env",
        Path("mle-project-sprint-4-v001/.env"),
    ]
    env_path = next((path for path in candidates if path.exists()), None)
    if env_path is None:
        raise FileNotFoundError("Не найден .env. Сейчас рабочая папка: " + str(Path.cwd()))

    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ[key.strip()] = value.strip().strip("'").strip('"')

    if "S3_REGION" in os.environ:
        os.environ["AWS_DEFAULT_REGION"] = os.environ["S3_REGION"]


def ensure_local_file(filename: str) -> Path:
    """Берет локальный parquet, иначе скачивает тот же ключ из S3."""
    local_path = RECS_DIR / filename
    if local_path.exists():
        logger.info("local file found: %s", local_path)
        return local_path

    logger.info("local file missing, downloading from S3: %s/%s", S3_PREFIX, filename)
    load_env()
    local_path.parent.mkdir(parents=True, exist_ok=True)

    client = boto3.client(
        "s3",
        endpoint_url=os.environ["S3_ENDPOINT_URL"],
        aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
        region_name=os.environ.get("S3_REGION", "ru-central1"),
    )
    client.download_file(
        os.environ["S3_BUCKET_NAME"],
        f"{S3_PREFIX}/{filename}",
        str(local_path),
    )
    logger.info("downloaded: %s", local_path)
    return local_path


class OfflineRecommendations:
    """user_id -> 100 track_id в порядке rank. Поиск через отсортированный массив id."""

    def __init__(self, user_ids: np.ndarray, track_ids: np.ndarray, source: Path):
        self.user_ids = user_ids
        self.track_ids = track_ids
        self.source = source

    @property
    def n_users(self) -> int:
        return int(self.user_ids.shape[0])

    def get(self, user_id: int, k: int) -> list[int] | None:
        idx = int(np.searchsorted(self.user_ids, user_id))
        if idx >= self.n_users or int(self.user_ids[idx]) != int(user_id):
            return None
        k = max(0, min(int(k), self.track_ids.shape[1]))
        return [int(track_id) for track_id in self.track_ids[idx, :k]]


class SimilarItems:
    """track_id -> до 10 похожих треков, уже отсортированных по score."""

    def __init__(
        self,
        item_ids: np.ndarray,
        similar_ids: np.ndarray,
        scores: np.ndarray,
        source: Path,
    ):
        self.item_ids = item_ids
        self.similar_ids = similar_ids
        self.scores = scores
        self.source = source

    @property
    def n_items(self) -> int:
        return int(self.item_ids.shape[0])

    def get(self, item_id: int, k: int) -> tuple[list[int], list[float]]:
        idx = int(np.searchsorted(self.item_ids, item_id))
        if idx >= self.n_items or int(self.item_ids[idx]) != int(item_id):
            return [], []
        k = max(0, min(int(k), self.similar_ids.shape[1]))
        ids = [int(track_id) for track_id in self.similar_ids[idx, :k]]
        scores = [float(score) for score in self.scores[idx, :k]]
        return ids, scores


def load_top_popular() -> tuple[list[int], Path]:
    path = ensure_local_file(TOP_POPULAR_FILE)
    table = pq.read_table(path, columns=["track_id", "rank"])
    track_ids = table.column("track_id").to_numpy()
    ranks = table.column("rank").to_numpy()
    order = np.argsort(ranks, kind="mergesort")
    popular = [int(track_id) for track_id in track_ids[order]]
    logger.info("loaded %s: %s tracks from %s", TOP_POPULAR_FILE, len(popular), path)
    return popular, path


def load_offline_recommendations() -> OfflineRecommendations:
    path = ensure_local_file(RECOMMENDATIONS_FILE)
    parquet_file = pq.ParquetFile(path)
    n_rows = parquet_file.metadata.num_rows
    if n_rows % RECS_PER_USER != 0:
        raise ValueError(
            f"{path} has {n_rows} rows, expected a multiple of {RECS_PER_USER}"
        )

    n_users = n_rows // RECS_PER_USER
    user_ids = np.empty(n_users, dtype=np.int32)
    track_ids = np.empty((n_users, RECS_PER_USER), dtype=np.int32)

    filled = 0
    expected_rank = np.arange(1, RECS_PER_USER + 1, dtype=np.int32)

    for row_group in range(parquet_file.num_row_groups):
        table = parquet_file.read_row_group(
            row_group, columns=["user_id", "track_id", "rank"]
        )
        users = table.column("user_id").to_numpy()
        tracks = table.column("track_id").to_numpy()
        ranks = table.column("rank").to_numpy()
        n = len(users)
        if n % RECS_PER_USER != 0:
            raise ValueError(
                f"{path} row group {row_group} has {n} rows, "
                f"expected a multiple of {RECS_PER_USER}"
            )

        n_block_users = n // RECS_PER_USER
        users_block = users.reshape(n_block_users, RECS_PER_USER)
        tracks_block = tracks.reshape(n_block_users, RECS_PER_USER)
        ranks_block = ranks.reshape(n_block_users, RECS_PER_USER)

        if not np.all(users_block == users_block[:, :1]):
            raise ValueError(f"{path} row group {row_group}: user_id blocks are mixed")

        if not np.all(ranks_block == expected_rank):
            order = np.argsort(ranks_block, axis=1, kind="mergesort")
            tracks_block = np.take_along_axis(tracks_block, order, axis=1)

        next_filled = filled + n_block_users
        user_ids[filled:next_filled] = users_block[:, 0]
        track_ids[filled:next_filled] = tracks_block
        filled = next_filled
        del table, users, tracks, ranks, users_block, tracks_block, ranks_block

    if filled != n_users:
        raise ValueError(f"{path}: loaded {filled} users, expected {n_users}")

    if n_users > 1 and not np.all(user_ids[1:] > user_ids[:-1]):
        order = np.argsort(user_ids, kind="mergesort")
        user_ids = user_ids[order]
        track_ids = track_ids[order]

    gc.collect()
    store = OfflineRecommendations(user_ids, track_ids, path)
    logger.info(
        "loaded %s: %s users, %s recs/user from %s",
        RECOMMENDATIONS_FILE,
        store.n_users,
        RECS_PER_USER,
        path,
    )
    return store


def load_similar_items() -> SimilarItems:
    path = ensure_local_file(SIMILAR_FILE)
    parquet_file = pq.ParquetFile(path)
    n_rows = parquet_file.metadata.num_rows
    if n_rows % SIMILAR_PER_TRACK != 0:
        raise ValueError(
            f"{path} has {n_rows} rows, expected a multiple of {SIMILAR_PER_TRACK}"
        )

    n_items = n_rows // SIMILAR_PER_TRACK
    item_ids = np.empty(n_items, dtype=np.int32)
    similar_ids = np.empty((n_items, SIMILAR_PER_TRACK), dtype=np.int32)
    scores = np.empty((n_items, SIMILAR_PER_TRACK), dtype=np.float32)

    filled = 0
    carry_items = np.empty(0, dtype=np.int32)
    carry_neigh = np.empty(0, dtype=np.int32)
    carry_scores = np.empty(0, dtype=np.float32)

    for batch in parquet_file.iter_batches(
        batch_size=200_000, columns=["track_id_1", "track_id_2", "score"]
    ):
        items = batch.column(0).to_numpy()
        neigh = batch.column(1).to_numpy()
        batch_scores = np.asarray(batch.column(2).to_numpy(), dtype=np.float32)
        if carry_items.size:
            items = np.concatenate([carry_items, items])
            neigh = np.concatenate([carry_neigh, neigh])
            batch_scores = np.concatenate([carry_scores, batch_scores])

        n = len(items)
        n_complete = (n // SIMILAR_PER_TRACK) * SIMILAR_PER_TRACK
        if n_complete:
            items_block = items[:n_complete].reshape(-1, SIMILAR_PER_TRACK)
            neigh_block = neigh[:n_complete].reshape(-1, SIMILAR_PER_TRACK)
            scores_block = batch_scores[:n_complete].reshape(-1, SIMILAR_PER_TRACK)
            if not np.all(items_block == items_block[:, :1]):
                raise ValueError(f"{path}: similar rows are not grouped by track_id_1")

            n_block = items_block.shape[0]
            order = np.argsort(-scores_block, axis=1, kind="mergesort")
            next_filled = filled + n_block
            item_ids[filled:next_filled] = items_block[:, 0]
            similar_ids[filled:next_filled] = np.take_along_axis(neigh_block, order, axis=1)
            scores[filled:next_filled] = np.take_along_axis(scores_block, order, axis=1)
            filled = next_filled

        carry_items = items[n_complete:]
        carry_neigh = neigh[n_complete:]
        carry_scores = batch_scores[n_complete:]
        del batch, items, neigh, batch_scores

    if carry_items.size:
        raise ValueError(f"{path}: incomplete similar block at the end of file")
    if filled != n_items:
        raise ValueError(f"{path}: loaded {filled} tracks, expected {n_items}")

    if n_items > 1 and not np.all(item_ids[1:] > item_ids[:-1]):
        order = np.argsort(item_ids, kind="mergesort")
        item_ids = item_ids[order]
        similar_ids = similar_ids[order]
        scores = scores[order]

    gc.collect()
    store = SimilarItems(item_ids, similar_ids, scores, path)
    logger.info(
        "loaded %s: %s tracks, %s neighbours/track from %s",
        SIMILAR_FILE,
        store.n_items,
        SIMILAR_PER_TRACK,
        path,
    )
    return store
