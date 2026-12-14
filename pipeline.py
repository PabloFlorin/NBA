"""Orquestador: calendario -> datos -> lesiones -> Fase 1 (a ciegas) -> cuotas -> Fases 2/3 -> props y lideres."""
from __future__ import annotations

from datetime import date
from typing import Dict, List, Optional

from rich.progress import BarColumn, Progress, TextColumn, TimeElapsedColumn

import config
import markets
import odds as odds_mod
import player_model as pm
import team_model as tm
from injuries import Injury, build_injuries, collect_injuries
from schedule import Game, games_in_window, jornada_window
from utils import log, norm_team


def _extra_injuries(team_name: str, injuries: Dict[str, Injury], listed: set) -> List[dict]:
    out = []
    for k, i in injuries.items():
        if k in listed or norm_team(odds_mod.canon_team(i.team)) != norm_team(team_name):
            continue
        out.append({"player": i.player, "status": i.status, "detail_es": i.detail_es, "p_out": i.p_out, "label": i.label,
                    "impact": 0.0, "mpg": None, "pie": None, "sources": i.sources, "llm": i.llm_reason})
    return out


def team_ctx(t: dict) -> dict:
    r = t["rest"]
    return {"name": t["name"], "abbr": t["abbr"], "record": t["record"], "rec_l5": t["rec_l5"], "rec_l10": t["rec_l10"],
            "ortg": t["ortg"], "drtg": t["drtg"], "net_season": t["net_season"], "net_l5": t["net_l5"],
            "net_l10": t["net_l10"], "net_loc": t["net_loc"], "pace": t["pace"], "reb_pct": t["reb_pct"],
            "fg3m_for": t["fg3m_for"], "fg3m_against": t["fg3m_against"], "rest_days": r["rest_days"], "b2b": r["b2b"],
            "games_last4": r["games_last4"], "road_trip": r["road_trip"], "br_used": t.get("br_used", False)}


def analyze(games: List[Game], data, injuries: Dict[str, Injury], odds_by_game: Dict[str, odds_mod.GameOdds],
            demo_odds=None) -> List[dict]:
    lg = data.league_avgs()
    reports: List[dict] = []
    with Progress(TextColumn("[bold blue]{task.description}"), BarColumn(), TextColumn("{task.completed}/{task.total}"),
                  TimeElapsedColumn()) as prog:
        task = prog.add_task("Analizando partidos", total=len(games))
        for g in games:
            home, away = data.team_profile(g.home_id, g), data.team_profile(g.away_id, g)
            ros_h, ros_a = data.roster(g.home_id), data.roster(g.away_id)
            # ---------- FASE 1: no recibe cuotas en ningun momento
            gm = tm.project_game(g, home, away, lg, ros_h, ros_a, injuries)
            p1 = tm.phase1(gm)
            projs = pm.project_team(gm, True, ros_h, injuries, data, lg) + pm.project_team(gm, False, ros_a, injuries, data, lg)
            # ---------- a partir de aqui se desbloquean las cuotas
            p1_players = pm.highlights(projs)          # Fase 1 de jugadores: tambien a ciegas
            go = demo_odds(gm, projs) if demo_odds else odds_by_game.get(g.game_id)
            p2, p3 = markets.phase2(gm, go), markets.phase3(gm, go)
            rows = pm.build_rows(projs, go)
            lead = pm.leaders(projs, g.game_id)
            listed = {i["norm"] for i in gm.inj_home + gm.inj_away}
            reports.append({
                "game_id": g.game_id, "home": g.home_name, "away": g.away_name, "home_abbr": g.home_abbr,
                "away_abbr": g.away_abbr, "time_es": g.time_es, "start_iso": g.start_es.isoformat(),
                "books": go.books if go else [], "odds_notes": go.notes if go else [],
                "context": {"home": team_ctx(home), "away": team_ctx(away), "h2h": data.h2h(g.home_id, g.away_id)},
                "injuries": {"home": [{k: v for k, v in i.items() if k != "norm"} for i in gm.inj_home] + _extra_injuries(g.home_name, injuries, listed),
                             "away": [{k: v for k, v in i.items() if k != "norm"} for i in gm.inj_away] + _extra_injuries(g.away_name, injuries, listed)},
                "phase1": p1, "p1_players": p1_players, "phase2": p2, "phase3": p3, "props": rows, "leaders": lead,
            })
            prog.advance(task)
    return reports


def best_picks(reports: List[dict], limit: int = 30, min_ev: float = 0.03) -> List[dict]:
    """Mejores selecciones de valor de la jornada (partidos F2 + jugadores F2). Si no hay valor positivo, muestra las
    menos malas marcadas como tal."""
    rows = []
    for g in reports:
        gname = f"{g['time_es']} {g['away_abbr']} @ {g['home_abbr']}"
        for k, n in (("winner", "Ganador"), ("spread", "Handicap"), ("total", "Over/Under")):
            p = g["phase2"][k]
            if p.get("odds") and p.get("ev") is not None:
                rows.append({"kind": f"Partido · {n}", "game": gname, "selection": p["label"], "odds": p["odds"], "book": p["book"],
                             "p_model": p["p_model"], "implied": p["implied"], "ev": p["ev"], "note": p["note"]})
        for r in g["props"]:
            for s in config.PROP_STATS:
                v = r["markets"][s]["value"]
                if v:
                    rows.append({"kind": f"Jugador · {config.PROP_LABEL_ES[s]}", "game": gname, "selection": f"{r['player']} {v['label']}",
                                 "odds": v["odds"], "book": v["book"], "p_model": v["p_model"], "implied": v["implied"], "ev": v["ev"],
                                 "note": f"proy. {v['proj']:.1f}, dif. {v['diff']:+.1f}" + (f". {r['flag']}" if r["flag"] else "")})
    pos = sorted([x for x in rows if x["ev"] >= min_ev and (x["p_model"] or 0) >= 0.35], key=lambda x: -x["ev"])
    for x in pos:
        x["positive"] = True
    if len(pos) < 5:
        rest = sorted([x for x in rows if x not in pos], key=lambda x: -x["ev"])[: 5 - len(pos)]
        for x in rest:
            x["positive"] = False
        pos += rest
    return pos[:limit]


def run(ref_date: Optional[date] = None, include_props: bool = True) -> dict:
    from nba_data import NBAData
    games, start, end, jd = games_in_window(ref_date)
    meta = {"jornada": jd.isoformat(), "window_start": start.strftime("%d/%m/%Y %H:%M"),
            "window_end": end.strftime("%d/%m/%Y %H:%M"), "demo": False, "n_games": len(games)}
    if not games:
        return {"meta": meta, "games": []}
    data = NBAData(jd)
    data.load()
    injuries = collect_injuries()
    client = odds_mod.OddsClient()
    odds_by_game = client.fetch(games, include_props)
    odds_mod.merge_manual(games, odds_by_game)
    meta["credits_remaining"] = client.remaining
    reports = analyze(games, data, injuries, odds_by_game)
    return {"meta": meta, "games": reports, "best": best_picks(reports)}


def run_demo() -> dict:
    import demo
    return demo.run_demo()
