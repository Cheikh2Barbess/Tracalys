"""Graphiques « business » du tableau de bord : Pareto, bullet, boite a moustaches, courbe de Lorenz.

Fonctions pures : elles mettent en forme des valeurs deja lues en base (aucune lecture ici, aucune valeur
inventee). Les calculs (quartiles, cumul, indice de Gini) sont faits ici pour etre testes, le front ne fait
que dessiner.
"""

import math
import statistics

from .indicators import BAD, HIGHER, OK, WARN


def _f(v, digits=2):
    return None if v is None else round(float(v), digits)


def pareto(title, unit, bars):
    """Barres triees de la plus lourde a la plus legere, avec le cumul en % (ligne des 80 %)."""
    rows = sorted((b for b in bars if b.get("value")), key=lambda b: -float(b["value"]))
    total = sum(float(b["value"]) for b in rows)
    running = 0.0
    out = []
    for b in rows:
        running += float(b["value"])
        out.append({**b, "value": _f(b["value"]), "cumul_pct": _f(running * 100 / total, 1) if total else None})
    return {"kind": "pareto", "title": title, "unit": unit, "bars": out}


def threshold_zones(threshold, top):
    """Zones rouge, jaune, verte d'un seuil du tableau de bord, de 0 au haut de l'echelle."""
    green, red = float(threshold["green"]), float(threshold["red"])
    if threshold["direction"] == HIGHER:
        zones = [(0, red, BAD), (red, green, WARN), (green, top, OK)]
    else:
        zones = [(0, green, OK), (green, red, WARN), (red, top, BAD)]
    return [{"from": _f(a), "to": _f(min(b, top)), "status": s} for a, b, s in zones if min(b, top) > a]


def bullet_item(label, value, *, status=None, target=None, target_label="Cible", zones=None, marks=(), top=None,
                note=""):
    """Une ligne de bullet chart : la barre = le reel, le trait vertical = la cible, le fond = les zones."""
    values = [v for v in [value, target, *[m["value"] for m in marks], *[z["to"] for z in zones or []]]
              if v is not None]
    top = float(top) if top is not None else (max(float(v) for v in values) * 1.1 if values else 1)
    return {"label": label, "value": _f(value), "status": status, "target": _f(target), "target_label": target_label,
            "zones": zones or [], "marks": [{"label": m["label"], "value": _f(m["value"])} for m in marks],
            "max": _f(top or 1), "note": note}


def bullet(title, unit, items):
    return {"kind": "bullet", "title": title, "unit": unit, "items": items}


def box_stats(values):
    """Minimum, quartiles, mediane, maximum (methode inclusive) et valeurs isolees (regle de Tukey, 1,5 IQR)."""
    vals = sorted(float(v) for v in values if v is not None)
    if not vals:
        return None
    if len(vals) == 1:
        q1 = median = q3 = vals[0]
    else:
        q1, median, q3 = statistics.quantiles(vals, n=4, method="inclusive")
    iqr = q3 - q1
    low, high = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    inside = [v for v in vals if low <= v <= high]
    return {"n": len(vals), "min": _f(inside[0], 3), "q1": _f(q1, 3), "median": _f(median, 3), "q3": _f(q3, 3),
            "max": _f(inside[-1], 3), "mean": _f(sum(vals) / len(vals), 3),
            "outliers": [_f(v, 3) for v in vals if v < low or v > high]}


def boxplot(title, unit, groups, *, shared_scale=True):
    """groups : [{"label", "values", "low"?, "high"?}] ; low et high = limites de la specification."""
    out = []
    for g in groups:
        stats = box_stats(g["values"])
        if stats:
            out.append({"label": g["label"], **stats, "low": _f(g.get("low"), 3), "high": _f(g.get("high"), 3)})
    return {"kind": "boxplot", "title": title, "unit": unit, "groups": out, "shared_scale": shared_scale}


def lorenz(title, unit, items, *, who="producteurs"):
    """Courbe de Lorenz : part cumulee des kilos selon la part cumulee des fournisseurs (du plus petit au plus gros).

    Gini : 0 = tous livrent autant, proche de 1 = un seul livre presque tout. top20 : part des kilos livree par
    les 20 % plus gros (arrondi au fournisseur superieur).
    """
    vals = sorted(float(i["value"]) for i in items if i.get("value"))
    n, total = len(vals), sum(vals)
    if n < 2 or not total:
        return None
    points, running = [{"x": 0.0, "y": 0.0}], 0.0
    for k, v in enumerate(vals, start=1):
        running += v
        points.append({"x": _f(k * 100 / n, 1), "y": _f(running * 100 / total, 1)})
    # Aire sous la courbe par trapezes, Gini = 1 - 2 x aire (axes de 0 a 1).
    area = sum((points[k]["x"] - points[k - 1]["x"]) * (points[k]["y"] + points[k - 1]["y"]) / 2
               for k in range(1, len(points))) / 10000
    top_n = max(1, math.ceil(n * 0.2))
    top_share = sum(vals[-top_n:]) * 100 / total
    return {"kind": "lorenz", "title": title, "unit": unit, "points": points, "gini": _f(1 - 2 * area, 2),
            "count": n, "who": who, "top_count": top_n, "top_share": _f(top_share, 1)}


def fold(detail):
    """Courbe d'evolution gardee, mais repliee sous le graphique principal."""
    return {**detail, "fold": True}



def sankey(title, unit, links, *, note=""):
    """Diagramme de Sankey : links = [{"source", "target", "value"}] (noms de noeuds). Colonne de chaque noeud =
    plus long chemin depuis une source (un noeud sans entree est en colonne 0). Les liens nuls sont ignores."""
    links = [{**lk, "value": _f(lk["value"])} for lk in links if lk["value"] and float(lk["value"]) > 0]
    if not links:
        return None
    names = []
    for lk in links:
        for n in (lk["source"], lk["target"]):
            if n not in names:
                names.append(n)
    column = {n: 0 for n in names}
    # Relaxation simple (graphe sans cycle attendu) : au plus len(names) passes.
    for _ in range(len(names)):
        changed = False
        for lk in links:
            if column[lk["target"]] < column[lk["source"]] + 1:
                column[lk["target"]] = column[lk["source"]] + 1
                changed = True
        if not changed:
            break
    nodes = []
    for n in names:
        inflow = sum(lk["value"] for lk in links if lk["target"] == n)
        outflow = sum(lk["value"] for lk in links if lk["source"] == n)
        nodes.append({"name": n, "column": column[n], "in": _f(inflow), "out": _f(outflow),
                      "value": _f(max(inflow, outflow))})
    return {"kind": "sankey", "title": title, "unit": unit, "nodes": nodes, "links": links, "note": note}


def funnel(title, unit, stages, *, note=""):
    """Entonnoir : stages = [{"label", "value"}] dans l'ordre. Part de l'etape precedente et du depart."""
    out, first, prev = [], None, None
    for s in stages:
        v = float(s["value"] or 0)
        first = v if first is None else first
        out.append({"label": s["label"], "value": _f(v), "pct_first": _f(v * 100 / first, 1) if first else None,
                    "pct_prev": _f(v * 100 / prev, 1) if prev else None, "note": s.get("note", "")})
        prev = v
    return {"kind": "funnel", "title": title, "unit": unit, "stages": out, "note": note}


def vsm(title, steps, *, note=""):
    """Cartographie du flux de valeur : steps = [{"label", "process_h", "wait_h", "runs", "stock_kg", "status"}].
    Delai total = attentes + durees. Ratio de valeur ajoutee = durees / delai total (le temps ou le produit est
    transforme)."""
    process = sum(float(s["process_h"] or 0) for s in steps)
    wait = sum(float(s["wait_h"] or 0) for s in steps)
    lead = process + wait
    return {"kind": "vsm", "title": title, "note": note,
            "steps": [{**s, "process_h": _f(s["process_h"]), "wait_h": _f(s["wait_h"]),
                       "stock_kg": _f(s.get("stock_kg"))} for s in steps],
            "lead_h": _f(lead), "process_h": _f(process), "wait_h": _f(wait),
            "va_pct": _f(process * 100 / lead, 1) if lead else None}


def radar(title, unit, axes, series, *, note=""):
    """Radar : axes = noms des indicateurs (tous en %, 0 a 100), series = [{"name", "values": [.. ou None]}]."""
    series = [s for s in series if any(v is not None for v in s["values"])]
    if not series or len(axes) < 3:
        return None
    return {"kind": "radar", "title": title, "unit": unit, "axes": axes, "note": note,
            "series": [{"name": s["name"], "values": [_f(v, 1) for v in s["values"]]} for s in series]}
