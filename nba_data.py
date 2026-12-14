"""Datos NBA: nba_api (stats.nba.com) + cruce opcional con Basketball Reference.

Contrato que usa el resto del sistema (el modo demo implementa el mismo):
    load()                          -> descarga todas las tablas de liga
    league_avgs()                   -> dict(ortg, pace, ppg)
    team_profile(team_id, game)     -> dict con ratings, forma, splits y contexto de calendario
    h2h(home_id, away_id)           -> lista de ultimos enfrentamientos
    roster(team_id)                 -> lista de perfiles de jugador
    dvp(opp_team_id, group)         -> factores defensa-vs-posicion por estadistica
    player_vs_opp(pid, opp_abbr)    -> promedios del jugador contra ese rival
"""
from __future__ import annotations

import io
import re
from datetime import date, timedelta
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

import config
from schedule import Game, season_string, team_tables
from utils import NBA_HEADERS, http_text, log, norm_team, polite_sleep, retry_call, safe_float, norm_name, cached_call

STAT_COL = {"points": "PTS", "assists": "AST", "threes": "FG3M", "rebounds": "REB"}
CACHE_TTL = 4 * 3600


class NBAData:
    def __init__(self, ref_date: date):
        self.ref_date = ref_date
        self.season = season_string(ref_date)
        _y = int(self.season[:4]) - 1
        self.prev_season = f"{_y}-{str(_y + 1)[-2:]}"
        self.by_id, self.by_abbr, self.by_name = team_tables()
        self.team_adv: Dict[str, pd.DataFrame] = {}
        self.team_base = pd.DataFrame()
        self.team_opp = pd.DataFrame()
        self.tlog = pd.DataFrame()
        self.tlog_prev = pd.DataFrame()
        self.plog = pd.DataFrame()
        self.padv: Dict[str, pd.DataFrame] = {}
        self.pos_group: Dict[int, str] = {}
        self.br: Dict[str, dict] = {}
        self._dvp: Dict[tuple, dict] = {}
        self._profiles: Dict[int, dict] = {}

    # ------------------------------------------------------------------ descarga
    def _nba(self, endpoint_cls, tag: str, **kw) -> pd.DataFrame:
        key = f"nba::{self.season}::{self.ref_date}::{tag}"

        def go():
            def call():
                polite_sleep()
                ep = endpoint_cls(timeout=90, headers=NBA_HEADERS, proxy=config.PROXY_URL, **kw)
                return ep.get_data_frames()[0]
            return retry_call(call, tries=4, base=3.0, what=f"nba_api {tag}")
        return cached_call(key, CACHE_TTL, go)

    def load(self) -> None:
        from nba_api.stats.endpoints import (leaguedashplayerstats, leaguedashteamstats, leaguegamelog, playerindex)
        S = self.season
        st = "Regular Season"
        log.info("Descargando estadisticas de equipos (%s)...", S)
        specs = {"season": dict(last_n_games=0), "l10": dict(last_n_games=10), "l5": dict(last_n_games=5),
                 "home": dict(location_nullable="Home"), "road": dict(location_nullable="Road")}
        for k, extra in specs.items():
            self.team_adv[k] = self._nba(leaguedashteamstats.LeagueDashTeamStats, f"team_adv_{k}", season=S,
                                         season_type_all_star=st, measure_type_detailed_defense="Advanced",
                                         per_mode_detailed="PerGame", **extra)
        self.team_base = self._nba(leaguedashteamstats.LeagueDashTeamStats, "team_base", season=S,
                                   season_type_all_star=st, measure_type_detailed_defense="Base",
                                   per_mode_detailed="PerGame")
        self.team_opp = self._nba(leaguedashteamstats.LeagueDashTeamStats, "team_opp", season=S,
                                  season_type_all_star=st, measure_type_detailed_defense="Opponent",
                                  per_mode_detailed="PerGame")
        log.info("Descargando game logs de equipos y jugadores...")
        self.tlog = self._nba(leaguegamelog.LeagueGameLog, "tlog", season=S, season_type_all_star=st,
                              player_or_team_abbreviation="T")
        try:
            self.tlog_prev = self._nba(leaguegamelog.LeagueGameLog, "tlog_prev", season=self.prev_season,
                                       season_type_all_star=st, player_or_team_abbreviation="T")
        except Exception as exc:  # noqa: BLE001
            log.warning("Sin log de temporada previa para H2H: %s", str(exc)[:80])
        self.plog = self._nba(leaguegamelog.LeagueGameLog, "plog", season=S, season_type_all_star=st,
                              player_or_team_abbreviation="P")
        for df in (self.tlog, self.tlog_prev, self.plog):
            if not df.empty:
                df["GAME_DATE"] = pd.to_datetime(df["GAME_DATE"])
        self.plog = self.plog[self.plog["GAME_DATE"].dt.date < self.ref_date + timedelta(days=1)]
        log.info("Descargando uso (USG%%) y PIE de jugadores...")
        for k, n in (("season", 0), ("l10", 10), ("l5", 5)):
            self.padv[k] = self._nba(leaguedashplayerstats.LeagueDashPlayerStats, f"p_adv_{k}", season=S,
                                     season_type_all_star=st, measure_type_detailed_defense="Advanced",
                                     per_mode_detailed="PerGame", last_n_games=n)
        try:
            pi = self._nba(playerindex.PlayerIndex, "pindex", season=S)
            self.pos_group = {int(r.PERSON_ID): str(r.POSITION)[:1].upper() for r in pi.itertuples()
                              if isinstance(r.POSITION, str) and r.POSITION}
        except Exception as exc:  # noqa: BLE001
            log.warning("PlayerIndex no disponible (%s). Posiciones por heuristica.", str(exc)[:80])
        self._fill_positions_heuristic()
        if config.BR_ENABLED:
            self.br = self._fetch_br()
        log.info("Datos NBA cargados.")

    def _fill_positions_heuristic(self) -> None:
        g = self.plog.groupby("PLAYER_ID").agg(m=("MIN", "sum"), a=("AST", "sum"), r=("REB", "sum"))
        for pid, row in g.iterrows():
            if int(pid) in self.pos_group or row.m <= 0:
                continue
            a36, r36 = row.a / row.m * 36, row.r / row.m * 36
            self.pos_group[int(pid)] = "G" if a36 >= 5 else ("C" if r36 >= 9 else "F")
        self.pos_group = {k: (v if v in ("G", "F", "C") else "F") for k, v in self.pos_group.items()}

    def _fetch_br(self) -> Dict[str, dict]:
        """Cruce con Basketball Reference (ORtg/DRtg/Pace). Tolerante a bloqueos (429/403)."""
        yr = int(self.season[:4]) + 1
        url = f"https://www.basketball-reference.com/leagues/NBA_{yr}.html"
        try:
            polite_sleep(3.0)
            html = http_text(url, ttl_sec=CACHE_TTL)
            html = html.replace("<!--", "").replace("-->", "")
            for tid in ("advanced-team", "misc_stats"):
                try:
                    tbl = pd.read_html(io.StringIO(html), attrs={"id": tid})[0]
                except Exception:  # noqa: BLE001
                    continue
                tbl.columns = [c[-1] if isinstance(c, tuple) else c for c in tbl.columns]
                out = {}
                for r in tbl.to_dict("records"):
                    name = str(r.get("Team", ""))
                    if not name or "League" in name:
                        continue
                    out[norm_team(name)] = {"ortg": safe_float(r.get("ORtg"), np.nan),
                                            "drtg": safe_float(r.get("DRtg"), np.nan),
                                            "pace": safe_float(r.get("Pace"), np.nan)}
                if out:
                    log.info("Basketball Reference cruzado (%d equipos).", len(out))
                    return out
        except Exception as exc:  # noqa: BLE001
            log.warning("Basketball Reference no disponible (%s). Se continua solo con nba_api.", str(exc)[:80])
        return {}

    # ------------------------------------------------------------------ liga
    def league_avgs(self) -> dict:
        a = self.team_adv["season"]
        return {"ortg": float(a["OFF_RATING"].mean()), "pace": float(a["PACE"].mean()),
                "ppg": float(self.team_base["PTS"].mean())}

    # ------------------------------------------------------------------ equipos
    @staticmethod
    def _row(df: pd.DataFrame, tid: int) -> Optional[pd.Series]:
        r = df[df["TEAM_ID"] == tid]
        return r.iloc[0] if len(r) else None

    def _blend(self, tid: int, col: str) -> float:
        vals, wts = [], []
        for k, w in config.TEAM_W.items():
            r = self._row(self.team_adv[k], tid)
            if r is not None and not pd.isna(r[col]):
                vals.append(float(r[col]))
                wts.append(w)
        return float(np.average(vals, weights=wts)) if vals else float("nan")

    def _rest_context(self, tid: int, game_et: date, is_home: bool) -> dict:
        t = self.tlog[(self.tlog["TEAM_ID"] == tid) & (self.tlog["GAME_DATE"].dt.date < game_et)].sort_values("GAME_DATE")
        if t.empty:
            return {"rest_days": 3, "b2b": False, "games_last4": 1, "road_trip": 0, "last_loc": "-"}
        last = t.iloc[-1]["GAME_DATE"].date()
        rest = (game_et - last).days - 1
        g4 = int((t["GAME_DATE"].dt.date >= game_et - timedelta(days=3)).sum()) + 1
        trip = 0
        for m in reversed(t["MATCHUP"].tolist()):
            if "@" in m:
                trip += 1
            else:
                break
        if not is_home:
            trip += 1
        else:
            trip = 0
        return {"rest_days": int(rest), "b2b": rest == 0, "games_last4": g4, "road_trip": trip,
                "last_loc": "fuera" if "@" in t.iloc[-1]["MATCHUP"] else "casa"}

    def team_profile(self, team_id: int, game: Game) -> dict:
        is_home = team_id == game.home_id
        t = self.by_id[team_id]
        base = self._row(self.team_adv["season"], team_id)
        if base is None:
            raise RuntimeError(f"Sin estadisticas para {t['full_name']}")
        ortg, drtg, pace = self._blend(team_id, "OFF_RATING"), self._blend(team_id, "DEF_RATING"), self._blend(team_id, "PACE")
        br = self.br.get(norm_team(t["full_name"]))
        br_used = False
        if br and not any(np.isnan(v) for v in br.values()):
            ortg, drtg, pace = 0.85 * ortg + 0.15 * br["ortg"], 0.85 * drtg + 0.15 * br["drtg"], 0.85 * pace + 0.15 * br["pace"]
            br_used = True
        loc = self._row(self.team_adv["home" if is_home else "road"], team_id)
        l5, l10 = self._row(self.team_adv["l5"], team_id), self._row(self.team_adv["l10"], team_id)
        tl = self.tlog[self.tlog["TEAM_ID"] == team_id].sort_values("GAME_DATE")
        totals = (2 * tl["PTS"] - tl["PLUS_MINUS"]) if len(tl) else pd.Series([225.0])
        rec = lambda n: f"{int((tl.tail(n)['WL'] == 'W').sum())}-{int((tl.tail(n)['WL'] == 'L').sum())}"
        base_row = self._row(self.team_base, team_id)
        opp_row = self._row(self.team_opp, team_id)
        net_season = float(base["NET_RATING"])
        return {
            "id": team_id, "name": t["full_name"], "abbr": t["abbreviation"], "is_home": is_home,
            "ortg": ortg, "drtg": drtg, "pace": pace, "br_used": br_used,
            "net_season": net_season,
            "net_l10": float(l10["NET_RATING"]) if l10 is not None else net_season,
            "net_l5": float(l5["NET_RATING"]) if l5 is not None else net_season,
            "net_loc": float(loc["NET_RATING"]) if loc is not None else net_season,
            "loc_gp": int(loc["GP"]) if loc is not None else 0,
            "ortg_season": float(base["OFF_RATING"]), "drtg_season": float(base["DEF_RATING"]),
            "pace_season": float(base["PACE"]),
            "reb_pct": float(base["REB_PCT"]), "gp": int(base["GP"]),
            "record": f"{int(base['W'])}-{int(base['L'])}", "rec_l5": rec(5), "rec_l10": rec(10),
            "ppg": float(base_row["PTS"]) if base_row is not None else 114.0,
            "fg3m_for": float(base_row["FG3M"]) if base_row is not None else float("nan"),
            "fg3m_against": float(opp_row["OPP_FG3M"]) if opp_row is not None else float("nan"),
            "avg_total_season": float(totals.mean()), "avg_total_l10": float(totals.tail(10).mean()),
            "rest": self._rest_context(team_id, game.et_date, is_home),
        }

    def h2h(self, home_id: int, away_id: int) -> List[dict]:
        ha, aa = self.by_id[home_id]["abbreviation"], self.by_id[away_id]["abbreviation"]
        frames = [d for d in (self.tlog_prev, self.tlog) if not d.empty]
        if not frames:
            return []
        df = pd.concat(frames)
        df = df[(df["TEAM_ID"] == home_id) & (df["MATCHUP"].str.contains(aa))].sort_values("GAME_DATE", ascending=False).head(5)
        out = []
        for r in df.itertuples():
            pts, opp = int(r.PTS), int(r.PTS - r.PLUS_MINUS)
            out.append({"date": r.GAME_DATE.strftime("%Y-%m-%d"), "margin_home_team": float(r.PLUS_MINUS),
                        "text": f"{ha} {pts}-{opp} {aa} ({'casa' if 'vs.' in r.MATCHUP else 'fuera'})"})
        return out

    # ------------------------------------------------------------------ jugadores
    def roster(self, team_id: int) -> List[dict]:
        if team_id in self._profiles:
            return self._profiles[team_id]
        pl = self.plog
        last = pl.sort_values("GAME_DATE").groupby("PLAYER_ID").tail(1)
        ids = last[last["TEAM_ID"] == team_id]["PLAYER_ID"].tolist()
        profs = []
        tl = self.tlog[self.tlog["TEAM_ID"] == team_id].sort_values("GAME_DATE").tail(10)
        last10_dates = set(tl["GAME_DATE"].dt.date)
        for pid in ids:
            p = self._player_profile(int(pid), team_id)
            if p and p["mpg"]["season"] >= 8 and p["gp"] >= 5:
                pg = self.plog[(self.plog["PLAYER_ID"] == pid)]
                p["played_last10"] = int(pg["GAME_DATE"].dt.date.isin(last10_dates).sum())
                p["team_games_last10"] = len(last10_dates)
                profs.append(p)
        profs.sort(key=lambda p: -(p["mpg"]["l10"] or p["mpg"]["season"]))
        self._profiles[team_id] = profs[:14]
        return self._profiles[team_id]

    def _adv_val(self, key: str, pid: int, col: str, default: float) -> float:
        d = self.padv.get(key)
        if d is None or d.empty:
            return default
        r = d[d["PLAYER_ID"] == pid]
        return safe_float(r.iloc[0][col], default) if len(r) else default

    def _player_profile(self, pid: int, team_id: int) -> Optional[dict]:
        g = self.plog[(self.plog["PLAYER_ID"] == pid) & (self.plog["MIN"] >= 6)].sort_values("GAME_DATE", ascending=False)
        if len(g) < 3:
            return None
        wins = {"l5": g.head(5), "l10": g.head(10), "l20": g.head(20), "season": g}
        mpg = {k: float(v["MIN"].mean()) for k, v in wins.items()}
        rates, avgs, var, mean20 = {}, {}, {}, {}
        for stat, col in STAT_COL.items():
            rates[stat] = {k: float(v[col].sum() / max(v["MIN"].sum(), 1)) for k, v in wins.items()}
            avgs[stat] = float(g[col].mean())
            l20 = g.head(20)[col]
            mean20[stat] = float(l20.mean())
            var[stat] = float(l20.var(ddof=1)) if len(l20) >= 6 else None
        return {
            "id": pid, "name": str(g.iloc[0]["PLAYER_NAME"]), "norm": norm_name(g.iloc[0]["PLAYER_NAME"]),
            "team_id": team_id, "group": self.pos_group.get(pid, "F"), "gp": int(len(g)),
            "mpg": mpg, "rates": rates, "avg": avgs, "var": var, "mean20": mean20,
            "usg": self._adv_val("season", pid, "USG_PCT", 0.18), "usg_l10": self._adv_val("l10", pid, "USG_PCT", 0.18),
            "pie": self._adv_val("season", pid, "PIE", 0.09),
            "days_since": (pd.Timestamp(self.ref_date) - g.iloc[0]["GAME_DATE"]).days,
        }

    def player_vs_opp(self, pid: int, opp_abbr: str) -> dict:
        g = self.plog[(self.plog["PLAYER_ID"] == pid) & (self.plog["MATCHUP"].str.contains(opp_abbr)) & (self.plog["MIN"] >= 6)]
        if g.empty:
            return {"n": 0}
        out = {"n": int(len(g))}
        for stat, col in STAT_COL.items():
            out[stat] = float(g[col].mean())
        out["min"] = float(g["MIN"].mean())
        return out

    # ------------------------------------------------------------------ DvP
    def dvp(self, opp_team_id: int, group: str) -> dict:
        if not self._dvp:
            self._build_dvp()
        return self._dvp.get((opp_team_id, group), {s: 1.0 for s in STAT_COL})

    def _build_dvp(self) -> None:
        df = self.plog[self.plog["MIN"] >= 12].copy()
        df["group"] = df["PLAYER_ID"].map(self.pos_group)
        df["opp"] = df["MATCHUP"].str.extract(r"(?:vs\.|@)\s*([A-Z]{2,3})")[0]
        df = df.dropna(subset=["group", "opp"])
        lg = df.groupby("group")[["MIN"] + list(STAT_COL.values())].sum()
        tm = df.groupby(["opp", "group"])[["MIN"] + list(STAT_COL.values())].sum()
        abbr_to_id = {a: t["id"] for a, t in self.by_abbr.items()}
        for (opp, grp), row in tm.iterrows():
            if opp not in abbr_to_id or row["MIN"] < 300:
                continue
            fac = {}
            for stat, col in STAT_COL.items():
                lg_rate = lg.loc[grp, col] / lg.loc[grp, "MIN"]
                ratio = (row[col] / row["MIN"]) / lg_rate if lg_rate else 1.0
                fac[stat] = float(np.clip(1 + (ratio - 1) * 0.6, 0.88, 1.12))
            self._dvp[(abbr_to_id[opp], grp)] = fac
        self._dvp[(-1, "-")] = {}
