"""Modo demo: datos sinteticos pero coherentes para probar el sistema de punta a punta sin APIs ni red."""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

import numpy as np

import config
import pipeline
from injuries import build_injuries
from odds import GameOdds, Offer
from player_model import dist_probs, STATS
from schedule import Game, jornada_window, team_tables, ES
from utils import norm_name, round_half

FIRST = ["Aaron", "Brian", "Caleb", "Derek", "Ethan", "Felix", "Gavin", "Hugo", "Ivan", "Jonas"]
STAT_COL = {"points": "PTS", "assists": "AST", "threes": "FG3M", "rebounds": "REB"}


class DemoData:
    def __init__(self, ids):
        self.by_id, self.by_abbr, _ = team_tables()
        self.rng = np.random.default_rng(11)
        self.t = {}
        for tid in ids:
            r = np.random.default_rng(tid)
            self.t[tid] = {"ortg": r.normal(114, 3.5), "drtg": r.normal(114, 3.5), "pace": r.normal(99.5, 1.8)}

    def league_avgs(self):
        return {"ortg": 114.0, "pace": 99.5, "ppg": 114.0}

    def team_profile(self, tid, game):
        r = np.random.default_rng(tid + 1)
        t = self.t[tid]
        is_home = tid == game.home_id
        net = t["ortg"] - t["drtg"]
        b2b = bool(r.random() < 0.25)
        return {"id": tid, "name": self.by_id[tid]["full_name"], "abbr": self.by_id[tid]["abbreviation"], "is_home": is_home,
                "ortg": t["ortg"] + r.normal(0, 1), "drtg": t["drtg"] + r.normal(0, 1), "pace": t["pace"], "br_used": False,
                "net_season": net, "net_l10": net + r.normal(0, 3), "net_l5": net + r.normal(0, 4), "net_loc": net + r.normal(0, 2),
                "loc_gp": 14, "ortg_season": t["ortg"], "drtg_season": t["drtg"], "pace_season": t["pace"], "reb_pct": 0.5,
                "gp": 26, "record": "15-11", "rec_l5": "3-2", "rec_l10": "6-4", "ppg": t["ortg"] * t["pace"] / 100,
                "fg3m_for": 13.5, "fg3m_against": 13.0, "avg_total_season": 226.0 + r.normal(0, 4), "avg_total_l10": 226.0 + r.normal(0, 5),
                "rest": {"rest_days": 0 if b2b else int(r.integers(1, 4)), "b2b": b2b, "games_last4": 3 if b2b else 1,
                         "road_trip": 0 if is_home else int(r.integers(1, 5)), "last_loc": "casa"}}

    def h2h(self, h, a):
        return [{"date": "2026-11-02", "margin_home_team": 4.0, "text": "DEMO 112-108 DEMO"}]

    def roster(self, tid):
        r = np.random.default_rng(tid + 100)
        ab = self.by_id[tid]["abbreviation"]
        out = []
        mins = [35, 33, 31, 29, 27, 24, 21, 18, 15, 12]
        for i, m in enumerate(mins):
            grp = ["G", "G", "F", "F", "C", "G", "F", "C", "G", "F"][i]
            skill = 1.0 + (0.5 if i < 2 else 0.0) + r.normal(0, 0.1)
            base = {"points": 0.62 * skill, "assists": (0.20 if grp == "G" else 0.10) * skill,
                    "threes": 0.09 * skill, "rebounds": (0.30 if grp == "C" else 0.15)}
            rates = {s: {k: base[s] * (1 + r.normal(0, 0.06)) for k in ("l5", "l10", "l20", "season")} for s in STATS}
            avg = {s: base[s] * m for s in STATS}
            name = f"{FIRST[i]} {ab.title()}son"
            out.append({"id": tid * 100 + i, "name": name, "norm": norm_name(name), "team_id": tid,
                        "group": grp, "gp": 24, "mpg": {"l5": m, "l10": m, "l20": m, "season": m}, "rates": rates, "avg": avg,
                        "var": {s: (avg[s] * (0.9 if s != "points" else 0.9 * avg[s] / 3 + 6)) for s in STATS},
                        "mean20": avg, "usg": 0.28 - i * 0.012, "usg_l10": 0.28 - i * 0.012,
                        "pie": 0.19 - i * 0.012, "days_since": 1, "played_last10": 10, "team_games_last10": 10})
        return out

    def dvp(self, opp_id, group):
        r = np.random.default_rng(opp_id + ord(group))
        return {s: float(np.clip(1 + r.normal(0, 0.05), 0.9, 1.1)) for s in STATS}

    def player_vs_opp(self, pid, opp_abbr):
        return {"n": 0}


def _fake_odds(gm, projs, rng) -> GameOdds:
    go = GameOdds(books=["bet365", "winamax_fr"], notes=["DEMO: cuotas sinteticas"])
    mu = gm.mu_margin + rng.normal(0, 1.5)
    tot = gm.mu_total + rng.normal(0, 3)
    marg = 1.07
    for book in ("bet365", "winamax_fr"):
        sp = round_half(-mu)
        ph = gm.p_win(True)
        go.offers += [Offer("h2h", gm.home_name, None, round(max(1.02, 1 / (ph * marg)), 2), book),
                      Offer("h2h", gm.away_name, None, round(max(1.02, 1 / ((1 - ph) * marg)), 2), book)]
        for d in range(0, 8):
            ln = sp + d * 2.0
            for home_line, alt in ((ln, d > 0), ):
                p_cov_home = gm.p_cover(True, home_line)
                go.offers.append(Offer("spread", gm.home_name, home_line, round(max(1.01, 1 / (p_cov_home * marg)), 2), book, alt=alt))
            aw = -(sp - d * 2.0)
            go.offers.append(Offer("spread", gm.away_name, aw, round(max(1.01, 1 / (gm.p_cover(False, aw) * marg)), 2), book, alt=d > 0))
        mt = round_half(tot)
        for d in range(-5, 6):
            ln = mt + d * 4.0
            po = gm.p_over(ln)
            go.offers.append(Offer("total", "Over", ln, round(max(1.01, 1 / (po * marg)), 2), book, alt=d != 0))
            go.offers.append(Offer("total", "Under", ln, round(max(1.01, 1 / ((1 - po) * marg)), 2), book, alt=d != 0))
        break
    for pp in projs:
        if pp.minutes < 16:
            continue
        for s in STATS:
            mean = pp.mean[s] * (1 + rng.normal(0, 0.06))
            main = max(0.5, float(int(mean) + 0.5))
            for step in range(-3, 5):
                ln = main + step * (3 if s == "points" else 1)
                if ln < 0.5:
                    continue
                po, pu = dist_probs(s, pp.mean[s], pp.var[s], ln)
                alt = step != 0
                go.offers.append(Offer("prop", "Over", ln, round(max(1.02, 1 / (po * 1.07)), 2), "bet365", pp.name, s, alt))
                if not alt:
                    go.offers.append(Offer("prop", "Under", ln, round(max(1.02, 1 / (pu * 1.07)), 2), "bet365", pp.name, s, alt))
    return go


def run_demo() -> dict:
    by_id, by_abbr, _ = team_tables()
    start, end, jd = jornada_window(None)
    pairs = [("BOS", "MIA"), ("LAL", "DEN"), ("NYK", "PHI"), ("GSW", "DAL")]
    games = []
    for i, (h, a) in enumerate(pairs):
        t = (start + timedelta(hours=7 + 2 * i, minutes=30 if i % 2 else 0)).astimezone(timezone.utc)
        H, A = by_abbr[h], by_abbr[a]
        games.append(Game(f"DEMO{i}", t, H["id"], A["id"], H["full_name"], A["full_name"], h, a, "demo"))
    data = DemoData([g.home_id for g in games] + [g.away_id for g in games])
    inj = build_injuries([
        {"player": "Aaron Bosson", "team": "Boston Celtics", "status": "questionable", "detail": "left foot sprain", "source": "ESPN"},
        {"player": "Brian Denson", "team": "Denver Nuggets", "status": "questionable", "detail": "illness (stomach)", "source": "ESPN"},
        {"player": "Caleb Lalson", "team": "Los Angeles Lakers", "status": "out", "detail": "hamstring strain", "source": "ESPN"},
        {"player": "Aaron Phison", "team": "Philadelphia 76ers", "status": "doubtful", "detail": "right knee soreness", "source": "RotoWire"},
    ])
    rng = np.random.default_rng(5)
    reports = pipeline.analyze(games, data, inj, {}, demo_odds=lambda gm, projs: _fake_odds(gm, projs, rng))
    meta = {"jornada": jd.isoformat(), "window_start": start.strftime("%d/%m/%Y %H:%M"), "window_end": end.strftime("%d/%m/%Y %H:%M"),
            "demo": True, "n_games": len(games), "credits_remaining": None}
    return {"meta": meta, "games": reports, "best": pipeline.best_picks(reports)}
