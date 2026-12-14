"""Fases 2 y 3 del Bloque A: valor contra lineas principales y seleccion 'muy segura' con lineas alternativas."""
from __future__ import annotations

import math
from statistics import NormalDist
from typing import List, Optional

import config
from odds import GameOdds, Offer
from team_model import GameModel
from utils import round_half

Z80 = NormalDist().inv_cdf(0.80)


def model_prob(gm: GameModel, o: Offer, mult: float = 1.0) -> Optional[float]:
    if o.market == "h2h":
        return gm.p_win(o.selection == gm.home_name, mult)
    if o.market == "spread":
        return gm.p_cover(o.selection == gm.home_name, o.line, mult)
    if o.market == "total":
        p = gm.p_over(o.line, mult)
        return p if o.selection == "Over" else 1 - p
    return None


def label(gm: GameModel, o: Offer) -> str:
    if o.market == "h2h":
        return f"{o.selection} (ML)"
    if o.market == "spread":
        return f"{o.selection} {o.line:+.1f}"
    return f"{o.selection} {o.line:.1f}"


def cushion(gm: GameModel, o: Offer) -> float:
    """Margen de seguridad en puntos entre la proyeccion y la linea (positivo = a favor)."""
    if o.market == "spread":
        return gm.team_margin(o.selection == gm.home_name) + o.line
    if o.market == "total":
        return gm.mu_total - o.line if o.selection == "Over" else o.line - gm.mu_total
    if o.market == "h2h":
        return gm.team_margin(o.selection == gm.home_name)
    return 0.0


def _pick(gm: GameModel, o: Offer, p: float, extra: str = "") -> dict:
    c = cushion(gm, o)
    return {
        "label": label(gm, o), "odds": round(o.odds, 2), "book": o.book + (" *" if o.non_preferred else ""),
        "p_model": p, "implied": o.implied, "ev": p * o.odds - 1.0, "cushion": c,
        "market": o.market, "line": o.line, "selection": o.selection, "note": extra,
    }


def _none(msg: str) -> dict:
    return {"label": "—", "odds": None, "book": "", "p_model": None, "implied": None, "ev": None, "cushion": None,
            "market": "", "line": None, "selection": "", "note": msg}


# ------------------------------------------------------------------ FASE 2
def _reason2(gm: GameModel, o: Offer, p: float) -> str:
    ev = p * o.odds - 1
    verdict = "valor claro" if ev >= 0.05 else ("valor marginal" if ev >= 0.0 else "sin valor claro (mejor opcion disponible)")
    c = cushion(gm, o)
    if o.market == "h2h":
        base = f"Modelo {p:.0%} vs {o.implied:.0%} implicita"
    elif o.market == "spread":
        base = f"Proyeccion {gm.team_margin(o.selection == gm.home_name):+.1f} vs linea {o.line:+.1f} ({c:+.1f} pts de colchon); P(cubrir) {p:.0%} vs {o.implied:.0%}"
    else:
        base = f"Total proyectado {gm.mu_total:.1f} vs linea {o.line:.1f} ({c:+.1f} pts a favor del {o.selection}); P {p:.0%} vs {o.implied:.0%}"
    return f"{base}. EV {ev:+.1%}: {verdict}."


def phase2(gm: GameModel, go: Optional[GameOdds]) -> dict:
    res = {"winner": None, "spread": None, "total": None, "has_odds": bool(go and go.has_main), "books": go.books if go else []}
    for key, market in (("winner", "h2h"), ("spread", "spread"), ("total", "total")):
        cands = [o for o in (go.offers if go else []) if o.market == market and not o.alt]
        scored = [(o, model_prob(gm, o)) for o in cands]
        if not scored:
            res[key] = _none("Sin cuota principal (usa data/manual_odds.json)")
            continue
        o, p = max(scored, key=lambda t: t[1] * t[0].odds)
        res[key] = _pick(gm, o, p, _reason2(gm, o, p))
    return res


# ------------------------------------------------------------------ FASE 3
def _theoretical(gm: GameModel, key: str) -> Optional[dict]:
    m = config.SAFETY_SIGMA_MULT
    if key == "spread":
        fav_home = gm.mu_margin >= 0
        dog_home = not fav_home
        line = math.ceil((-gm.team_margin(dog_home) + Z80 * gm.sigma_m * m) * 2) / 2
        team = gm.home_name if dog_home else gm.away_name
        return {"label": f"{team} {line:+.1f}", "note": "Linea teorica (P~80%) - sin cuota disponible en alternativas"}
    if key == "total":
        over = gm.mu_total >= gm.ref_total
        if over:
            line = math.floor((gm.mu_total - Z80 * gm.sigma_t * m) * 2) / 2
        else:
            line = math.ceil((gm.mu_total + Z80 * gm.sigma_t * m) * 2) / 2
        return {"label": f"{'Over' if over else 'Under'} {line:.1f}", "note": "Linea teorica (P~80%) - sin cuota disponible en alternativas"}
    return None


def phase3(gm: GameModel, go: Optional[GameOdds]) -> dict:
    m = config.SAFETY_SIGMA_MULT
    res = {"winner": None, "spread": None, "total": None}
    for key, market, thr_key in (("winner", "h2h", "winner"), ("spread", "spread", "spread"), ("total", "total", "total")):
        cands = []
        for o in (go.offers if go else []):
            if o.market != market or o.odds < config.MIN_SAFE_ODDS:
                continue
            p = model_prob(gm, o, m)
            if p is not None:
                cands.append((o, p))
        if not cands:
            th = _theoretical(gm, key)
            msg = f"Sin cuotas >= {config.MIN_SAFE_ODDS:.2f} disponibles."
            res[key] = {**_none(msg + (" " + th["note"] if th else "")), **({"label": th["label"] + " (teorica)"} if th else {})}
            continue
        top = max(p for _, p in cands)
        near = [(o, p) for o, p in cands if p >= top - 0.02]
        o, p = max(near, key=lambda t: t[0].odds)
        thr = config.SAFE_MIN_PROB[thr_key]
        ok = p >= thr
        note = (f"P conservadora {p:.0%} (incertidumbre x{m}); colchon {cushion(gm, o):+.1f} pts. " +
                ("Muy segura." if ok else f"No alcanza el umbral de seguridad ({thr:.0%}): usar con cautela."))
        d = _pick(gm, o, p, note)
        d["safe_ok"] = ok
        res[key] = d
    return res
