"""Informes: consola (rich), HTML interactivo autocontenido y Excel (.xlsx)."""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import List

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

import config

STATS = config.PROP_STATS
LBL = config.PROP_LABEL_ES


def pk(p: dict | None, with_book: bool = True) -> str:
    if not p or p.get("odds") is None:
        return (p or {}).get("label", "—") if p and p.get("label") not in (None, "—") else "—"
    s = f"{p['label']} @{p['odds']:.2f}"
    return s + (f" [{p['book']}]" if with_book and p.get("book") else "")


def pct(x) -> str:
    return "—" if x is None else f"{x:.0%}"


def ev(x) -> str:
    return "—" if x is None else f"{x:+.1%}"


# ===================================================================== CONSOLA
def console_report(res: dict) -> None:
    c = Console()
    m = res["meta"]
    c.print(Panel.fit(f"[bold]QUINIELA NBA - Jornada {m['jornada']}[/bold]\nVentana: {m['window_start']} -> {m['window_end']} (hora Espana)"
                      f"\nPartidos: {m['n_games']}" + ("   [yellow]MODO DEMO (datos sinteticos)[/yellow]" if m.get("demo") else ""),
                      border_style="cyan"))
    if not res["games"]:
        c.print("[yellow]No hay partidos en esta jornada.[/yellow]")
        return
    t = Table(title="Resumen de la jornada", box=box.SIMPLE_HEAVY, show_lines=False)
    for col in ("Hora", "Partido", "F1 ganador", "F1 handicap", "F1 total", "F2 ganador", "F2 handicap", "F2 total"):
        t.add_column(col, overflow="fold")
    for g in res["games"]:
        p1, p2 = g["phase1"], g["phase2"]
        t.add_row(g["time_es"], f"{g['away_abbr']} @ {g['home_abbr']}", f"{p1['winner']} ({p1['win_prob']:.0%})", p1["fair_spread_text"],
                  f"{p1['ou_pick']} ~{p1['proj_total']:.1f}", pk(p2["winner"], False), pk(p2["spread"], False), pk(p2["total"], False))
    c.print(t)
    bt = Table(title="MEJORES SELECCIONES DE VALOR DE LA JORNADA", box=box.SIMPLE_HEAVY)
    for col in ("Tipo", "Partido", "Seleccion", "Cuota", "P modelo", "EV"):
        bt.add_column(col, overflow="fold")
    for x in res.get("best", []):
        bt.add_row(x["kind"], x["game"], x["selection"] + ("" if x.get("positive") else " (EV<0)"), f"{x['odds']:.2f}", pct(x["p_model"]), ev(x["ev"]))
    c.print(bt)
    for g in res["games"]:
        c.rule(f"[bold]{g['time_es']}  {g['away']} @ {g['home']}[/bold]")
        p1, p2, p3 = g["phase1"], g["phase2"], g["phase3"]
        c.print(f"[bold cyan]FASE 1 (a ciegas):[/bold cyan] {p1['winner']} ({p1['win_prob']:.0%}) | {p1['fair_spread_text']} | "
                f"Total {p1['proj_total']:.1f} -> {p1['ou_text']}")
        c.print(f"  {p1['explanation']}\n  [dim]{p1['form']}[/dim]")
        if not p2["has_odds"]:
            c.print("[yellow]  Sin cuotas principales (configura ODDS_API_KEY o data/manual_odds.json).[/yellow]")
        for k, n in (("winner", "Ganador"), ("spread", "Handicap"), ("total", "Over/Under")):
            c.print(f"[bold green]FASE 2 {n}:[/bold green] {pk(p2[k])}  EV {ev(p2[k].get('ev'))}  [dim]{p2[k].get('note', '')}[/dim]")
        for k, n in (("winner", "Ganador"), ("spread", "Handicap"), ("total", "Over/Under")):
            c.print(f"[bold magenta]FASE 3 {n} seguro:[/bold magenta] {pk(p3[k])}  P {pct(p3[k].get('p_model'))}  [dim]{p3[k].get('note', '')}[/dim]")
        for s_ in STATS:
            h = (g["p1_players"].get(s_) or [None])[0]
            if h:
                c.print(f"[bold yellow]JUGADORES F1 {LBL[s_]}:[/bold yellow] {h['player']} ({h['team']}) proy. {h['proj']:.1f} (techo P90 {h['p90']:.1f}) [dim]{h['why']}[/dim]")
        inj = g["injuries"]["home"] + g["injuries"]["away"]
        if inj:
            it = Table(title="Lesiones / dudas", box=box.MINIMAL)
            for col in ("Jugador", "Estado", "Dolencia", "P(no juega)", "Veredicto", "Impacto"):
                it.add_column(col)
            for i in inj:
                it.add_row(i["player"], i["status"], i["detail_es"], pct(i["p_out"]), i["label"], f"{i['impact']:.1f}")
            c.print(it)
        pt = Table(title="Jugadores F2 - props con cuotas (top por minutos)", box=box.MINIMAL, show_lines=False)
        for col in ("Jugador", "Min", "Mercado", "Proy.", "Valor", "Elevada >=1.80", "Segura >=1.15"):
            pt.add_column(col, overflow="fold")
        for r in g["props"][:8]:
            for s in STATS:
                mk = r["markets"][s]
                if not mk["value"] and not mk["safe"] and not mk["risky"]:
                    continue
                pt.add_row(r["player"] + (" !" if r["flag"] else ""), f"{r['minutes']:.0f}", LBL[s], f"{mk['proj']:.1f}",
                           pk(mk["value"], False), pk(mk["risky"], False), pk(mk["safe"], False))
        if pt.row_count:
            c.print(pt)
        lt = Table(title="Jugadores F3 - Lideres del partido (prob. Monte Carlo)", box=box.MINIMAL)
        for col in ("Mercado", "1o", "2o", "3o"):
            lt.add_column(col)
        for s, n in (("points", "Maximo anotador"), ("assists", "Maximo asistidor"), ("rebounds", "Maximo reboteador")):
            cells = [f"{x['player']} ({x['team']}) {x['prob']:.0%}" for x in g["leaders"][s]]
            lt.add_row(n, *(cells + [""] * (3 - len(cells))))
        c.print(lt)


# ===================================================================== EXCEL
HDR_FILL = PatternFill("solid", fgColor="1F3A5F")
HDR_FONT = Font(name="Arial", bold=True, color="FFFFFF", size=10)
BASE_FONT = Font(name="Arial", size=10)
THIN = Side(style="thin", color="D0D7E2")


def _sheet(wb, title, headers, rows, widths=None):
    ws = wb.create_sheet(title)
    ws.append(headers)
    for r in rows:
        ws.append(r)
    for c in ws[1]:
        c.fill, c.font = HDR_FILL, HDR_FONT
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.font = BASE_FONT
            c.alignment = Alignment(vertical="top", wrap_text=True)
            c.border = Border(bottom=THIN)
    for i, h in enumerate(headers, 1):
        w = (widths or {}).get(i) or min(max(len(str(h)) + 2, 12), 40)
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    if rows:
        ws.auto_filter.ref = ws.dimensions
    return ws


def _fmt_pick(p):
    return pk(p, True)


def excel_report(res: dict, path: Path) -> None:
    wb = Workbook()
    wb.remove(wb.active)
    G = res["games"]
    _sheet(wb, "Resumen", ["Hora (ES)", "Partido", "F1 ganador", "F1 P", "F1 handicap justo", "F1 total proy.", "F1 O/U",
                           "F2 ganador", "F2 handicap", "F2 total", "F3 ganador seguro", "F3 handicap seguro", "F3 total seguro"],
           [[g["time_es"], f"{g['away']} @ {g['home']}", g["phase1"]["winner"], round(g["phase1"]["win_prob"], 3),
             g["phase1"]["fair_spread_text"], round(g["phase1"]["proj_total"], 1), g["phase1"]["ou_text"],
             _fmt_pick(g["phase2"]["winner"]), _fmt_pick(g["phase2"]["spread"]), _fmt_pick(g["phase2"]["total"]),
             _fmt_pick(g["phase3"]["winner"]), _fmt_pick(g["phase3"]["spread"]), _fmt_pick(g["phase3"]["total"])] for g in G],
           {2: 34, 3: 22, 5: 26, 7: 40, 8: 30, 9: 30, 10: 24, 11: 30, 12: 30, 13: 24})
    _sheet(wb, "Fase1_ciega", ["Hora", "Partido", "Ganador", "Prob.", "Handicap justo", "Pts local", "Pts visit.", "Total proy.",
                               "Linea total justa", "Ref. estadistica", "Seleccion O/U", "Explicacion bajas", "Forma/contexto"],
           [[g["time_es"], f"{g['away']} @ {g['home']}", p["winner"], round(p["win_prob"], 3), p["fair_spread_text"],
             round(p["proj_home"], 1), round(p["proj_away"], 1), round(p["proj_total"], 1), p["fair_total_line"],
             round(p["ou_ref"], 1), p["ou_pick"], p["explanation"], p["form"]] for g in G for p in [g["phase1"]]],
           {2: 34, 12: 70, 13: 70})
    rows2 = []
    for g in G:
        for k, n in (("winner", "Ganador"), ("spread", "Handicap"), ("total", "Over/Under")):
            p = g["phase2"][k]
            rows2.append([g["time_es"], f"{g['away']} @ {g['home']}", n, p["label"], p["odds"], p["book"],
                          None if p["p_model"] is None else round(p["p_model"], 3), None if p["implied"] is None else round(p["implied"], 3),
                          None if p["ev"] is None else round(p["ev"], 3), p["note"]])
    _sheet(wb, "Fase2_lineas_principales", ["Hora", "Partido", "Mercado", "Seleccion", "Cuota", "Casa", "P modelo", "P implicita", "EV", "Motivo"],
           rows2, {2: 34, 4: 28, 10: 80})
    rows3 = []
    for g in G:
        for k, n in (("winner", "Ganador"), ("spread", "Handicap alt."), ("total", "Over/Under alt.")):
            p = g["phase3"][k]
            rows3.append([g["time_es"], f"{g['away']} @ {g['home']}", n, p["label"], p["odds"], p["book"],
                          None if p["p_model"] is None else round(p["p_model"], 3), None if p["cushion"] is None else round(p["cushion"], 1),
                          "SI" if p.get("safe_ok") else "NO/CAUTELA", p["note"]])
    _sheet(wb, "Fase3_muy_segura", ["Hora", "Partido", "Mercado", "Seleccion", "Cuota", "Casa", "P conservadora", "Colchon (pts)", "Muy segura", "Nota"],
           rows3, {2: 34, 4: 28, 10: 80})
    r1 = []
    for g in G:
        for st in STATS:
            for i, x in enumerate(g["p1_players"].get(st, []), 1):
                r1.append([g["time_es"], f"{g['away_abbr']}@{g['home_abbr']}", LBL[st], i, x["player"], x["team"], round(x["proj"], 1),
                           round(x["p90"], 1), round(x["season_avg"], 1), round(x["minutes"], 1), x["why"]])
    _sheet(wb, "Jugadores_F1_ciega", ["Hora", "Partido", "Mercado", "Puesto (1=destacado)", "Jugador", "Eq.", "Proyeccion", "Techo P90",
                                      "Media temporada", "Min proy.", "Justificacion"], r1, {2: 14, 5: 24, 11: 90})
    rp = []
    for g in G:
        for r in g["props"]:
            for s in STATS:
                mk = r["markets"][s]
                row = [g["time_es"], f"{g['away_abbr']}@{g['home_abbr']}", r["player"], r["team_abbr"], r["pos"], round(r["minutes"], 1),
                       round(r["usg"], 3), LBL[s], round(mk["proj"], 1)]
                for t in ("value", "risky", "safe"):
                    p = mk[t]
                    row += [p["label"] if p else "", p["odds"] if p else None, p["book"] if p else "",
                            round(p["p_model"], 3) if p else None, round(p["ev"], 3) if p else None]
                row.append(r["flag"] or (mk["risky"]["note"] if mk["risky"] else ""))
                rp.append(row)
    hdr = ["Hora", "Partido", "Jugador", "Eq.", "Pos", "Min proy.", "USG", "Mercado", "Proyeccion"]
    for t in ("Valor", "Elevada(>=1.80)", "Segura(>=1.15)"):
        hdr += [f"{t} sel.", f"{t} cuota", f"{t} casa", f"{t} P", f"{t} EV"]
    _sheet(wb, "Jugadores_F2_cuotas", hdr + ["Notas"], rp, {3: 24, 28: 70})
    rl = []
    for g in G:
        for s, n in (("points", "Max. anotador"), ("assists", "Max. asistidor"), ("rebounds", "Max. reboteador")):
            for i, x in enumerate(g["leaders"][s], 1):
                rl.append([g["time_es"], f"{g['away_abbr']}@{g['home_abbr']}", n, i, x["player"], x["team"], round(x["prob"], 3),
                           None if x["fair_odds"] is None else round(x["fair_odds"], 2), round(x["proj"], 1)])
    _sheet(wb, "Jugadores_F3_lideres", ["Hora", "Partido", "Mercado", "Puesto", "Jugador", "Eq.", "Probabilidad", "Cuota justa", "Proyeccion"], rl, {5: 26})
    ri = []
    for g in G:
        for side in ("home", "away"):
            for i in g["injuries"][side]:
                ri.append([g["time_es"], f"{g['away_abbr']}@{g['home_abbr']}", g[side], i["player"], i["status"], i["detail_es"],
                           round(i["p_out"], 2), i["label"], i["impact"], ", ".join(i.get("sources") or []), i.get("llm", "")])
    _sheet(wb, "Lesiones", ["Hora", "Partido", "Equipo", "Jugador", "Estado", "Dolencia", "P(no juega)", "Veredicto", "Impacto (pts margen)", "Fuentes", "LLM"], ri, {3: 24, 4: 22})
    rc = []
    for g in G:
        for side in ("home", "away"):
            c = g["context"][side]
            rc.append([g["time_es"], f"{g['away_abbr']}@{g['home_abbr']}", c["name"], "Local" if side == "home" else "Visitante", c["record"],
                       c["rec_l5"], c["rec_l10"], round(c["ortg"], 1), round(c["drtg"], 1), round(c["net_season"], 1), round(c["net_l10"], 1),
                       round(c["net_l5"], 1), round(c["pace"], 1), c["rest_days"], "SI" if c["b2b"] else "no", c["games_last4"], c["road_trip"],
                       "; ".join(h["text"] for h in g["context"]["h2h"][:3])])
    _sheet(wb, "Contexto_equipos", ["Hora", "Partido", "Equipo", "Rol", "Record", "L5", "L10", "ORtg", "DRtg", "Net temp.", "Net L10", "Net L5",
                                    "Pace", "Descanso (dias)", "B2B", "Partidos en 4 noches", "Gira fuera", "H2H reciente"], rc, {3: 24, 18: 60})
    ws = wb.create_sheet("Info")
    notes = [f"Jornada: {res['meta']['jornada']}", f"Ventana: {res['meta']['window_start']} -> {res['meta']['window_end']} (Europe/Madrid)",
             "Fase 1 se calcula SIN acceso a cuotas. Las columnas EV = P_modelo x cuota - 1.",
             "Casa marcada con * = no esta en tu lista preferida (modo respaldo).",
             "Herramienta de analisis estadistico: no garantiza resultados. Juega con responsabilidad (+18)."]
    if res["meta"].get("demo"):
        notes.insert(0, "MODO DEMO: datos sinteticos, no usar para apostar.")
    for n in notes:
        ws.append([n])
    ws.column_dimensions["A"].width = 120
    for row in ws.iter_rows():
        for c in row:
            c.font = BASE_FONT
    rb = [[i, x["kind"], x["game"], x["selection"], x["odds"], x["book"], round(x["p_model"], 3), round(x["implied"], 3), round(x["ev"], 3),
           "SI" if x.get("positive") else "NO (EV<0)", x["note"]] for i, x in enumerate(res.get("best", []), 1)]
    _sheet(wb, "Resumen_mejores_valor", ["#", "Tipo", "Partido", "Seleccion", "Cuota", "Casa", "P modelo", "P implicita", "EV", "Valor positivo", "Nota"],
           rb, {2: 24, 3: 22, 4: 44, 11: 60})
    wb.save(path)


# ===================================================================== HTML
CSS = """
:root{--bg:#f5f7fb;--card:#fff;--tx:#17202e;--mut:#5d6b82;--bd:#dfe5ee;--acc:#1f5fbf;--ok:#12805c;--bad:#b3261e;--warn:#b26a00;--chip:#eaf0fb}
@media (prefers-color-scheme:dark){:root{--bg:#0f141c;--card:#171e2a;--tx:#e8edf5;--mut:#9aa8bf;--bd:#27324a;--acc:#6aa6ff;--ok:#43c59e;--bad:#ff8a80;--warn:#ffb84d;--chip:#1f2a3f}}
*{box-sizing:border-box}body{margin:0;font:14px/1.45 system-ui,Segoe UI,Arial,sans-serif;background:var(--bg);color:var(--tx)}
header{padding:18px 22px;background:var(--card);border-bottom:1px solid var(--bd);position:sticky;top:0;z-index:5}
h1{margin:0;font-size:20px}h2{font-size:16px;margin:0}h3{font-size:14px;margin:14px 0 6px;color:var(--acc)}
.sub{color:var(--mut);font-size:12px}main{max-width:1250px;margin:0 auto;padding:16px}
.card{background:var(--card);border:1px solid var(--bd);border-radius:10px;margin:14px 0;overflow:hidden}
.card>summary{cursor:pointer;padding:12px 16px;display:flex;gap:12px;align-items:center;flex-wrap:wrap;list-style:none}
.card>summary::-webkit-details-marker{display:none}.card .body{padding:4px 16px 16px}
.time{background:var(--acc);color:#fff;border-radius:6px;padding:2px 8px;font-weight:700}
.chip{background:var(--chip);border-radius:20px;padding:2px 9px;font-size:12px;margin-left:4px}
table{border-collapse:collapse;width:100%;font-size:13px}th,td{border-bottom:1px solid var(--bd);padding:6px 8px;text-align:left;vertical-align:top}
th{font-size:12px;color:var(--mut);position:sticky;top:0;background:var(--card)}.wrap{overflow-x:auto}
.pos{color:var(--ok);font-weight:600}.neg{color:var(--bad)}.warn{color:var(--warn)}.mut{color:var(--mut)}
.bar{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0}input,select,button{background:var(--card);color:var(--tx);border:1px solid var(--bd);border-radius:6px;padding:6px 10px;font:inherit}
button{cursor:pointer}.tabs{display:flex;gap:6px;margin:10px 0}.tabs button.on{background:var(--acc);color:#fff;border-color:var(--acc)}
.pane{display:none}.pane.on{display:block}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px}
.box{border:1px solid var(--bd);border-radius:8px;padding:10px}.k{font-size:11px;color:var(--mut);text-transform:uppercase;letter-spacing:.04em}
.demo{background:#fff3cd;color:#664d03;padding:8px 16px;font-weight:600}
"""

JS = """
const $=(s,r=document)=>[...r.querySelectorAll(s)];
$('.tabs').forEach(t=>{const card=t.closest('.body');$('button',t).forEach(b=>b.onclick=()=>{
 $('button',t).forEach(x=>x.classList.toggle('on',x===b));$('.pane',card).forEach(p=>p.classList.toggle('on',p.dataset.k===b.dataset.k));});});
document.getElementById('q').oninput=e=>{const q=e.target.value.toLowerCase();$('tr.pl').forEach(r=>r.style.display=r.textContent.toLowerCase().includes(q)?'':'none');};
document.getElementById('mo').onchange=e=>{const m=parseFloat(e.target.value)||0;$('tr.pl').forEach(r=>{r.dataset.hide=(parseFloat(r.dataset.min)<m)?'1':'';});
 $('tr.pl').forEach(r=>{if(r.dataset.hide)r.style.display='none';else if(!document.getElementById('q').value)r.style.display='';});};
document.getElementById('ex').onclick=()=>$('details.card').forEach(d=>d.open=true);
document.getElementById('co').onclick=()=>$('details.card').forEach(d=>d.open=false);
"""


def _e(x) -> str:
    return html.escape("" if x is None else str(x))


def _pick_html(p) -> str:
    if not p or p.get("odds") is None:
        return f"<span class='mut'>{_e((p or {}).get('label', '—'))}</span>"
    evc = "pos" if (p.get("ev") or 0) > 0 else "neg"
    return (f"<b>{_e(p['label'])}</b> @{p['odds']:.2f} <span class='mut'>[{_e(p['book'])}]</span><br>"
            f"<span class='mut'>P {pct(p['p_model'])} · impl. {pct(p['implied'])} · </span><span class='{evc}'>EV {ev(p['ev'])}</span>")


def _game_html(g: dict) -> str:
    p1, p2, p3 = g["phase1"], g["phase2"], g["phase3"]
    ctx = g["context"]
    head = (f"<summary><span class='time'>{_e(g['time_es'])}</span><h2>{_e(g['away'])} @ {_e(g['home'])}</h2>"
            f"<span class='chip'>F1: {_e(p1['winner'])} {p1['win_prob']:.0%}</span><span class='chip'>{_e(p1['fair_spread_text'])}</span>"
            f"<span class='chip'>{_e(p1['ou_pick'])} {p1['proj_total']:.1f}</span>"
            f"<span class='chip'>Casas: {_e(', '.join(g['books']) or 'sin cuotas')}</span></summary>")
    f1 = (f"<div class='grid'><div class='box'><div class='k'>Ganador proyectado</div><b>{_e(p1['winner'])}</b> ({p1['win_prob']:.0%})</div>"
          f"<div class='box'><div class='k'>Handicap justo</div><b>{_e(p1['fair_spread_text'])}</b> (margen {abs(p1['proj_margin']):.1f})</div>"
          f"<div class='box'><div class='k'>Total proyectado</div><b>{p1['proj_total']:.1f}</b> (linea justa {p1['fair_total_line']:.1f})<br>"
          f"Seleccion: <b>{_e(p1['ou_text'])}</b></div></div>"
          f"<p>{_e(p1['explanation'])}</p><p class='mut'>{_e(p1['form'])}</p>")
    names = {"winner": "Ganador", "spread": "Handicap", "total": "Over/Under"}
    f2 = "<div class='wrap'><table><tr><th>Mercado</th><th>Seleccion</th><th>Motivo</th></tr>" + "".join(
        f"<tr><td>{names[k]}</td><td>{_pick_html(p2[k])}</td><td class='mut'>{_e(p2[k]['note'])}</td></tr>" for k in names) + "</table></div>"
    if not p2["has_odds"]:
        f2 = "<p class='warn'>Sin cuotas principales: configura ODDS_API_KEY o rellena data/manual_odds.json.</p>" + f2
    f3 = "<div class='wrap'><table><tr><th>Mercado</th><th>Seleccion muy segura</th><th>Nota</th></tr>" + "".join(
        f"<tr><td>{names[k]}</td><td>{_pick_html(p3[k])}</td><td class='mut'>{_e(p3[k]['note'])}</td></tr>" for k in names) + "</table></div>"
    pr = ["<div class='wrap'><table><tr><th>Jugador</th><th>Min</th><th>Mercado</th><th>Proy.</th><th>Maximo valor</th><th>Elevada (&ge;1.80)</th><th>Segura (&ge;1.15)</th></tr>"]
    for r in g["props"]:
        first = True
        for s in STATS:
            mk = r["markets"][s]
            name = f"<b>{_e(r['player'])}</b> <span class='mut'>{_e(r['team_abbr'])} · {r['pos']}</span>" + (f"<br><span class='warn'>{_e(r['flag'])}</span>" if r["flag"] and first else "")
            mins_txt = f"{r['minutes']:.0f}" if first else ""
            pr.append(f"<tr class='pl' data-min='{r['minutes']:.1f}'><td>{name if first else ''}</td><td>{mins_txt}</td><td>{LBL[s]}</td>"
                      f"<td>{mk['proj']:.1f}</td><td>{_pick_html(mk['value'])}</td><td>{_pick_html(mk['risky'])}<br><span class='mut'>{_e((mk['risky'] or {}).get('note', ''))}</span></td>"
                      f"<td>{_pick_html(mk['safe'])}</td></tr>")
            first = False
    pr.append("</table></div>")
    ld = "<div class='grid'>" + "".join(
        f"<div class='box'><div class='k'>{n}</div>" + "".join(f"<div>{i}. <b>{_e(x['player'])}</b> ({_e(x['team'])}) {x['prob']:.0%} <span class='mut'>· cuota justa {x['fair_odds']:.2f} · proy. {x['proj']:.1f}</span></div>"
                                                                  for i, x in enumerate(g["leaders"][s], 1) if x["fair_odds"]) + "</div>"
        for s, n in (("points", "Maximo anotador"), ("assists", "Maximo asistidor"), ("rebounds", "Maximo reboteador"))) + "</div>"
    inj = ["<div class='wrap'><table><tr><th>Equipo</th><th>Jugador</th><th>Estado</th><th>Dolencia</th><th>P(no juega)</th><th>Veredicto</th><th>Impacto</th></tr>"]
    for side in ("home", "away"):
        for i in g["injuries"][side]:
            cls = "neg" if i["p_out"] >= 0.65 else ("warn" if i["p_out"] >= 0.35 else "pos")
            inj.append(f"<tr><td>{_e(g[side + '_abbr'])}</td><td>{_e(i['player'])}</td><td>{_e(i['status'])}</td><td>{_e(i['detail_es'])}</td>"
                       f"<td>{pct(i['p_out'])}</td><td class='{cls}'>{_e(i['label'])}</td><td>{i['impact']:.1f}</td></tr>")
    inj.append("</table></div>")
    ct = "<div class='wrap'><table><tr><th>Equipo</th><th>Record</th><th>L5/L10</th><th>ORtg</th><th>DRtg</th><th>Net</th><th>Net L10</th><th>Pace</th><th>Descanso</th></tr>"
    for side in ("home", "away"):
        c = ctx[side]
        ct += (f"<tr><td>{_e(c['name'])}</td><td>{c['record']}</td><td>{c['rec_l5']} / {c['rec_l10']}</td><td>{c['ortg']:.1f}</td><td>{c['drtg']:.1f}</td>"
               f"<td>{c['net_season']:+.1f}</td><td>{c['net_l10']:+.1f}</td><td>{c['pace']:.1f}</td>"
               f"<td>{'<span class=warn>B2B</span>' if c['b2b'] else str(c['rest_days']) + ' d'} · {c['games_last4']} en 4 noches</td></tr>")
    ct += "</table></div><p class='mut'>H2H reciente: " + _e(" | ".join(h["text"] for h in ctx["h2h"]) or "sin datos") + "</p>"
    p1h = ["<div class='grid'>"]
    for st in STATS:
        lst = g["p1_players"].get(st, [])
        if lst:
            h = lst[0]
            alt = "".join(f"<div class='mut'>{i}. {_e(x['player'])} ({_e(x['team'])}) proy. {x['proj']:.1f}</div>" for i, x in enumerate(lst[1:], 2))
            p1h.append(f"<div class='box'><div class='k'>{LBL[st]} · destacado</div><b>{_e(h['player'])}</b> ({_e(h['team'])})<br>"
                       f"Proy. <b>{h['proj']:.1f}</b> · techo P90 {h['p90']:.1f}<br><span class='mut'>{_e(h['why'])}</span>{alt}</div>")
    p1h.append("</div><p class='mut'>Calculado sin ver lineas ni cuotas.</p>")
    tabs = [("f1", "Partido F1 · A ciegas", f1), ("f2", "Partido F2 · Lineas principales", f2), ("f3", "Partido F3 · Muy segura", f3),
            ("j1", "Jugadores F1 · A ciegas", "".join(p1h)),
            ("pr", "Jugadores F2 · Cuotas", "".join(pr)), ("ld", "Jugadores F3 · Lideres", ld), ("in", "Lesiones", "".join(inj)), ("ct", "Contexto", ct)]
    bar = "<div class='tabs'>" + "".join(f"<button data-k='{k}' class='{'on' if i == 0 else ''}'>{t}</button>" for i, (k, t, _) in enumerate(tabs)) + "</div>"
    panes = "".join(f"<div class='pane {'on' if i == 0 else ''}' data-k='{k}'>{b}</div>" for i, (k, _, b) in enumerate(tabs))
    return f"<details class='card' {'open' if True else ''}>{head}<div class='body'>{bar}{panes}</div></details>"


def html_report(res: dict, path: Path) -> None:
    m = res["meta"]
    summ = ["<div class='wrap'><table><tr><th>Hora</th><th>Partido</th><th>F1</th><th>F2 ganador</th><th>F2 handicap</th><th>F2 total</th><th>F3 seguro (G / H / T)</th></tr>"]
    for g in res["games"]:
        p1, p2, p3 = g["phase1"], g["phase2"], g["phase3"]
        summ.append(f"<tr><td>{_e(g['time_es'])}</td><td>{_e(g['away_abbr'])} @ {_e(g['home_abbr'])}</td><td>{_e(p1['winner'])} · {_e(p1['fair_spread_text'])} · {_e(p1['ou_pick'])} {p1['proj_total']:.0f}</td>"
                    f"<td>{_e(pk(p2['winner'], False))}</td><td>{_e(pk(p2['spread'], False))}</td><td>{_e(pk(p2['total'], False))}</td>"
                    f"<td>{_e(pk(p3['winner'], False))}<br>{_e(pk(p3['spread'], False))}<br>{_e(pk(p3['total'], False))}</td></tr>")
    summ.append("</table></div>")
    best = ["<h3>Mejores selecciones de valor de la jornada</h3><div class='wrap'><table><tr><th>#</th><th>Tipo</th><th>Partido</th><th>Seleccion</th><th>Cuota</th><th>P modelo</th><th>EV</th><th>Nota</th></tr>"]
    for i, x in enumerate(res.get("best", []), 1):
        best.append(f"<tr><td>{i}</td><td>{_e(x['kind'])}</td><td>{_e(x['game'])}</td><td><b>{_e(x['selection'])}</b>{'' if x.get('positive') else ' <span class=warn>(EV&lt;0)</span>'}</td>"
                    f"<td>{x['odds']:.2f} <span class='mut'>[{_e(x['book'])}]</span></td><td>{pct(x['p_model'])}</td><td class='{'pos' if x['ev'] > 0 else 'neg'}'>{ev(x['ev'])}</td><td class='mut'>{_e(x['note'])}</td></tr>")
    best.append("</table></div>")
    summ += best
    doc = (f"<!doctype html><html lang='es'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
           f"<title>Quiniela NBA {m['jornada']}</title><style>{CSS}</style></head><body>"
           + ("<div class='demo'>MODO DEMO: datos sinteticos, no usar para apostar.</div>" if m.get("demo") else "")
           + f"<header><h1>Quiniela NBA · Jornada {m['jornada']}</h1><div class='sub'>Ventana {m['window_start']} → {m['window_end']} (Europe/Madrid) · {m['n_games']} partidos"
             f" · Fase 1 calculada sin ver cuotas · * = casa no preferida · Juego responsable (+18)</div>"
             f"<div class='bar'><input id='q' placeholder='Filtrar jugador...'><select id='mo'><option value='0'>Todos los minutos</option><option value='20'>&ge; 20 min</option><option value='28'>&ge; 28 min</option></select>"
             f"<button id='ex'>Abrir todo</button><button id='co'>Cerrar todo</button></div></header><main>"
           + "<div class='card'><div class='body'><h3>Resumen</h3>" + "".join(summ) + "</div></div>"
           + "".join(_game_html(g) for g in res["games"]) + f"</main><script>{JS}</script></body></html>")
    path.write_text(doc, encoding="utf-8")
