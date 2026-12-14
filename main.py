"""Punto de entrada.  Ejemplos:
    python main.py                    # jornada de hoy (12:00 Madrid -> 12:00 manana)
    python main.py --date 2026-12-14  # otra jornada
    python main.py --demo             # prueba con datos sinteticos (sin red)
    python main.py --init-manual      # crea data/manual_odds.json para anadir lineas de Bet365/Winamax a mano
"""
from __future__ import annotations

import argparse
from datetime import date, datetime

import config
import report
from schedule import ES, games_in_window
from utils import log


def main() -> int:
    ap = argparse.ArgumentParser(description="Quiniela NBA - analisis por jornada (hora Espana)")
    ap.add_argument("--date", help="Fecha de la jornada YYYY-MM-DD (por defecto, hoy en Madrid)")
    ap.add_argument("--demo", action="store_true", help="Datos sinteticos para probar el sistema")
    ap.add_argument("--no-props", action="store_true", help="No pedir player props a la API (ahorra creditos)")
    ap.add_argument("--init-manual", action="store_true", help="Crear plantilla data/manual_odds.json con los partidos de la jornada")
    ap.add_argument("--no-llm", action="store_true", help="Desactivar el clasificador LLM de lesiones")
    a = ap.parse_args()
    if a.no_llm:
        config.USE_LLM_INJURIES = False
    ref = date.fromisoformat(a.date) if a.date else None
    if ref is None and datetime.now(ES).hour < 12 and not a.demo:
        log.warning("Son antes de las 12:00 en Madrid: la jornada 'de hoy' empieza al mediodia. "
                    "Si buscas la jornada que esta en curso (partidos de anoche/madrugada) usa --date con la fecha de ayer.")

    if a.init_manual:
        from odds import write_manual_template
        games, *_ = games_in_window(ref)
        write_manual_template(games)
        return 0

    import pipeline
    res = pipeline.run_demo() if a.demo else pipeline.run(ref, include_props=not a.no_props)
    jd = res["meta"]["jornada"]
    report.console_report(res)
    if not res["games"]:
        return 0
    stem = f"quiniela_nba_{jd}" + ("_DEMO" if res["meta"].get("demo") else "")
    html_p, xlsx_p = config.OUTPUT_DIR / f"{stem}.html", config.OUTPUT_DIR / f"{stem}.xlsx"
    report.html_report(res, html_p)
    report.excel_report(res, xlsx_p)
    (config.OUTPUT_DIR / f"{stem}.json").write_text(__import__("json").dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    log.info("HTML:  %s", html_p)
    log.info("Excel: %s", xlsx_p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
