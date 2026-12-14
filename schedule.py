"""Ventana de 'Jornada NBA' (12:00 Madrid hoy -> 12:00 Madrid manana) y calendario de partidos."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import List, Optional, Tuple
from zoneinfo import ZoneInfo

from nba_api.stats.static import teams as static_teams

import config
from utils import http_json, log

ES = ZoneInfo(config.TZ_ES)
NY = ZoneInfo(config.TZ_US)


@dataclass
class Game:
    game_id: str
    start_utc: datetime
    home_id: int
    away_id: int
    home_name: str
    away_name: str
    home_abbr: str
    away_abbr: str
    source: str = "nba"

    @property
    def start_es(self) -> datetime:
        return self.start_utc.astimezone(ES)

    @property
    def time_es(self) -> str:
        return self.start_es.strftime("%H:%M")

    @property
    def et_date(self) -> date:
        return self.start_utc.astimezone(NY).date()


def jornada_window(ref_date: Optional[date] = None) -> Tuple[datetime, datetime, date]:
    """Devuelve (inicio, fin_exclusivo, fecha_jornada). Inicio = 12:00 Madrid de ref_date; fin = 12:00 del dia siguiente
    (es decir, el ultimo instante incluido es las 11:59:59)."""
    if ref_date is None:
        ref_date = datetime.now(ES).date()
    start = datetime.combine(ref_date, time(12, 0), tzinfo=ES)
    end = datetime.combine(ref_date + timedelta(days=1), time(12, 0), tzinfo=ES)
    return start, end, ref_date


def team_tables():
    allt = static_teams.get_teams()
    by_id = {t["id"]: t for t in allt}
    by_abbr = {t["abbreviation"]: t for t in allt}
    by_name = {}
    from utils import norm_team
    for t in allt:
        by_name[norm_team(t["full_name"])] = t
        by_name[norm_team(t["nickname"])] = t
    return by_id, by_abbr, by_name


def _mk_game(gid, start_utc, home, away, source) -> Game:
    return Game(str(gid), start_utc, home["id"], away["id"], home["full_name"], away["full_name"],
                home["abbreviation"], away["abbreviation"], source)


def _from_nba_cdn(start: datetime, end: datetime) -> List[Game]:
    by_id, _, _ = team_tables()
    data = http_json("https://cdn.nba.com/static/json/staticData/scheduleLeagueV2.json", ttl_sec=3 * 3600, timeout=60)
    out: List[Game] = []
    for gd in data["leagueSchedule"]["gameDates"]:
        for g in gd.get("games", []):
            raw = g.get("gameDateTimeUTC")
            if not raw:
                continue
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc)
            if not (start <= dt < end):
                continue
            if str(g["gameId"]).startswith("001"):  # pretemporada
                continue
            h, a = by_id.get(g["homeTeam"]["teamId"]), by_id.get(g["awayTeam"]["teamId"])
            if h and a:
                out.append(_mk_game(g["gameId"], dt, h, a, "nba_cdn"))
    return out


def _from_espn(start: datetime, end: datetime, ref_date: date) -> List[Game]:
    _, _, by_name = team_tables()
    from utils import norm_team
    out: List[Game] = []
    for d in (ref_date - timedelta(days=1), ref_date, ref_date + timedelta(days=1)):
        js = http_json("https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard",
                       params={"dates": d.strftime("%Y%m%d")}, ttl_sec=1800)
        for ev in js.get("events", []):
            dt = datetime.fromisoformat(ev["date"].replace("Z", "+00:00")).astimezone(timezone.utc)
            if not (start <= dt < end):
                continue
            comp = ev["competitions"][0]["competitors"]
            home = next(c for c in comp if c["homeAway"] == "home")["team"]["displayName"]
            away = next(c for c in comp if c["homeAway"] == "away")["team"]["displayName"]
            h, a = by_name.get(norm_team(home)), by_name.get(norm_team(away))
            if h and a:
                out.append(_mk_game(ev["id"], dt, h, a, "espn"))
    return out


def games_in_window(ref_date: Optional[date] = None) -> Tuple[List[Game], datetime, datetime, date]:
    start, end, jd = jornada_window(ref_date)
    s_utc, e_utc = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    games: List[Game] = []
    try:
        games = _from_nba_cdn(s_utc, e_utc)
    except Exception as exc:  # noqa: BLE001
        log.warning("Calendario NBA CDN no disponible (%s). Pruebo ESPN...", str(exc)[:80])
    if not games:
        try:
            games = _from_espn(s_utc, e_utc, jd)
        except Exception as exc:  # noqa: BLE001
            log.warning("Calendario ESPN no disponible: %s", str(exc)[:80])
    uniq = {}
    for g in games:
        uniq[(g.home_id, g.away_id)] = g
    games = sorted(uniq.values(), key=lambda g: g.start_utc)
    return games, start, end, jd


def season_string(d: date) -> str:
    y = d.year if d.month >= 10 else d.year - 1
    return f"{y}-{str(y + 1)[-2:]}"
