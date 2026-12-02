"""Today's games still show up (and get predicted) when the live feed fails."""
from datetime import datetime, timezone
from unittest import mock

import db
from pipeline import games_today


def _sched(gid, date, start, home, away):
    return {"game_id": gid, "season": "2026-27", "game_date": date, "start_time_utc": start,
            "status": 1, "home_team_id": home, "home_tricode": f"T{home:02d}",
            "home_team": f"Home {home}", "home_score": None, "away_team_id": away,
            "away_tricode": f"T{away:02d}", "away_team": f"Away {away}", "away_score": None}


class FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):   # Tuesday 2026-12-01, 4pm Eastern
        moment = datetime(2026, 12, 1, 21, 0, tzinfo=timezone.utc)
        return moment.astimezone(tz) if tz else moment


def _seed_schedule():
    with db.get_conn() as conn:
        db.upsert(conn, "schedule", [
            _sched("0022600300", "2026-12-01", "2026-12-02T00:00:00Z", 1, 2),   # 7pm ET
            _sched("0022600301", "2026-12-01", "2026-12-01T20:00:00Z", 3, 4),   # already started
            _sched("0022600302", "2026-12-02", "2026-12-03T00:00:00Z", 5, 6),   # tomorrow
        ], ["game_id"])


def _saved():
    with db.get_conn() as conn:
        return {r["game_id"]: r for r in db.fetch_all(conn, "SELECT * FROM games")}


def test_feed_failure_falls_back_to_schedule():
    _seed_schedule()
    with mock.patch.object(games_today, "datetime", FrozenDatetime), \
         mock.patch.object(games_today, "fetch_todays_games", side_effect=ConnectionError("403")):
        games_today.update_todays_games()
    saved = _saved()
    assert set(saved) == {"0022600300", "0022600301"}
    assert saved["0022600300"]["status"] == 1
    assert saved["0022600300"]["status_text"] == "7:00 pm ET"
    assert saved["0022600301"]["status"] == 2


def test_stale_feed_adds_today_without_clobbering_live_data():
    _seed_schedule()
    live = {**_sched("0022600301", "2026-12-01", "2026-12-01T20:00:00Z", 3, 4),
            "status": 2, "status_text": "Q3 5:12", "home_score": 70, "away_score": 66,
            "updated_at": "x"}
    live.pop("season")
    with db.get_conn() as conn:
        db.upsert(conn, "games", [live], ["game_id"])
    with mock.patch.object(games_today, "datetime", FrozenDatetime), \
         mock.patch.object(games_today, "fetch_todays_games", return_value=("2026-11-30", [])):
        games_today.update_todays_games()
    saved = _saved()
    assert saved["0022600300"]["status"] == 1             # filled in from the schedule
    assert saved["0022600301"]["home_score"] == 70        # live score left alone
