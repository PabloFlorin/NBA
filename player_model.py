"""Bloque B: proyeccion de jugadores (minutos x ritmo por minuto x uso x DvP), 3 niveles de apuesta por mercado y lideres."""
from __future__ import annotations

import math
import zlib
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np
from scipy.stats import nbinom, poisson

import config
from injuries import Injury
from odds import GameOdds, Offer
from team_model import GameModel
from utils import clamp, norm_name, phi

STATS = config.PROP_STATS
USAGE_K = {"points": 0.35, "assists": 0.35, "rebounds": 0.20, "threes": 0.30}


@dataclass
class PlayerProj:
    prof: dict
    team_name: str
    team_abbr: str
    minutes: float
    p_out: float
    mean: Dict[str, float] = field(default_factory=dict)
    var: Dict[str, float] = field(default_factory=dict)
    reasons: Dict[str, Dict[str, List[str]]] = field(default_factory=dict)
    absent_names: List[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.prof["name"]


# ------------------------------------------------------------------ distribuciones
def _nb_params(mean: float, var: float):
    mean = max(mean, 0.05)
    if var <= mean * 1.02:
        return None
    r = mean * mean / (var - mean)
    return r, r / (r + mean)


def dist_probs(stat: str, mean: float, var: float, line: float) -> tuple[float, float]:
    """(P(over), P(under)) condicionadas a que no haya push."""
    is_half = abs(line - round(line)) > 1e-9
    if stat == "points":
        sd = max(math.sqrt(var), 1.0)
        if is_half:
            po = 1 - phi((line - mean) / sd)
            return po, 1 - po
        over, under = 1 - phi((line + 0.5 - mean) / sd), phi((line - 0.5 - mean) / sd)
    else:
        par = _nb_params(mean, var)
        dist = poisson(max(mean, 0.05)) if par is None else nbinom(*par)
        if is_half:
            po = float(dist.sf(math.floor(line)))
            return po, 1 - po
        over, under = float(dist.sf(line)), float(dist.cdf(line - 1))
    tot = max(over + under, 1e-9)
    return over / tot, under / tot


def sample_stat(rng: np.random.Generator, stat: str, mean: float, var: float, n: int) -> np.ndarray:
    if stat == "points":
        sd = max(math.sqrt(var), 1.0)
        return np.maximum(np.rint(rng.normal(mean, sd, n)), 0)
    par = _nb_params(mean, var)
    if par is None:
        return rng.poisson(max(mean, 0.05), n).astype(float)
    r, p = par
    return rng.negative_binomial(r, p, n).astype(float)


# ------------------------------------------------------------------ proyeccion por equipo
def project_team(gm: GameModel, is_home: bool, roster: List[dict], injuries: Dict[str, Injury],
                 data, lg: dict) -> List[PlayerProj]:
    team = gm.home if is_home else gm.away
    opp = gm.away if is_home else gm.home
    pts_team = gm.pts_home if is_home else gm.pts_away
    margin = gm.team_margin(is_home)
    env_f = clamp(pts_team / max(team["ppg"], 90.0), 0.85, 1.15)
    pace_f = clamp(gm.pace / max(team["pace_season"], 90.0), 0.9, 1.1)
    pace_vs_lg = gm.pace / lg["pace"]

    # disponibilidad
    avail = {}
    for p in roster:
        inj = injuries.get(p["norm"])
        stale = p.get("days_since", 0) > 25 and inj is None
        avail[p["id"]] = 1.0 if stale else (inj.p_out if inj else 0.0)
    absent = [(p, avail[p["id"]]) for p in roster if injuries.get(p["norm"]) is not None and avail[p["id"]] >= 0.05]
    absent_names = [p["name"] for p, po in absent if po >= 0.5]
    active = [p for p in roster if avail[p["id"]] < 0.6]

    def baked(p):  # parte de la ausencia ya reflejada en los logs recientes
        miss = 1 - p.get("played_last10", 10) / max(p.get("team_games_last10", 10), 1)
        return 1 - 0.7 * clamp(miss, 0, 1)

    absent_min = sum(po * p["mpg"]["season"] * baked(p) for p, po in absent)
    w_min = {p["id"]: (p["mpg"]["l10"] or p["mpg"]["season"]) * (1 - avail[p["id"]]) for p in active}
    sum_wm = sum(w_min.values()) or 1.0
    u_w = {p["id"]: p["usg"] * p["mpg"]["season"] * (1 - avail[p["id"]]) for p in active}
    sum_u = sum(u_w.values()) or 1.0

    out: List[PlayerProj] = []
    for p in active:
        mw = p["mpg"]
        base_min = 0.30 * mw["l5"] + 0.35 * mw["l10"] + 0.20 * mw["l20"] + 0.15 * mw["season"]
        minutes = base_min + min(7.0, 0.7 * absent_min * w_min[p["id"]] / sum_wm)
        if base_min >= 25 and team["rest"].get("b2b"):
            minutes -= 0.8
        if base_min >= 26 and abs(margin) > 9:
            minutes *= 1 - min(0.07, 0.009 * (abs(margin) - 9)) * (1.0 if margin > 0 else 0.5)
        minutes = clamp(minutes, 0.0, 42.0)
        pp = PlayerProj(p, team["name"], team["abbr"], minutes, avail[p["id"]], absent_names=absent_names)
        dvp = data.dvp(opp["id"], p["group"])
        vo = data.player_vs_opp(p["id"], opp["abbr"])
        for stat in STATS:
            rts = p["rates"][stat]
            num = sum(config.PLAYER_W[k] * rts[k] for k in config.PLAYER_W if rts.get(k) is not None)
            den = sum(config.PLAYER_W[k] for k in config.PLAYER_W if rts.get(k) is not None)
            rate = num / den if den else 0.0
            abs_stat = sum(po * pl["avg"][stat] * baked(pl) for pl, po in absent)
            boost = USAGE_K[stat] * abs_stat * u_w[p["id"]] / sum_u
            envf = {"points": env_f ** 0.8, "threes": env_f ** 0.6, "assists": env_f ** 0.5, "rebounds": pace_f ** 0.6}[stat]
            dv = dvp.get(stat, 1.0)
            mean = (rate * minutes + boost) * envf * dv
            if vo.get("n", 0) >= 1 and vo.get("min", 0) > 0:
                w = 0.15 * min(vo["n"], 3) / 3.0
                mean = mean * (1 - w) + (vo[stat] * minutes / vo["min"]) * w
            mean = max(mean, 0.0)
            v20, m20 = p["var"][stat], p["mean20"][stat]
            if v20 is not None and m20 > 0:
                r = clamp(mean / m20, 0.6, 1.6)
                var = v20 * (r ** 1.5 if stat == "points" else r)
            else:
                var = 0.0
            floor = (0.27 * mean) ** 2 if stat == "points" else mean * 1.0
            pp.var[stat] = max(var, floor) * 1.08 + 1e-6
            pp.mean[stat] = mean
            trend = rts["l5"] / rts["season"] if rts.get("season") else 1.0
            over, under = [], []
            if pace_vs_lg >= 1.015:
                over.append(f"ritmo alto del partido (+{(pace_vs_lg - 1):.1%})")
            if pace_vs_lg <= 0.985:
                under.append(f"ritmo bajo del partido ({(pace_vs_lg - 1):.1%})")
            if dv >= 1.03:
                over.append(f"{opp['abbr']} permite mas de lo normal a {p['group']} (+{dv - 1:.0%})")
            if dv <= 0.97:
                under.append(f"{opp['abbr']} defiende bien a {p['group']} ({dv - 1:.0%})")
            if boost >= 0.4 * (1.0 if stat != "threes" else 0.5) and absent_names:
                over.append("mas volumen por baja de " + ", ".join(absent_names[:2]))
            if trend >= 1.06:
                over.append("tendencia al alza (ultimos 5)")
            if trend <= 0.94:
                under.append("tendencia a la baja (ultimos 5)")
            pp.reasons[stat] = {"over": over, "under": under}
        out.append(pp)
    return out


# ------------------------------------------------------------------ tiers de apuesta
def _pick(pp: PlayerProj, stat: str, o: Offer, p_o: float, p_u: float) -> dict:
    p = p_o if o.selection == "Over" else p_u
    proj = pp.mean[stat]
    diff = proj - o.line if o.selection == "Over" else o.line - proj
    return {"label": f"{o.selection} {o.line:g}", "side": o.selection, "line": o.line, "odds": round(o.odds, 2),
            "book": o.book + (" *" if o.non_preferred else ""), "p_model": p, "implied": o.implied,
            "ev": p * o.odds - 1.0, "diff": diff, "alt": o.alt, "proj": proj}


def tiers(pp: PlayerProj, stat: str, offers: List[Offer]) -> dict:
    scored = []
    for o in offers:
        if o.selection not in ("Over", "Under"):
            continue
        p_o, p_u = dist_probs(stat, pp.mean[stat], pp.var[stat], o.line)
        scored.append((o, _pick(pp, stat, o, p_o, p_u)))
    res = {"value": None, "risky": None, "safe": None}
    ok = [(o, d) for o, d in scored if o.odds >= config.MIN_SAFE_ODDS]
    if ok:                                                    # 1) maximo valor
        o, d = max(ok, key=lambda t: t[1]["ev"])
        d["note"] = ("Valor positivo" if d["ev"] > 0 else "Sin valor positivo: mejor EV disponible") + \
                    f" (proy. {d['proj']:.1f} vs linea {d['line']:g}, dif. {d['diff']:+.1f})"
        res["value"] = d
        top = max(t[1]["p_model"] for t in ok)                # 3) segura
        near = [t for t in ok if t[1]["p_model"] >= top - 0.02]
        o, d = max(near, key=lambda t: t[0].odds)
        d["note"] = f"P {d['p_model']:.0%}" + ("" if d["p_model"] >= config.SAFE_MIN_PROB["prop"] else " (por debajo del umbral de seguridad)")
        res["safe"] = d
    risk = [(o, d) for o, d in scored if o.odds >= config.RISKY_MIN_ODDS]
    if risk:                                                  # 2) elevada
        o, d = max(risk, key=lambda t: (t[1]["ev"] if t[1]["p_model"] >= 0.30 else -9 + t[1]["p_model"]))
        why = pp.reasons[stat]["over" if d["side"] == "Over" else "under"]
        strong = d["ev"] >= 0.05 and bool(why)
        d["note"] = ("Respaldo solido: " if strong else "Respaldo debil: ") + ("; ".join(why) if why else "sin factor contextual claro") + \
                    f". P {d['p_model']:.0%} vs {d['implied']:.0%} implicita"
        res["risky"] = d
    return res


def build_rows(projs: List[PlayerProj], go: Optional[GameOdds]) -> List[dict]:
    props = go.sel("prop") if go else []
    by_key: Dict[tuple, List[Offer]] = {}
    for o in props:
        by_key.setdefault((norm_name(o.player or ""), o.stat), []).append(o)
    rows = []
    for pp in sorted(projs, key=lambda x: -x.minutes):
        has_offers = any((pp.prof["norm"], s) in by_key for s in STATS)
        if pp.minutes < 14 and not has_offers:
            continue
        flag = ""
        if 0.25 <= pp.p_out < 0.6:
            flag = f"Riesgo de no jugar ({pp.p_out:.0%}). Si no juega la apuesta suele anularse: confirma en tu casa."
        mk = {}
        for s in STATS:
            offs = by_key.get((pp.prof["norm"], s), [])
            t = tiers(pp, s, offs) if offs else {"value": None, "risky": None, "safe": None}
            mk[s] = {"proj": pp.mean[s], **t, "n_lines": len(offs)}
        rows.append({"player": pp.name, "team": pp.team_name, "team_abbr": pp.team_abbr, "pos": pp.prof["group"],
                     "minutes": pp.minutes, "usg": pp.prof["usg"], "p_out": pp.p_out, "flag": flag, "markets": mk})
    return rows


# ------------------------------------------------------------------ lideres (Monte Carlo)
def leaders(projs: List[PlayerProj], game_id: str) -> Dict[str, List[dict]]:
    pool = [p for p in projs if p.minutes >= 12]
    if len(pool) < 2:
        return {s: [] for s in ("points", "assists", "rebounds")}
    rng = np.random.default_rng(config.SEED + zlib.crc32(str(game_id).encode()) % 10000)
    n = config.N_SIMS
    plays = np.stack([rng.random(n) >= p.p_out for p in pool])
    out = {}
    for stat in ("points", "assists", "rebounds"):
        sims = np.stack([sample_stat(rng, stat, p.mean[stat], p.var[stat], n) for p in pool])
        sims = np.where(plays, sims + rng.random(sims.shape) * 0.5, -1.0)   # desempate aleatorio
        win = np.bincount(np.argmax(sims, axis=0), minlength=len(pool)) / n
        order = np.argsort(-win)[:3]
        out[stat] = [{"player": pool[i].name, "team": pool[i].team_abbr, "prob": float(win[i]),
                      "fair_odds": float(1 / win[i]) if win[i] > 0 else None, "proj": pool[i].mean[stat]} for i in order]
    return out


# ------------------------------------------------------------------ Fase 1 de jugadores (A CIEGAS de cuotas)
def highlights(projs: List[PlayerProj], top: int = 3) -> Dict[str, List[dict]]:
    """Jugador mas destacado por mercado = mayor 'techo' (percentil 90 de la distribucion proyectada). No usa cuotas."""
    out: Dict[str, List[dict]] = {}
    pool = [p for p in projs if p.minutes >= 12]
    for stat in STATS:
        rows = []
        for p in pool:
            m = p.mean[stat]
            sd = math.sqrt(p.var[stat])
            p90 = m + 1.2816 * sd
            avg = p.prof["avg"][stat]
            delta = (m / avg - 1) if avg > 0 else 0.0
            why = [f"{p.minutes:.0f} min proyectados, USG {p.prof['usg']:.0%}", f"media de temporada {avg:.1f} ({delta:+.0%})"]
            why += p.reasons[stat]["over"][:2]
            rows.append({"player": p.name, "team": p.team_abbr, "proj": m, "p90": p90, "season_avg": avg,
                         "minutes": p.minutes, "why": "; ".join(why)})
        rows.sort(key=lambda r: -r["p90"])
        out[stat] = rows[:top]
    return out
