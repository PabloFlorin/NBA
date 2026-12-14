"""Configuracion central: lee .env y expone constantes del sistema."""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

DATA_DIR = BASE_DIR / "data"
OUTPUT_DIR = BASE_DIR / "output"
CACHE_DIR = BASE_DIR / ".cache"
for _d in (DATA_DIR, OUTPUT_DIR, CACHE_DIR):
    _d.mkdir(exist_ok=True)

MANUAL_ODDS_FILE = DATA_DIR / "manual_odds.json"

TZ_ES = "Europe/Madrid"
TZ_US = "America/New_York"


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return float(default)


def _b(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "si", "on")


# --- APIs ---
ODDS_API_KEY = os.getenv("ODDS_API_KEY", "").strip()
BOOKMAKERS = [b.strip() for b in os.getenv("BOOKMAKERS", "bet365,winamax_fr,winamax_de").split(",") if b.strip()]
ODDS_FALLBACK_REGIONS = os.getenv("ODDS_FALLBACK_REGIONS", "eu").strip()
ODDS_CACHE_MIN = _f("ODDS_CACHE_MIN", 20)
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
USE_LLM_INJURIES = _b("USE_LLM_INJURIES", "0")
LLM_MODEL = os.getenv("LLM_MODEL", "claude-sonnet-5-5")
PROXY_URL = os.getenv("HTTP_PROXY_URL", "").strip() or None
REQUEST_DELAY = _f("REQUEST_DELAY_SEC", 1.0)
BR_ENABLED = _b("BR_ENABLED", "1")

# --- Modelo ---
MIN_SAFE_ODDS = max(_f("MIN_SAFE_ODDS", 1.15), 1.11)   # nunca por debajo de 1.10
RISKY_MIN_ODDS = _f("RISKY_MIN_ODDS", 1.80)
HOME_ADV = _f("HOME_ADV", 2.0)                         # ventaja de campo total en puntos de margen
SIGMA_MARGIN = _f("SIGMA_MARGIN", 12.0)
SIGMA_TOTAL = _f("SIGMA_TOTAL", 19.0)
SAFETY_SIGMA_MULT = 1.12                               # Fase 3: se ensancha la incertidumbre
N_SIMS = int(_f("N_SIMS", 20000))
SEED = 7

# Pesos de ventanas de rendimiento (equipos)
TEAM_W = {"season": 0.45, "l10": 0.35, "l5": 0.20}
# Pesos de ventanas (jugadores, por minuto)
PLAYER_W = {"l5": 0.25, "l10": 0.30, "l20": 0.25, "season": 0.20}

# Umbrales de "muy seguro"
SAFE_MIN_PROB = {"winner": 0.62, "spread": 0.72, "total": 0.72, "prop": 0.70}

PROP_STATS = ["points", "assists", "threes", "rebounds"]
PROP_LABEL_ES = {"points": "Puntos", "assists": "Asistencias", "threes": "Triples", "rebounds": "Rebotes"}
