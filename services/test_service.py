"""Проверка витрины рекомендаций: холодный пользователь, офлайн и смешивание."""

from __future__ import annotations

import sys
from pathlib import Path

import pyarrow.parquet as pq
import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_RECS = REPO_ROOT / "data" / "recommendations"

RECOMMENDATIONS_URL = "http://127.0.0.1:8000"
FEATURES_URL = "http://127.0.0.1:8010"
EVENTS_URL = "http://127.0.0.1:8020"

COLD_USER_ID = 999999999
WARM_USER_ID = 0
K = 10
ONLINE_EVENTS = [53404, 33311009, 178529]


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


def main() -> int:
    print("1) cold user", COLD_USER_ID)
    popular = load_top_popular(K)
    cold = post(f"{RECOMMENDATIONS_URL}/recommendations", user_id=COLD_USER_ID, k=K)["recs"]
    cold_offline = post(
        f"{RECOMMENDATIONS_URL}/recommendations_offline", user_id=COLD_USER_ID, k=K
    )["recs"]
    assert_recs(cold, K, "cold /recommendations")
    assert cold == popular, f"cold recs {cold} != top_popular {popular}"
    assert cold_offline == popular, f"cold offline {cold_offline} != top_popular {popular}"
    print("   ok:", cold)

    print("2) warm user", WARM_USER_ID, "offline")
    expected_offline = load_user_offline(WARM_USER_ID, K)
    warm_offline = post(
        f"{RECOMMENDATIONS_URL}/recommendations_offline", user_id=WARM_USER_ID, k=K
    )["recs"]
    assert_recs(warm_offline, K, "warm /recommendations_offline")
    assert warm_offline == expected_offline, (
        f"offline {warm_offline} != parquet {expected_offline}"
    )
    print("   ok:", warm_offline)

    print("3) add online events and mix")
    for item_id in ONLINE_EVENTS:
        post(f"{EVENTS_URL}/put", user_id=WARM_USER_ID, item_id=item_id)
    events = post(f"{EVENTS_URL}/get", user_id=WARM_USER_ID, k=3)["events"]
    assert events == list(reversed(ONLINE_EVENTS)), f"unexpected events: {events}"

    similar = post(f"{FEATURES_URL}/similar_items", item_id=ONLINE_EVENTS[0], k=3)
    assert similar["item_id_2"], "similar_items returned empty list"

    online = post(
        f"{RECOMMENDATIONS_URL}/recommendations_online", user_id=WARM_USER_ID, k=K
    )["recs"]
    mixed = post(f"{RECOMMENDATIONS_URL}/recommendations", user_id=WARM_USER_ID, k=K)[
        "recs"
    ]
    offline_full = post(
        f"{RECOMMENDATIONS_URL}/recommendations_offline", user_id=WARM_USER_ID, k=100
    )["recs"]
    online_full = post(
        f"{RECOMMENDATIONS_URL}/recommendations_online", user_id=WARM_USER_ID, k=100
    )["recs"]

    assert_recs(online, K, "warm /recommendations_online")
    assert_recs(mixed, K, "warm /recommendations")
    assert online, "online recommendations are empty after events"
    assert not set(online) & set(ONLINE_EVENTS), (
        f"online recs contain already listened tracks: {online}"
    )

    expected_mixed = blend(online_full, offline_full, K)
    assert mixed == expected_mixed, f"mixed {mixed} != expected {expected_mixed}"
    assert mixed[0] == online_full[0], "first position should be online"
    if len(mixed) > 1:
        assert mixed[1] in (offline_full[0], online_full[1], online_full[0])
    print("   events:", events)
    print("   online:", online)
    print("   mixed:", mixed)
    print("ok")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print("FAILED:", exc)
        sys.exit(1)
