# Quiniela NBA - analisis por jornada (hora Espana)

## Estructura
```
nba_quiniela/
  main.py          CLI y generacion de informes
  config.py        .env + constantes del modelo
  utils.py         HTTP con reintentos/cabeceras/proxy, cache en disco, normalizacion de nombres
  schedule.py      Ventana "Jornada NBA" (12:00 Madrid -> 12:00 Madrid) y calendario (NBA CDN, respaldo ESPN)
  nba_data.py      nba_api: ratings, pace, L5/L10, splits, descanso/B2B, H2H, logs, USG, DvP + cruce Basketball Reference
  injuries.py      ESPN + RotoWire, clasificador de gravedad (reglas) + LLM opcional
  odds.py          The Odds API (Winamax FR/DE...) + data/manual_odds.json (Bet365 u otras)
  team_model.py    Fase 1 (a ciegas: no recibe cuotas)
  markets.py       Fase 2 (valor vs lineas principales) y Fase 3 (muy segura, cuota >= 1.15)
  player_model.py  Props (puntos/asist./triples/rebotes) en 3 niveles + lideres (Monte Carlo)
  report.py        Consola (rich), HTML interactivo, Excel
  pipeline.py      Orquestador          demo.py  Datos sinteticos de prueba
```

## Instalacion
```
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                   # y edita las claves
python main.py --demo                                  # prueba sin red ni claves
python main.py                                         # jornada de hoy
```
Python 3.10+.

## Bloque B (jugadores)
- F1 ciega: jugador destacado por mercado (mayor techo P90) con proyeccion y justificacion, sin ver cuotas.
- F2: 3 niveles por mercado con cuotas (maximo valor, >=1.80, >=1.15). F3: lideres del partido.
- Excel: ultima pestana `Resumen_mejores_valor` con las mejores selecciones de la jornada.

## Claves (.env)
- `ODDS_API_KEY`: The Odds API (https://the-odds-api.com). Casas por defecto: `bet365,winamax_fr,winamax_de`.
  En The Odds API existen `winamax_fr` y `winamax_de`; **Bet365 normalmente no aparece** -> usa `python main.py --init-manual`
  y rellena `data/manual_odds.json` con lo que veas en Bet365 (se suma a lo de la API).
- `ANTHROPIC_API_KEY` + `USE_LLM_INJURIES=1`: clasificador medico opcional (se promedia con las reglas).
- `HTTP_PROXY_URL`: proxy opcional si stats.nba.com te bloquea.

## Coste de creditos (The Odds API)
Cada mercado cuenta como 1 credito por region/bloque de 10 casas y por partido. Con props y alternativas son ~13 mercados/partido
(~130 creditos con 10 partidos). El plan gratuito (500/mes) no da para uso diario con props: usa `--no-props`, sube `ODDS_CACHE_MIN`
o completa a mano el JSON.

## Opciones
`--date YYYY-MM-DD` · `--demo` · `--no-props` · `--init-manual` · `--no-llm`

## Salidas (carpeta output/)
`quiniela_nba_YYYY-MM-DD.html`, `.xlsx` (+ `.json` con todos los datos).

## Como piensa el modelo (resumen)
- Puntos = (ORtg propio + DRtg rival - media liga) x ritmo/100, ratings = 45% temporada + 35% L10 + 20% L5 (15% Basketball Reference si responde).
- Ajustes: ventaja de campo (2.0), back-to-back, 3 en 4 noches, giras, split local/visitante, bajas (impacto por PIE x minutos x P(no juega)).
- Margen sigma 12 / total sigma 19 (normales). Fase 3 ensancha sigma x1.12 para ser conservadora.
- Props: minutos proyectados x tasa por minuto (L5/L10/L20/temporada) + redistribucion por bajas, ritmo del partido, DvP por posicion y H2H.
- Probabilidades: normal (puntos) y binomial negativa/Poisson (resto). EV = P x cuota - 1.

## Limitaciones
- Herramienta estadistica: no garantiza resultados. Los mercados son eficientes; trata el EV como orientativo.
- Parametros (sigmas, pesos, impacto de bajas) son heuristicos y calibrables en `config.py`.
- Si una casa anula props de jugadores que no juegan, confirmalo en tu casa antes de apostar.
