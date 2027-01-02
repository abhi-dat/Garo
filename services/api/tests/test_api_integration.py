"""Synthetic-only compressed-feed tests for the read-only API pipeline."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from urllib.parse import urlencode

import pytest
import zstandard

from app.main import app


SERIES_ID = "synthetic-api-series"
GAME_ID = "synthetic-api-game"
ROUND_ID = "synthetic-api-round"
PLAYER_ID = "synthetic-api-player"
SESSION_ID = f"{SERIES_ID}:session:1"
SESSION_TWO_ID = f"{SERIES_ID}:session:2"
GAME_TWO_ID = "synthetic-api-game-two"
GAME_THREE_ID = "synthetic-api-game-three"
PLAYER_ALIAS = "Invented Test Alias"


class _Response:
    def __init__(self, status_code: int, body: bytes) -> None:
        self.status_code = status_code
        self.text = body.decode("utf-8")

    def json(self) -> dict[str, object]:
        return json.loads(self.text)


class _ApiClient:
    """Tiny ASGI caller to keep integration tests independent of HTTP clients."""

    def get(self, path: str, params: dict[str, object] | None = None) -> _Response:
        query = urlencode(params or {})
        full_path = path + (f"?{query}" if query else "")
        return asyncio.run(_asgi_get(full_path))


async def _asgi_get(path_with_query: str) -> _Response:
    path, _, query = path_with_query.partition("?")
    sent: list[dict[str, object]] = []
    request_sent = False

    async def receive() -> dict[str, object]:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict[str, object]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": query.encode("ascii"),
        "headers": [],
        "client": ("test-client", 123),
        "server": ("test-server", 80),
    }
    await app(scope, receive, send)
    status = next(
        int(message["status"])
        for message in sent
        if message["type"] == "http.response.start"
    )
    body = b"".join(
        message.get("body", b"")
        for message in sent
        if message["type"] == "http.response.body"
    )
    return _Response(status, body)


def _write_zstd_jsonl(path: Path, records: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = "\n".join(json.dumps(record) for record in records) + "\n"
    path.write_bytes(zstandard.ZstdCompressor().compress(encoded.encode("utf-8")))


def _synthetic_data_root(root: Path) -> Path:
    (root / "val").mkdir(parents=True)
    (root / "meta").mkdir(parents=True)
    (root / "val" / "series.csv").write_text(
        "series_id,file,ability_supplement\n"
        f"{SERIES_ID},feeds/series.jsonl.zst,abilities/supplement.jsonl.zst\n",
        encoding="utf-8",
    )
    (root / "meta" / "games.csv").write_text(
        "title,series_id,game_id,map,session\n"
        f"val,{SERIES_ID},{GAME_ID},Synthetic Arena,synthetic-session-one\n"
        f"val,{SERIES_ID},{GAME_TWO_ID},Synthetic Arena,synthetic-session-two\n"
        f"val,{SERIES_ID},{GAME_THREE_ID},Synthetic Arena,synthetic-session-two\n",
        encoding="utf-8",
    )

    unassigned = {
        "id": "synthetic-pre-session-envelope",
        "occurredAt": "2026-12-31T23:59:59Z",
        "seriesId": SERIES_ID,
        "sequenceNumber": 0,
        "events": [
            {
                "id": "synthetic-unassigned-game-start",
                "type": "series-started-game",
                "game_id": GAME_ID,
            }
        ],
    }
    start = {
        "id": "synthetic-feed-start",
        "occurredAt": "2027-01-01T00:00:00Z",
        "seriesId": SERIES_ID,
        "sequenceNumber": 1,
        "events": [{"id": "synthetic-boundary-start", "type": "grid-started-feed"}],
    }
    game_state = {
        "id": GAME_ID,
        "map": {
            "name": "Synthetic Arena",
            "bounds": {
                "min_x": 0.0,
                "max_x": 100.0,
                "min_y": 0.0,
                "max_y": 200.0,
            },
        },
        "teams": [
            {
                "id": "synthetic-blue-team",
                "players": [
                    {
                        "id": PLAYER_ID,
                        "name": PLAYER_ALIAS,
                        "position": {"x": 25.0, "y": 100.0},
                    }
                ],
            }
        ],
    }
    match_events = [
        {
            "id": "synthetic-game-start",
            "type": "series-started-game",
            "game_id": GAME_ID,
        },
        {
            "id": "synthetic-round-start",
            "type": "game-started-round",
            "game_id": GAME_ID,
            "actor": {"type": "round", "id": ROUND_ID},
        },
        {
            "id": "synthetic-full-snapshot",
            "type": "series-updated-game",
            "game_id": GAME_ID,
            "includesFullState": True,
            "seriesState": {"id": SERIES_ID, "games": [game_state]},
        },
        {
            "id": "synthetic-ability-event",
            "type": "player-used-ability",
            "game_id": GAME_ID,
            "actor": {"type": "player", "id": PLAYER_ID},
        },
        {
            "id": "synthetic-round-end",
            "type": "game-ended-round",
            "game_id": GAME_ID,
            "actor": {"type": "round", "id": ROUND_ID},
        },
        {
            "id": "synthetic-round-two-start",
            "type": "game-started-round",
            "game_id": GAME_ID,
            "actor": {"type": "round", "id": "synthetic-api-round-two"},
        },
        {
            "id": "synthetic-round-two-end",
            "type": "game-ended-round",
            "game_id": GAME_ID,
            "actor": {"type": "round", "id": "synthetic-api-round-two"},
        },
        {
            "id": "synthetic-game-end",
            "type": "series-ended-game",
            "game_id": GAME_ID,
        },
    ]
    match = {
        "id": "synthetic-match-envelope",
        "occurredAt": "2027-01-01T00:00:01Z",
        "seriesId": SERIES_ID,
        "sequenceNumber": 2,
        "events": match_events,
    }
    end = {
        "id": "synthetic-feed-end",
        "occurredAt": "2027-01-01T00:00:02Z",
        "seriesId": SERIES_ID,
        "sequenceNumber": 3,
        "events": [{"id": "synthetic-boundary-end", "type": "grid-ended-feed"}],
    }
    second_start = {
        "id": "synthetic-feed-start-two",
        "occurredAt": "2027-01-02T00:00:00Z",
        "seriesId": SERIES_ID,
        "sequenceNumber": 1,
        "events": [{"id": "synthetic-boundary-start-two", "type": "grid-started-feed"}],
    }
    game_two_state = {
        "id": GAME_TWO_ID,
        "teams": [
            {
                "id": "synthetic-team-two",
                "players": [
                    {
                        "id": "synthetic-player-two",
                        "position": {"x": 50.0, "y": 75.0},
                    }
                ],
            }
        ],
    }
    second_match = {
        "id": "synthetic-match-envelope-two",
        "occurredAt": "2027-01-02T00:00:01Z",
        "seriesId": SERIES_ID,
        "sequenceNumber": 2,
        "events": [
            {
                "id": "synthetic-game-two-start",
                "type": "series-started-game",
                "game_id": GAME_TWO_ID,
            },
            {
                "id": "synthetic-game-two-round-start",
                "type": "game-started-round",
                "game_id": GAME_TWO_ID,
                "actor": {"type": "round", "id": "synthetic-game-two-round"},
            },
            {
                "id": "synthetic-game-two-snapshot",
                "type": "series-updated-game",
                "game_id": GAME_TWO_ID,
                "includesFullState": True,
                "seriesState": {"id": SERIES_ID, "games": [game_two_state]},
            },
            {
                "id": "synthetic-game-two-start-reversal",
                "type": "series-!started-game",
                "game_id": GAME_TWO_ID,
                "reversalOfEventId": "synthetic-game-two-start",
            },
            {
                "id": "synthetic-game-three-start",
                "type": "series-started-game",
                "game_id": GAME_THREE_ID,
            },
            {
                "id": "synthetic-unsupported-reversal",
                "type": "series-!unsupported-transition",
                "game_id": GAME_THREE_ID,
            },
        ],
    }
    second_end = {
        "id": "synthetic-feed-end-two",
        "occurredAt": "2027-01-02T00:00:02Z",
        "seriesId": SERIES_ID,
        "sequenceNumber": 3,
        "events": [{"id": "synthetic-boundary-end-two", "type": "grid-ended-feed"}],
    }
    _write_zstd_jsonl(
        root / "feeds" / "series.jsonl.zst",
        [unassigned, start, match, end, second_start, second_match, second_end],
    )
    _write_zstd_jsonl(
        root / "abilities" / "supplement.jsonl.zst",
        [
            {
                "id": "synthetic-ability-row",
                "series_id": SERIES_ID,
                "game_id": GAME_ID,
                "grid_event_id": "synthetic-ability-event",
                "player_id": PLAYER_ID,
                "ability": "invented-ability",
                "slot": "invented-slot",
                "occurred_at": "2027-01-01T00:00:01Z",
                "in_grid": True,
                "quality": "ok",
                "interpolated": {"position": {"x": 25, "y": 100, "z": 5}},
            },
            {
                "id": "synthetic-unjoined-ability-row",
                "series_id": SERIES_ID,
                "game_id": GAME_ID,
                "grid_event_id": "synthetic-no-matching-event",
                "player_id": PLAYER_ID,
                "ability": "invented-uncertain-ability",
                "slot": "invented-slot",
                "occurred_at": "2027-01-01T00:00:02Z",
                "in_grid": False,
                "quality": "gap_exceeded",
                "interpolated": {"position": {"x": 30, "y": 110, "z": 5}},
            },
        ],
    )
    return root


@pytest.fixture
def api_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _ApiClient:
    data_root = _synthetic_data_root(tmp_path / "synthetic-grid-root")
    monkeypatch.setenv("STL_DATA_DIR", str(data_root))
    return _ApiClient()


def test_synthetic_compressed_pipeline_is_exposed_safely_through_api(api_client: _ApiClient) -> None:
    match_response = api_client.get(f"/matches/{SERIES_ID}")
    game_response = api_client.get(f"/matches/{SERIES_ID}/games/{GAME_ID}")
    round_response = api_client.get(
        f"/matches/{SERIES_ID}/games/{GAME_ID}/rounds/{ROUND_ID}"
    )

    assert match_response.status_code == 200
    assert match_response.json()["game_ids"] == [
        GAME_ID,
        GAME_THREE_ID,
        GAME_TWO_ID,
    ]
    assert "feed_path" not in match_response.text
    assert game_response.status_code == 200
    detail = game_response.json()
    assert detail["game"]["lifecycle_status"] == "finished"
    assert detail["rounds"][0]["round_id"] == ROUND_ID
    assert detail["timeline"]["position_records"][0]["raw_cm"] == {
        "x": 25.0,
        "y": 100.0,
    }
    assert detail["timeline"]["position_records"][0]["bounds_normalized"] == {
        "x": 0.25,
        "y": 0.5,
    }
    assert detail["timeline"]["ability_cast_records"][0]["join_status"] == "joined"
    assert detail["unattributed_ability_casts"][0]["join_status"] == "not_in_grid"
    assert detail["unattributed_ability_casts"][0]["quality"] == "gap_exceeded"
    assert detail["unattributed_ability_casts"][0]["position_status"] == "unusable"
    assert len(detail["rounds"]) == 2
    assert detail["players"][0].startswith("player_")
    assert PLAYER_ID not in game_response.text
    assert PLAYER_ALIAS not in game_response.text
    assert '"state"' not in game_response.text
    assert '"events"' not in game_response.text
    assert round_response.status_code == 200
    assert round_response.json()["round_id"] == ROUND_ID

    rolled_back = api_client.get(f"/matches/{SERIES_ID}/games/{GAME_TWO_ID}")
    unsupported = api_client.get(f"/matches/{SERIES_ID}/games/{GAME_THREE_ID}")
    assert rolled_back.status_code == 200
    assert rolled_back.json()["game"]["lifecycle_status"] == "rolled_back"
    assert rolled_back.json()["rounds"] == []
    assert rolled_back.json()["timeline"]["position_records"] == []
    assert rolled_back.json()["game"]["session_key"] == SESSION_TWO_ID
    assert unsupported.status_code == 200
    assert unsupported.json()["game"]["lifecycle_status"] == "contradictory"
    assert any(
        item["code"] == "unsupported_game_reversal"
        for item in unsupported.json()["diagnostics"]
    )


def test_timeline_pagination_is_bounded_and_filter_compatible(api_client: _ApiClient) -> None:
    endpoint = f"/matches/{SERIES_ID}/games/{GAME_ID}/timeline"
    params = {"session_id": SESSION_ID, "limit": 2}
    first = api_client.get(endpoint, params=params)
    assert first.status_code == 200
    first_body = first.json()
    assert len(first_body["entries"]) == 2
    assert len(first_body["position_records"]) + len(
        first_body["ability_cast_records"]
    ) <= len(first_body["entries"])
    assert first_body["next_cursor"] is not None

    second = api_client.get(
        endpoint,
        params={**params, "cursor": first_body["next_cursor"]},
    )
    assert second.status_code == 200
    ids = [
        item["entry_id"]
        for item in first_body["entries"] + second.json()["entries"]
    ]
    assert len(ids) == len(set(ids))

    invalid_filter = api_client.get(
        endpoint,
        params={
            **params,
            "kind": "kill",
            "cursor": first_body["next_cursor"],
        },
    )
    assert invalid_filter.status_code == 422
    unknown_session = api_client.get(
        endpoint,
        params={"session_id": "not-a-synthetic-session"},
    )
    assert unknown_session.status_code == 422


def test_api_returns_safe_configuration_and_not_found_errors(
    api_client: _ApiClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing_game = api_client.get(
        f"/matches/{SERIES_ID}/games/not-a-synthetic-game"
    )
    assert missing_game.status_code == 404

    monkeypatch.delenv("STL_DATA_DIR")
    unavailable = api_client.get(f"/matches/{SERIES_ID}")
    assert unavailable.status_code == 503
    assert "STL_DATA_DIR" not in unavailable.text
