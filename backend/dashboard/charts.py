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

