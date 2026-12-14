"""Cuotas y lineas: The Odds API (Winamax FR/DE y las casas que devuelva tu plan) + archivo manual JSON (Bet365 u otras)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import requests

import config
from schedule import Game, team_tables
from utils import http_json, log, norm_name, norm_team

API = "https://api.the-odds-api.com/v4/sports/basketball_nba"
BASE_MARKETS = ["h2h", "spreads", "totals"]
ALT_MARKETS = ["alternate_spreads", "alternate_totals"]
PROP_MARKETS = {
    "player_points": ("points", False), "player_rebounds": ("rebounds", False),
    "player_assists": ("assists", False), "player_threes": ("threes", False),
    "player_points_alternate": ("points", True), "player_rebounds_alternate": ("rebounds", True),
    "player_assists_alternate": ("assists", True), "player_threes_alternate": ("threes", True),
}

_BY_NAME = None


def canon_team(name: str) -> str:
    global _BY_NAME
    if _BY_NAME is None:
        _BY_NAME = team_tables()[2]
    t = _BY_NAME.get(norm_team(name))
    return t["full_name"] if t else name


@dataclass
class Offer:
    market: str                  # h2h | spread | total | prop
    selection: str               # equipo, 'Over' o 'Under'
    line: Optional[float]
    odds: float
    book: str
    player: Optional[str] = None
    stat: Optional[str] = None
    alt: bool = False
    non_preferred: bool = False  # casa fuera de tu lista preferida (modo respaldo)

    @property
    def implied(self) -> float:
        return 1.0 / self.odds if self.odds > 1 else 1.0


@dataclass
class GameOdds:
    offers: List[Offer] = field(default_factory=list)
    books: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def sel(self, market: str, alt: Optional[bool] = None, stat: Optional[str] = None) -> List[Offer]:
        return [o for o in self.offers if o.market == market and (alt is None or o.alt == alt)
                and (stat is None or o.stat == stat)]

    @property
    def has_main(self) -> bool:
        return any(o.market in ("h2h", "spread", "total") and not o.alt for o in self.offers)


# ------------------------------------------------------------------ cliente
class OddsClient:
    def __init__(self):
        self.remaining: Optional[str] = None
        self.used: Optional[str] = None
        self.disabled = not config.ODDS_API_KEY

    def _get(self, path: str, params: dict, ttl_min: float):
        p = {"apiKey": config.ODDS_API_KEY, "dateFormat": "iso", **params}
        js, hdr = http_json(f"{API}{path}", params=p, ttl_sec=ttl_min * 60, return_headers=True)
        self.remaining = hdr.get("x-requests-remaining", self.remaining)
        self.used = hdr.get("x-requests-used", self.used)
        return js

    def events(self) -> List[dict]:
        return self._get("/events", {}, 10)

    def _event_odds(self, eid: str, markets: List[str], extra: dict) -> dict:
        try:
            return self._get(f"/events/{eid}/odds", {"markets": ",".join(markets), "oddsFormat": "decimal", **extra},
                             config.ODDS_CACHE_MIN)
        except requests.HTTPError as exc:
            code = exc.response.status_code if exc.response is not None else 0
            if code in (401, 403, 429):
                raise
            if len(markets) > 1:      # mercado no soportado por el plan/evento: se divide y se recupera lo posible
                mid = len(markets) // 2
                a = self._event_odds(eid, markets[:mid], extra)
                b = self._event_odds(eid, markets[mid:], extra)
                return merge_raw(a, b)
            log.info("Mercado %s no disponible (%s)", markets[0], code)
            return {"bookmakers": []}

    def fetch(self, games: List[Game], include_props: bool = True) -> Dict[str, GameOdds]:
        out: Dict[str, GameOdds] = {}
        if self.disabled:
            log.warning("Sin ODDS_API_KEY: solo se usara el archivo manual de cuotas (si existe).")
            return out
        try:
            events = self.events()
        except Exception as exc:  # noqa: BLE001
            log.warning("The Odds API no responde (%s).", str(exc)[:100])
            return out
        index = {(norm_team(e["home_team"]), norm_team(e["away_team"])): e for e in events}
        markets = BASE_MARKETS + ALT_MARKETS + (list(PROP_MARKETS) if include_props else [])
        for g in games:
            ev = index.get((norm_team(g.home_name), norm_team(g.away_name)))
            if not ev:
                log.warning("Sin evento de cuotas para %s - %s", g.away_name, g.home_name)
                continue
            try:
                raw = self._event_odds(ev["id"], markets, {"bookmakers": ",".join(config.BOOKMAKERS)})
                fallback = False
                if not raw.get("bookmakers") and config.ODDS_FALLBACK_REGIONS:
                    log.info("%s-%s: sin casas preferidas; reintento con regiones %s", g.away_abbr, g.home_abbr,
                             config.ODDS_FALLBACK_REGIONS)
                    raw = self._event_odds(ev["id"], markets, {"regions": config.ODDS_FALLBACK_REGIONS})
                    fallback = True
                out[g.game_id] = parse_event(raw, fallback)
            except Exception as exc:  # noqa: BLE001
                log.warning("Cuotas %s-%s fallaron: %s", g.away_abbr, g.home_abbr, str(exc)[:100])
        if self.remaining is not None:
            log.info("The Odds API: creditos restantes %s (usados %s)", self.remaining, self.used)
        return out


def merge_raw(a: dict, b: dict) -> dict:
    books: Dict[str, dict] = {}
    for src in (a, b):
        for bk in src.get("bookmakers", []):
            cur = books.setdefault(bk["key"], {**bk, "markets": []})
            if cur is not bk:
                cur["markets"] = cur["markets"] + [m for m in bk.get("markets", []) if m not in cur["markets"]]
    return {"bookmakers": list(books.values())}


def parse_event(raw: dict, fallback: bool = False) -> GameOdds:
    go = GameOdds()
    seen = set()
    for bk in raw.get("bookmakers", []):
        book = bk["key"]
        if book not in go.books:
            go.books.append(book)
        np_flag = fallback and book not in config.BOOKMAKERS
        for m in bk.get("markets", []):
            key = m["key"]
            for oc in m.get("outcomes", []):
                price = oc.get("price")
                if not price or price <= 1.0:
                    continue
                o = None
                if key == "h2h":
                    o = Offer("h2h", canon_team(oc["name"]), None, float(price), book, non_preferred=np_flag)
                elif key in ("spreads", "alternate_spreads"):
                    o = Offer("spread", canon_team(oc["name"]), float(oc["point"]), float(price), book,
                              alt=key.startswith("alternate"), non_preferred=np_flag)
                elif key in ("totals", "alternate_totals"):
                    o = Offer("total", oc["name"], float(oc["point"]), float(price), book,
                              alt=key.startswith("alternate"), non_preferred=np_flag)
                elif key in PROP_MARKETS and oc.get("description") and oc.get("point") is not None:
                    stat, alt = PROP_MARKETS[key]
                    o = Offer("prop", oc["name"], float(oc["point"]), float(price), book, player=oc["description"],
                              stat=stat, alt=alt, non_preferred=np_flag)
                if o:
                    sig = (o.market, o.selection, o.line, o.book, o.player, o.stat, o.alt)
                    if sig not in seen:
                        seen.add(sig)
                        go.offers.append(o)
    if fallback and go.books:
        go.notes.append("Sin casas preferidas en la API: se usan otras casas europeas (%s)." % ", ".join(go.books))
    return go


# ------------------------------------------------------------------ archivo manual
TEMPLATE_EXAMPLE = {
    "bookmaker": "bet365",
    "moneyline": [{"team": "EQUIPO LOCAL", "odds": 1.50}, {"team": "EQUIPO VISITANTE", "odds": 2.60}],
    "spreads": [{"team": "EQUIPO LOCAL", "line": -5.5, "odds": 1.91, "alt": False},
                {"team": "EQUIPO VISITANTE", "line": 13.5, "odds": 1.25, "alt": True}],
    "totals": [{"side": "Over", "line": 224.5, "odds": 1.91, "alt": False},
               {"side": "Over", "line": 212.5, "odds": 1.22, "alt": True}],
    "player_props": [{"player": "Nombre Jugador", "stat": "points", "side": "Over", "line": 24.5, "odds": 1.85, "alt": False}],
}


def write_manual_template(games: List[Game]) -> None:
    doc = {
        "_instrucciones": ("Rellena las listas de cada partido con las lineas/cuotas que veas en Bet365 o Winamax. "
                           "stat: points|assists|threes|rebounds. side: Over|Under. alt: true si es linea alternativa. "
                           "Lo escrito aqui se SUMA a lo que venga de la API. Las claves que empiezan por '_' se ignoran."),
        "games": [{"home": g.home_name, "away": g.away_name, "bookmaker": "bet365", "moneyline": [], "spreads": [],
                   "totals": [], "player_props": [], "_ejemplo": TEMPLATE_EXAMPLE} for g in games],
    }
    config.MANUAL_ODDS_FILE.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    log.info("Plantilla creada: %s", config.MANUAL_ODDS_FILE)


def merge_manual(games: List[Game], odds: Dict[str, GameOdds]) -> int:
    if not config.MANUAL_ODDS_FILE.exists():
        return 0
    try:
        doc = json.loads(config.MANUAL_ODDS_FILE.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        log.warning("manual_odds.json ilegible: %s", exc)
        return 0
    idx = {(norm_team(g.home_name), norm_team(g.away_name)): g for g in games}
    n = 0
    for e in doc.get("games", []):
        g = idx.get((norm_team(e.get("home", "")), norm_team(e.get("away", ""))))
        if not g:
            continue
        go = odds.setdefault(g.game_id, GameOdds())
        book = e.get("bookmaker", "manual")
        if book not in go.books:
            go.books.append(book)
        for r in e.get("moneyline", []):
            go.offers.append(Offer("h2h", canon_team(r["team"]), None, float(r["odds"]), book)); n += 1
        for r in e.get("spreads", []):
            go.offers.append(Offer("spread", canon_team(r["team"]), float(r["line"]), float(r["odds"]), book,
                                   alt=bool(r.get("alt"))))
            n += 1
        for r in e.get("totals", []):
            go.offers.append(Offer("total", r["side"].capitalize(), float(r["line"]), float(r["odds"]), book,
                                   alt=bool(r.get("alt"))))
            n += 1
        for r in e.get("player_props", []):
            go.offers.append(Offer("prop", r["side"].capitalize(), float(r["line"]), float(r["odds"]), book,
                                   player=r["player"], stat=r["stat"], alt=bool(r.get("alt"))))
            n += 1
    if n:
        log.info("Archivo manual: %d cuotas anadidas.", n)
    return n


def usable_offers(go: Optional[GameOdds]) -> List[Offer]:
    """Ofertas utilizables: preferidas si las hay; si no, las de respaldo (marcadas)."""
    if not go:
        return []
    return [o for o in go.offers if o.odds > 1.0]
