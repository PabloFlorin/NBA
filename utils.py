"""Utilidades: HTTP robusto (reintentos, cabeceras, proxy), cache en disco y normalizacion de nombres."""
from __future__ import annotations

import hashlib
import logging
import math
import pickle
import random
import re
import time
import unicodedata
from typing import Any, Callable, Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from rich.logging import RichHandler

import config

logging.basicConfig(level=logging.INFO, format="%(message)s", datefmt="[%X]",
                    handlers=[RichHandler(rich_tracebacks=False, show_path=False, markup=False)])
log = logging.getLogger("nba")

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64; rv:125.0) Gecko/20100101 Firefox/125.0",
]

NBA_HEADERS = {
    "Host": "stats.nba.com",
    "User-Agent": USER_AGENTS[0],
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Referer": "https://www.nba.com/",
    "Origin": "https://www.nba.com",
    "x-nba-stats-origin": "stats",
    "x-nba-stats-token": "true",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-site",
}

_session: Optional[requests.Session] = None


def session() -> requests.Session:
    global _session
    if _session is None:
        s = requests.Session()
        retry = Retry(total=4, backoff_factor=1.5, status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=("GET",), respect_retry_after_header=True)
        s.mount("https://", HTTPAdapter(max_retries=retry))
        s.mount("http://", HTTPAdapter(max_retries=retry))
        if config.PROXY_URL:
            s.proxies = {"http": config.PROXY_URL, "https": config.PROXY_URL}
        _session = s
    return _session


def polite_sleep(extra: float = 0.0) -> None:
    time.sleep(config.REQUEST_DELAY + random.uniform(0, 0.5) + extra)


# ---------------------------------------------------------------- cache en disco
def _cache_path(key: str):
    return config.CACHE_DIR / (hashlib.md5(key.encode("utf-8")).hexdigest() + ".pkl")


def cache_get(key: str, ttl_sec: float) -> Any:
    p = _cache_path(key)
    if p.exists() and (time.time() - p.stat().st_mtime) < ttl_sec:
        try:
            with open(p, "rb") as fh:
                return pickle.load(fh)
        except Exception:
            return None
    return None


def cache_set(key: str, obj: Any) -> None:
    try:
        with open(_cache_path(key), "wb") as fh:
            pickle.dump(obj, fh)
    except Exception as exc:  # cache nunca debe romper la ejecucion
        log.debug("cache_set fallo: %s", exc)


def cached_call(key: str, ttl_sec: float, fn: Callable[[], Any]) -> Any:
    hit = cache_get(key, ttl_sec)
    if hit is not None:
        return hit
    val = fn()
    cache_set(key, val)
    return val


def http_json(url: str, params: Optional[dict] = None, headers: Optional[dict] = None,
              ttl_sec: float = 0, timeout: int = 40, return_headers: bool = False):
    """GET JSON con cache opcional. Devuelve el JSON (o (json, headers) si return_headers)."""
    key = f"GET::{url}::{sorted((params or {}).items())}"
    if ttl_sec:
        hit = cache_get(key, ttl_sec)
        if hit is not None:
            return hit if return_headers else hit[0]
    h = {"User-Agent": random.choice(USER_AGENTS), "Accept": "application/json,text/plain,*/*"}
    if headers:
        h.update(headers)
    r = session().get(url, params=params, headers=h, timeout=timeout)
    r.raise_for_status()
    out = (r.json(), dict(r.headers))
    if ttl_sec:
        cache_set(key, out)
    return out if return_headers else out[0]


def http_text(url: str, ttl_sec: float = 0, timeout: int = 40) -> str:
    key = f"TXT::{url}"
    if ttl_sec:
        hit = cache_get(key, ttl_sec)
        if hit is not None:
            return hit
    r = session().get(url, headers={"User-Agent": random.choice(USER_AGENTS), "Accept-Language": "en-US,en;q=0.9"},
                      timeout=timeout)
    r.raise_for_status()
    if ttl_sec:
        cache_set(key, r.text)
    return r.text


def retry_call(fn: Callable[[], Any], tries: int = 4, base: float = 2.0, what: str = "llamada"):
    last = None
    for i in range(tries):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            last = exc
            wait = base * (2 ** i) + random.uniform(0, 1)
            log.warning("%s fallo (%s). Reintento %d/%d en %.1fs", what, str(exc)[:90], i + 1, tries, wait)
            time.sleep(wait)
    raise RuntimeError(f"{what} fallo tras {tries} intentos: {last}")


# ---------------------------------------------------------------- normalizacion
_SUFFIX = {"jr", "sr", "ii", "iii", "iv", "v"}


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def norm_name(s: str) -> str:
    """Normaliza nombres de jugador: sin tildes, sin puntuacion, sin sufijos (Jr., III...)."""
    s = strip_accents(str(s)).lower().replace("-", " ")
    s = re.sub(r"[^a-z\s]", "", s)
    parts = [p for p in s.split() if p not in _SUFFIX]
    return " ".join(parts)


_TEAM_ALIASES = {
    "los angeles clippers": "la clippers", "l.a. clippers": "la clippers", "la clippers": "la clippers",
    "los angeles lakers": "los angeles lakers", "l.a. lakers": "los angeles lakers",
    "portland trailblazers": "portland trail blazers", "trail blazers": "portland trail blazers",
}


def norm_team(s: str) -> str:
    s = strip_accents(str(s)).lower().replace("*", "").strip()
    s = re.sub(r"\s+", " ", s)
    return _TEAM_ALIASES.get(s, s)


# ---------------------------------------------------------------- matematicas
def phi(x: float) -> float:
    """CDF normal estandar."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def round_half(x: float) -> float:
    return round(x * 2.0) / 2.0


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def fmt_line(x: float) -> str:
    return f"{x:+.1f}"


def safe_float(x, default: float = 0.0) -> float:
    try:
        v = float(x)
        return default if math.isnan(v) else v
    except (TypeError, ValueError):
        return default
