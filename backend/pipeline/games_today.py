"""Fetch today's games and live scores from the NBA live scoreboard.

The live feed is the best source (it has scores and game status), but it can
fail from cloud servers or keep showing yesterday's games well into the next
morning. When that happens, today's games are filled in from the season
schedule saved in the database, so the site still moves to the new day and the
model can predict every game before tip-off.
"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from db import fetch_all, get_conn, upsert

EASTERN = ZoneInfo("America/New_York")   # the NBA's schedule day is Eastern time


def fetch_todays_games():
    """Return (game_date, list of game dicts) for the NBA's current scoreboard day."""
    from nba_api.live.nba.endpoints import scoreboard

    board = scoreboard.ScoreBoard().get_dict()["scoreboard"]
    now = datetime.now(timezone.utc).isoformat()

    games = []
    for g in board["games"]:
        home, away = g["homeTeam"], g["awayTeam"]
        games.append({
            "game_id": g["gameId"],
            "game_date": board["gameDate"],
            "start_time_utc": g.get("gameTimeUTC"),
            "status": g.get("gameStatus"),
            "status_text": (g.get("gameStatusText") or "").strip(),
            "home_team_id": home["teamId"],
            "home_team": f'{home["teamCity"]} {home["teamName"]}',
            "home_tricode": home["teamTricode"],
            "home_score": home.get("score"),
            "away_team_id": away["teamId"],
            "away_team": f'{away["teamCity"]} {away["teamName"]}',
            "away_tricode": away["teamTricode"],
            "away_score": away.get("score"),
            "updated_at": now,
        })
    return board["gameDate"], games


def parse_utc(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def tipoff_text(start):
    """'7:30 pm ET', the same style the live scoreboard uses."""
    local = start.astimezone(EASTERN)
    return f"{local.strftime('%I:%M').lstrip('0')} {local.strftime('%p').lower()} ET"


def games_from_schedule(day):
    """Today's games from the saved schedule, for when the live feed lets us down.
    Games that haven't tipped off are 'scheduled' (and get predictions); ones
    that already started are 'live' with no score until the feed catches up."""
    with get_conn() as conn:
        rows = fetch_all(conn, "SELECT * FROM schedule WHERE game_date = :d", d=day)

    now = datetime.now(timezone.utc)
    games = []
    for r in rows:
        start = parse_utc(r["start_time_utc"])
        started = start is not None and start <= now
        games.append({
            "game_id": r["game_id"],
            "game_date": day,
            "start_time_utc": r["start_time_utc"],
            "status": 2 if started else 1,
            "status_text": "In progress" if started else (tipoff_text(start) if start else ""),
            "home_team_id": r["home_team_id"],
            "home_team": r["home_team"],
            "home_tricode": r["home_tricode"],
            "home_score": None,
            "away_team_id": r["away_team_id"],
            "away_team": r["away_team"],
            "away_tricode": r["away_tricode"],
            "away_score": None,
            "updated_at": now.isoformat(),
        })
    return games


def known_game_ids(ids):
    """Games the live feed already reported (a score, or final), so the schedule
    never overwrites real live data. Schedule-only rows can still be refreshed."""
    if not ids:
        return set()
    with get_conn() as conn:
        rows = fetch_all(conn, "SELECT game_id FROM games "
                               "WHERE status = 3 OR home_score IS NOT NULL")
    return {r["game_id"] for r in rows} & set(ids)


def save_games(games):
    with get_conn() as conn:
        upsert(conn, "games", games, keys=["game_id"])


def update_todays_games():
    today = datetime.now(EASTERN).date().isoformat()

    try:
        feed_date, games = fetch_todays_games()
    except Exception as e:  # blocked, timed out, or the feed changed shape
        print(f"[games] live scoreboard failed ({e.__class__.__name__}: {e})")
        feed_date, games = None, []

    if games:
        save_games(games)
        print(f"[games] {len(games)} games saved for {feed_date} (live scoreboard)")

    if feed_date == today:
        return games

    # The feed is down or still on an earlier day: fill today in from the schedule.
    backup = games_from_schedule(today)
    have = known_game_ids([g["game_id"] for g in backup])
    backup = [g for g in backup if g["game_id"] not in have]
    if backup:
        save_games(backup)
    print(f"[games] scoreboard is on {feed_date or 'nothing'}, today is {today}: "
          f"added {len(backup)} games from the saved schedule")
    return games + backup
