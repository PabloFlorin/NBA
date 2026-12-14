"""Modelo de partido (Bloque A, Fase 1 - A CIEGAS de cuotas): ratings, ritmo, descanso, bajas y distribucion del margen/total."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

import config
from injuries import Injury
from schedule import Game
from utils import clamp, fmt_line, phi, round_half

LABEL_ES = {"out": "baja confirmada", "doubtful": "duda", "questionable": "duda", "probable": "probable"}


@dataclass
class GameModel:
    game: Game
    home: dict
    away: dict
    pace: float
    pts_home: float
    pts_away: float
    ref_total: float
    inj_home: List[dict] = field(default_factory=list)
    inj_away: List[dict] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    sigma_m: float = config.SIGMA_MARGIN
    sigma_t: float = config.SIGMA_TOTAL

    @property
    def mu_margin(self) -> float:          # local - visitante
        return self.pts_home - self.pts_away

    @property
    def mu_total(self) -> float:
        return self.pts_home + self.pts_away

    @property
    def home_name(self) -> str:
        return self.game.home_name

    @property
    def away_name(self) -> str:
        return self.game.away_name

    def p_win(self, is_home: bool, mult: float = 1.0) -> float:
        z = self.mu_margin / (self.sigma_m * mult)
        return phi(z) if is_home else 1 - phi(z)

    def team_margin(self, is_home: bool) -> float:
        return self.mu_margin if is_home else -self.mu_margin

    def p_cover(self, is_home: bool, line: float, mult: float = 1.0) -> float:
        """P(margen del equipo + linea > 0)."""
        m = self.team_margin(is_home)
        return 1 - phi((-line - m) / (self.sigma_m * mult))

    def p_over(self, line: float, mult: float = 1.0) -> float:
        return 1 - phi((line - self.mu_total) / (self.sigma_t * mult))


def rest_delta(rest: dict, is_home: bool) -> tuple[float, List[str]]:
    d, notes = 0.0, []
    if rest.get("b2b"):
        d -= 1.8 + (0.4 if not is_home else 0.0)
        notes.append("segunda noche de back-to-back")
    elif rest.get("rest_days", 1) >= 3:
        d += 0.5
        notes.append(f"{rest['rest_days']} dias de descanso")
    if rest.get("games_last4", 0) >= 3 and not rest.get("b2b"):
        d -= 0.8
        notes.append("3 partidos en 4 noches")
    if rest.get("road_trip", 0) >= 4:
        d -= min(1.2, 0.4 * (rest["road_trip"] - 3))
        notes.append(f"gira de {rest['road_trip']} partidos fuera")
    return d, notes


def injury_impacts(roster: List[dict], injuries: Dict[str, Injury]) -> List[dict]:
    """Impacto esperado (puntos de margen) de cada baja/duda, ponderado por P(no juega)."""
    out = []
    for p in roster:
        inj = injuries.get(p["norm"])
        stale = p.get("days_since", 0) > 25
        if inj is None and not stale:
            continue
        p_out = inj.p_out if inj else 1.0
        if p_out < 0.05:
            continue
        mpg = p["mpg"]["season"]
        raw = clamp((p["pie"] - 0.085) * (mpg / 36.0) * 55.0, 0.0, 9.0)
        missed = 1.0 - p.get("played_last10", 10) / max(p.get("team_games_last10", 10), 1)
        baked = 0.5 * clamp(missed, 0, 1)                   # parte de la ausencia ya reflejada en L5/L10
        impact = 0.0 if (inj is None) else raw * (1 - baked) * p_out
        out.append({
            "player": p["name"], "norm": p["norm"], "status": inj.status if inj else "out",
            "detail_es": inj.detail_es if inj else f"sin jugar desde hace {p.get('days_since', 0)} dias",
            "p_out": p_out, "label": inj.label if inj else "Ausente prolongado",
            "impact": round(impact, 2), "mpg": round(mpg, 1), "pie": round(p["pie"], 3),
            "sources": inj.sources if inj else [], "llm": inj.llm_reason if inj else "",
        })
    out.sort(key=lambda x: -x["impact"])
    return out


def project_game(game: Game, home: dict, away: dict, lg: dict, roster_h: List[dict], roster_a: List[dict],
                 injuries: Dict[str, Injury]) -> GameModel:
    pace = (home["pace"] + away["pace"]) / 2.0
    pts_h = (home["ortg"] + away["drtg"] - lg["ortg"]) * pace / 100.0
    pts_a = (away["ortg"] + home["drtg"] - lg["ortg"]) * pace / 100.0
    pts_h += config.HOME_ADV / 2.0
    pts_a -= config.HOME_ADV / 2.0
    notes: List[str] = []

    def apply(is_home_team: bool, d: float, off_share: float):
        nonlocal pts_h, pts_a
        if is_home_team:
            pts_h += d * off_share
            pts_a -= d * (1 - off_share)
        else:
            pts_a += d * off_share
            pts_h -= d * (1 - off_share)

    for prof, is_home in ((home, True), (away, False)):
        d, n = rest_delta(prof["rest"], is_home)
        apply(is_home, d, 0.5)
        notes += [f"{prof['abbr']}: {x}" for x in n]
        split = clamp(0.15 * (prof["net_loc"] - prof["net_season"]), -2.0, 2.0) if prof["loc_gp"] >= 8 else 0.0
        apply(is_home, split, 0.5)

    inj_h, inj_a = injury_impacts(roster_h, injuries), injury_impacts(roster_a, injuries)
    for items, is_home in ((inj_h, True), (inj_a, False)):
        tot = min(sum(i["impact"] for i in items), 14.0)
        apply(is_home, -tot, 0.6)          # 60% del impacto es ofensivo, 40% defensivo

    ref_total = sum(0.6 * t["avg_total_l10"] + 0.4 * t["avg_total_season"] for t in (home, away)) / 2.0
    return GameModel(game, home, away, pace, pts_h, pts_a, ref_total, inj_h, inj_a, notes)


# ------------------------------------------------------------------ Fase 1: entregable
def _inj_phrase(i: dict) -> str:
    det = i["detail_es"]
    if i["p_out"] >= 0.97:
        return f"es baja confirmada ({det})"
    if i["p_out"] >= 0.65:
        return f"es duda por lesion ({det}) y lo mas probable es que no juegue"
    if i["p_out"] >= 0.35:
        return f"es duda real ({det})"
    return f"arrastra molestias ({det}) pero probablemente jugara"


def phase1(gm: GameModel) -> dict:
    home_wins = gm.mu_margin >= 0
    w_name, l_name = (gm.home_name, gm.away_name) if home_wins else (gm.away_name, gm.home_name)
    fav_margin = abs(gm.mu_margin)
    fair = round_half(fav_margin)
    if fair == 0:
        fair = 0.5
    p_w = gm.p_win(home_wins)
    ou_side = "Over" if gm.mu_total >= gm.ref_total else "Under"
    key_inj = [(i, gm.home_name) for i in gm.inj_home if i["impact"] >= 1.0] + \
              [(i, gm.away_name) for i in gm.inj_away if i["impact"] >= 1.0]
    key_inj.sort(key=lambda x: -x[0]["impact"])
    if key_inj:
        i, team = key_inj[0]
        if team == l_name:
            sent = f"Gana {w_name} porque la referencia de {team}, {i['player']}, {_inj_phrase(i)}."
        else:
            sent = f"Gana {w_name} pese a que {i['player']} {_inj_phrase(i)}."
        if len(key_inj) > 1:
            j, tj = key_inj[1]
            sent += f" Tambien pesa {j['player']} ({tj.split()[-1]}): {_inj_phrase(j)}."
    else:
        sent = (f"Gana {w_name} por mejor nivel reciente (net rating ultimos 10: "
                f"{gm.home['abbr']} {gm.home['net_l10']:+.1f} vs {gm.away['abbr']} {gm.away['net_l10']:+.1f}); "
                f"sin bajas relevantes en la jornada.")
    form = (f"Forma L10: {gm.home['abbr']} {gm.home['rec_l10']} (net {gm.home['net_l10']:+.1f}) / "
            f"{gm.away['abbr']} {gm.away['rec_l10']} (net {gm.away['net_l10']:+.1f}). "
            f"Ritmo proyectado {gm.pace:.1f} posesiones." + (" Contexto: " + "; ".join(gm.notes) + "." if gm.notes else ""))
    return {
        "winner": w_name, "win_prob": p_w,
        "fair_spread_team": w_name, "fair_spread_value": -fair,
        "fair_spread_text": f"{w_name} {-fair:+.1f}",
        "proj_home": gm.pts_home, "proj_away": gm.pts_away, "proj_margin": gm.mu_margin,
        "proj_total": gm.mu_total, "fair_total_line": round_half(gm.mu_total),
        "ou_ref": gm.ref_total, "ou_pick": ou_side,
        "ou_text": f"{ou_side} (total proyectado {gm.mu_total:.1f} vs referencia estadistica {gm.ref_total:.1f})",
        "explanation": sent, "form": form,
    }
