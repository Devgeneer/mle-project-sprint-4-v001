"""Проверка трёх типов пользователей сервиса рекомендаций."""

from __future__ import annotations

import sys
from pathlib import Path

import pyarrow.parquet as pq
import requests

REPO_ROOT = Path(__file__).resolve().parent
DATA_RECS = REPO_ROOT / "data" / "recommendations"
LOG_PATH = REPO_ROOT / "test_service.log"

RECOMMENDATIONS_URL = "http://127.0.0.1:8000"
FEATURES_URL = "http://127.0.0.1:8010"
EVENTS_URL = "http://127.0.0.1:8020"

COLD_USER_ID = 999999999
WARM_USER_CANDIDATES = (0, 1, 2, 3, 4)
K = 10
ONLINE_EVENTS = [53404, 33311009, 178529]


class Tee:
    def __init__(self, *streams):
        self.streams = streams

    def write(self, data):
        for stream in self.streams:
            stream.write(data)
            stream.flush()

    def flush(self):
        for stream in self.streams:
            stream.flush()


def post(url: str, **params):
    response = requests.post(url, params=params, timeout=30)
    response.raise_for_status()
    return response.json()


def dedupe(items):
    seen = set()
    result = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result


def blend(online, offline, k):
    mixed = []
    i = 0
    j = 0
    while i < len(online) and j < len(offline):
        mixed.append(online[i])
        i += 1
        mixed.append(offline[j])
        j += 1
    mixed.extend(online[i:])
    mixed.extend(offline[j:])
    return dedupe(mixed)[:k]


def load_top_popular(k: int) -> list[int]:
    table = pq.read_table(
        DATA_RECS / "top_popular.parquet", columns=["track_id", "rank"]
    )
    rows = sorted(
        zip(table.column("rank").to_pylist(), table.column("track_id").to_pylist())
    )
    return [int(track_id) for _, track_id in rows[:k]]


def load_user_offline(user_id: int, k: int) -> list[int]:
    parquet_file = pq.ParquetFile(DATA_RECS / "recommendations.parquet")
    for row_group in range(parquet_file.num_row_groups):
        table = parquet_file.read_row_group(
            row_group, columns=["user_id", "track_id", "rank"]
        )
        users = table.column("user_id").to_pylist()
        if user_id < users[0] or user_id > users[-1]:
            continue
        tracks = table.column("track_id").to_pylist()
        ranks = table.column("rank").to_pylist()
        pairs = [
            (rank, track_id)
            for uid, track_id, rank in zip(users, tracks, ranks)
            if uid == user_id
        ]
        pairs.sort()
        return [int(track_id) for _, track_id in pairs[:k]]
    raise AssertionError(f"user_id={user_id} not found in recommendations.parquet")


def assert_recs(recs, k, title):
    assert isinstance(recs, list), f"{title}: recs is not a list"
    assert len(recs) <= k, f"{title}: length {len(recs)} > k={k}"
    assert len(recs) == len(set(recs)), f"{title}: duplicates found: {recs}"
    assert all(isinstance(item, int) for item in recs), f"{title}: non-int ids"


def get_events(user_id: int, k: int = 3) -> list[int]:
    return [int(item) for item in post(f"{EVENTS_URL}/get", user_id=user_id, k=k)["events"]]


def pick_warm_user_without_events() -> int:
    for user_id in WARM_USER_CANDIDATES:
        try:
            load_user_offline(user_id, K)
        except AssertionError:
            continue
        if not get_events(user_id):
            return user_id
    raise AssertionError(
        "не найден пользователь с персональными рекомендациями и без онлайн-событий"
    )


def main() -> int:
    print("Сценарий 1. Пользователь без персональных рекомендаций")
    popular = load_top_popular(K)
    cold = post(f"{RECOMMENDATIONS_URL}/recommendations", user_id=COLD_USER_ID, k=K)["recs"]
    assert_recs(cold, K, "cold /recommendations")
    assert cold == popular, f"cold recs {cold} != top_popular {popular}"
    print(f"   user_id={COLD_USER_ID}")
    print("   ok:", cold)

    print("Сценарий 2. Пользователь с персональными рекомендациями, без онлайн-истории")
    warm_user_id = pick_warm_user_without_events()
    expected_offline = load_user_offline(warm_user_id, K)
    events_before = get_events(warm_user_id)
    assert not events_before, f"у user_id={warm_user_id} уже есть онлайн-события: {events_before}"
    warm = post(
        f"{RECOMMENDATIONS_URL}/recommendations", user_id=warm_user_id, k=K
    )["recs"]
    assert_recs(warm, K, "warm /recommendations without events")
    assert warm == expected_offline, (
        f"warm recs {warm} != personal {expected_offline}"
    )
    assert warm != popular, "персональные рекомендации совпали с top_popular"
    print(f"   user_id={warm_user_id}")
    print("   events:", events_before)
    print("   ok:", warm)

    print("Сценарий 3. Пользователь с персональными рекомендациями и онлайн-историей")
    for item_id in ONLINE_EVENTS:
        post(f"{EVENTS_URL}/put", user_id=warm_user_id, item_id=item_id)
    events = get_events(warm_user_id, k=3)
    assert events == list(reversed(ONLINE_EVENTS)), f"unexpected events: {events}"

    similar = post(f"{FEATURES_URL}/similar_items", item_id=ONLINE_EVENTS[0], k=3)
    assert similar["item_id_2"], "similar_items returned empty list"

    online = post(
        f"{RECOMMENDATIONS_URL}/recommendations_online", user_id=warm_user_id, k=K
    )["recs"]
    mixed = post(
        f"{RECOMMENDATIONS_URL}/recommendations", user_id=warm_user_id, k=K
    )["recs"]
    offline_full = post(
        f"{RECOMMENDATIONS_URL}/recommendations_offline", user_id=warm_user_id, k=100
    )["recs"]
    online_full = post(
        f"{RECOMMENDATIONS_URL}/recommendations_online", user_id=warm_user_id, k=100
    )["recs"]

    assert_recs(online, K, "warm /recommendations_online")
    assert_recs(mixed, K, "warm /recommendations with events")
    assert online, "online recommendations are empty after events"
    assert not set(online) & set(ONLINE_EVENTS), (
        f"online recs contain already listened tracks: {online}"
    )
    assert mixed[0] == online_full[0], "первая позиция должна быть из онлайн-рекомендаций"
    assert mixed != expected_offline, "смешанная выдача совпала с чисто офлайн-рекомендациями"
    expected_mixed = blend(online_full, offline_full, K)
    assert mixed == expected_mixed, f"mixed {mixed} != expected {expected_mixed}"
    print(f"   user_id={warm_user_id}")
    print("   events:", events)
    print("   online:", online)
    print("   mixed:", mixed)
    print("   ok:", mixed)
    print("ok")
    return 0


if __name__ == "__main__":
    log_file = LOG_PATH.open("w", encoding="utf-8")
    stdout = sys.stdout
    stderr = sys.stderr
    sys.stdout = Tee(stdout, log_file)
    sys.stderr = Tee(stderr, log_file)
    try:
        sys.exit(main())
    except Exception as exc:
        print("FAILED:", exc)
        sys.exit(1)
    finally:
        sys.stdout = stdout
        sys.stderr = stderr
        log_file.close()
