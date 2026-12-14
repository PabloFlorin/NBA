"""Parte de lesiones (ESPN + RotoWire) y clasificador de gravedad medica (reglas + LLM opcional)."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Dict, List

import config
from utils import cached_call, http_json, log, norm_name, norm_team, session

# ------------------------------------------------------------------ vocabulario
BODY_ES = {
    "ankle": "tobillo", "foot": "pie", "knee": "rodilla", "hamstring": "isquiotibiales", "back": "espalda",
    "groin": "ingle", "calf": "gemelo", "quad": "cuadriceps", "quadriceps": "cuadriceps", "hip": "cadera",
    "shoulder": "hombro", "achilles": "tendon de Aquiles", "wrist": "muneca", "hand": "mano", "finger": "dedo",
    "thumb": "pulgar", "toe": "dedo del pie", "thigh": "muslo", "neck": "cuello", "elbow": "codo", "shin": "espinilla",
    "heel": "talon", "rib": "costillas", "ribs": "costillas", "oblique": "oblicuo", "abdomen": "abdomen",
    "eye": "ojo", "nose": "nariz", "face": "cara", "head": "cabeza", "concussion": "conmocion", "ligament": "ligamento",
    "meniscus": "menisco", "acl": "ligamento cruzado", "mcl": "ligamento lateral interno", "patella": "rotula",
    "illness": "enfermedad", "flu": "proceso gripal", "stomach": "estomago", "gastrointestinal": "gastrointestinal",
    "personal": "motivos personales", "rest": "descanso", "management": "gestion de cargas", "load": "carga",
    "sprain": "esguince", "sprained": "esguince", "strain": "distension", "strained": "distension", "tear": "rotura",
    "torn": "rotura", "fracture": "fractura", "fractured": "fractura", "soreness": "molestias", "sore": "molestias",
    "tightness": "tension muscular", "contusion": "contusion", "bruise": "contusion", "surgery": "cirugia",
    "injury": "lesion", "recovery": "recuperacion", "back spasms": "espasmos de espalda", "spasms": "espasmos",
}
STRUCTURAL = {"sprain", "sprained", "strain", "strained", "tear", "torn", "fracture", "fractured", "surgery",
              "ligament", "tendon", "tendinitis", "tendinopathy", "stress", "rupture", "acl", "mcl", "meniscus",
              "achilles", "dislocated", "dislocation", "break", "broken", "fascia", "plantar"}
SERIOUS_PARTS = {"foot", "knee", "hamstring", "back", "ankle", "groin", "calf", "quad", "quadriceps", "hip",
                 "achilles", "shoulder", "thigh", "heel", "patella", "toe", "shin", "wrist", "rib", "ribs", "oblique"}
MILD_QUAL = {"soreness", "sore", "tightness", "contusion", "bruise", "bruised", "discomfort", "stiffness",
             "inflammation", "irritation", "spasms", "spasm"}
MILD_ILLNESS = {"illness", "flu", "stomach", "gastro", "gastrointestinal", "virus", "viral", "cold", "sinus",
                "food", "poisoning", "headache", "migraine", "dental", "tooth", "eye", "allergic", "allergy",
                "sick", "nausea", "personal", "birth", "bereavement", "rest", "load", "management", "maintenance",
                "coach", "suspension", "g league", "two-way"}

# P(no juega) segun estado oficial x gravedad (3 estructural, 2 zona seria/sin calificador, 1 leve, 0 desconocida)
P_OUT = {
    "questionable": {3: 0.85, 2: 0.70, 1: 0.12, 0: 0.40},
    "doubtful":     {3: 0.97, 2: 0.92, 1: 0.50, 0: 0.80},
    "probable":     {3: 0.35, 2: 0.20, 1: 0.05, 0: 0.10},
}


@dataclass
class Injury:
    player: str
    team: str
    status: str            # out | doubtful | questionable | probable
    detail: str
    detail_es: str
    severity: int
    p_out: float
    label: str
    sources: List[str] = field(default_factory=list)
    llm_reason: str = ""

    @property
    def key(self) -> str:
        return norm_name(self.player)


def _tokens(text: str) -> List[str]:
    return re.findall(r"[a-z0-9\-]+", text.lower())


def translate_detail(detail: str) -> str:
    toks = _tokens(detail)
    out = [BODY_ES.get(t, t) for t in toks if t not in ("left", "right", "l", "r")]
    side = " izq." if "left" in toks else (" der." if "right" in toks else "")
    txt = " ".join(out).strip()
    return (txt + side) if txt else "sin detalle"


def severity_of(detail: str) -> int:
    toks = set(_tokens(detail))
    if not toks:
        return 0
    if toks & MILD_ILLNESS and not (toks & SERIOUS_PARTS) and not (toks & STRUCTURAL):
        return 1
    if toks & STRUCTURAL:
        return 3
    if toks & SERIOUS_PARTS:
        return 2
    if toks & MILD_QUAL:
        return 1
    return 0


def rule_classify(status: str, detail: str) -> tuple[int, float, str]:
    status = status.lower()
    if status == "out":
        return 3, 1.0, "Baja confirmada (Out)"
    sev = severity_of(detail)
    toks = set(_tokens(detail))
    p = P_OUT.get(status, P_OUT["questionable"])[sev]
    if sev == 2 and toks & MILD_QUAL and toks & SERIOUS_PARTS and status == "questionable":
        p = 0.50   # "molestias de rodilla": duda real
    if p >= 0.65:
        label = "Muy probable baja (OUT)"
    elif p >= 0.35:
        label = "Duda real (50/50)"
    else:
        label = "Probable que juegue"
    return sev, p, label


# ------------------------------------------------------------------ LLM opcional
def llm_classify(player: str, status: str, detail: str) -> dict | None:
    if not (config.USE_LLM_INJURIES and config.ANTHROPIC_API_KEY):
        return None
    key = f"llm_inj::{player}::{status}::{detail}"

    def go():
        prompt = (
            "Eres un analista medico deportivo. Jugador NBA: %s. Estado oficial: %s. Dolencia: %s.\n"
            "Estima la probabilidad de que NO juegue hoy. Lesiones estructurales o articulares serias (pie, rodilla, "
            "isquiotibiales, espalda, esguinces) => muy probable baja; indisposiciones leves (estomago, gripe leve, "
            "molestias menores) => probable que juegue. Responde SOLO JSON: "
            '{"p_out": 0.0-1.0, "reason_es": "una frase corta en espanol"}' % (player, status, detail or "sin detalle"))
        r = session().post("https://api.anthropic.com/v1/messages", timeout=60,
                           headers={"x-api-key": config.ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01",
                                    "content-type": "application/json"},
                           json={"model": config.LLM_MODEL, "max_tokens": 200,
                                 "messages": [{"role": "user", "content": prompt}]})
        r.raise_for_status()
        txt = "".join(b.get("text", "") for b in r.json().get("content", []))
        m = re.search(r"\{.*\}", txt, re.S)
        return json.loads(m.group(0))
    try:
        d = cached_call(key, 6 * 3600, go)
        d["p_out"] = max(0.0, min(1.0, float(d["p_out"])))
        return d
    except Exception as exc:  # noqa: BLE001
        log.warning("LLM de lesiones fallo para %s: %s", player, str(exc)[:80])
        return None


# ------------------------------------------------------------------ fuentes
def _status_from_text(status: str, comment: str) -> str:
    s = status.lower().strip()
    if s in ("out", "out for season", "o"):
        return "out"
    if s in ("doubtful", "d"):
        return "doubtful"
    if s in ("probable", "p"):
        return "probable"
    if s in ("questionable", "gtd", "q"):
        return "questionable"
    c = comment.lower()
    for word in ("out", "doubtful", "questionable", "probable"):
        if re.search(rf"\b{word}\b", c):
            return word
    return "questionable"   # Day-To-Day y similares


def fetch_espn() -> List[dict]:
    js = http_json("https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries", ttl_sec=900)
    out = []
    for t in js.get("injuries", []):
        team = t.get("displayName", "")
        for i in t.get("injuries", []):
            ath = i.get("athlete", {})
            det = i.get("details", {}) or {}
            parts = [det.get("type", ""), det.get("detail", ""), det.get("location", ""), det.get("side", "")]
            detail = " ".join(p for p in parts if p).strip() or (i.get("shortComment") or "")[:80]
            comment = (i.get("shortComment") or "") + " " + (i.get("longComment") or "")
            out.append({"player": ath.get("displayName", ""), "team": team, "status": _status_from_text(i.get("status", ""), comment),
                        "detail": detail, "source": "ESPN"})
    return out


def fetch_rotowire() -> List[dict]:
    js = http_json("https://www.rotowire.com/basketball/tables/injury-report.php",
                   params={"team": "ALL", "pos": "ALL"}, ttl_sec=900,
                   headers={"Referer": "https://www.rotowire.com/basketball/injury-report.php"})
    out = []
    for r in js if isinstance(js, list) else []:
        name = r.get("player") or f"{r.get('firstname', '')} {r.get('lastname', '')}".strip()
        if not name:
            continue
        out.append({"player": name, "team": r.get("team", ""), "status": _status_from_text(str(r.get("status", "")), ""),
                    "detail": str(r.get("injury", "")), "source": "RotoWire"})
    return out


def collect_injuries() -> Dict[str, Injury]:
    """Fusiona fuentes. Si discrepan en el estado se toma el mas pesimista (conservador). Clave = nombre normalizado."""
    raw: List[dict] = []
    for name, fn in (("ESPN", fetch_espn), ("RotoWire", fetch_rotowire)):
        try:
            rows = fn()
            log.info("Lesiones %s: %d registros", name, len(rows))
            raw += rows
        except Exception as exc:  # noqa: BLE001
            log.warning("Lesiones %s no disponible: %s", name, str(exc)[:90])
    return build_injuries(raw)


_ORDER = {"out": 3, "doubtful": 2, "questionable": 1, "probable": 0}


def build_injuries(raw: List[dict]) -> Dict[str, Injury]:
    merged: Dict[str, dict] = {}
    for r in raw:
        k = norm_name(r["player"])
        if not k:
            continue
        cur = merged.get(k)
        if cur is None:
            merged[k] = {**r, "sources": [r["source"]]}
            continue
        cur["sources"].append(r["source"])
        if _ORDER[r["status"]] > _ORDER[cur["status"]]:
            cur["status"] = r["status"]
        if len(r["detail"]) > len(cur["detail"]):
            cur["detail"] = r["detail"]
    result: Dict[str, Injury] = {}
    for k, r in merged.items():
        sev, p, label = rule_classify(r["status"], r["detail"])
        reason = ""
        if r["status"] in ("questionable", "doubtful", "probable"):
            ll = llm_classify(r["player"], r["status"], r["detail"])
            if ll:
                p = 0.5 * p + 0.5 * ll["p_out"]      # se promedia con las reglas para evitar excesos
                reason = str(ll.get("reason_es", ""))
                label = "Muy probable baja (OUT)" if p >= 0.65 else ("Duda real (50/50)" if p >= 0.35 else "Probable que juegue")
        result[k] = Injury(r["player"], r["team"], r["status"], r["detail"], translate_detail(r["detail"]), sev, p,
                           label, sorted(set(r["sources"])), reason)
    return result
