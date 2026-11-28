"""Tuiles des postes : comparaison des postes et derniere passation.

Le poste d'une declaration ou d'un arret est celui choisi a la saisie (ou deduit de l'heure de debut). Tuiles
affichees seulement quand l'entreprise a active au moins un poste.
"""

from collections import OrderedDict, defaultdict
from decimal import Decimal

from dashboard.indicators import INFO, OK, WARN
from production import selectors as production_selectors
from production.models import ProductionRun


def tile_shifts(ctx):
    from dashboard.selectors import _bars, _fmt, _kg, _num, _table

    source = ("Déclarations d'étape et arrêts de ligne de la période, hors annulations, rangés par poste (choisi à "
              "la saisie, ou celui dont les heures contiennent le début). Kilos séchés : étape Séchage. Rendement : "
              "kilos séchés divisés par la matière consommée, produit par produit (les produits ne se comparent "
              "pas entre eux).")
    active = production_selectors.active_shifts()
    labels = production_selectors.shift_labels()
    stat = OrderedDict((r["code"], defaultdict(Decimal)) for r in active)
    # Rendement par poste ET par produit : melanger mangue (environ 15 %) et coco (environ 50 %) dans une moyenne
    # ferait gagner le poste qui seche le plus de coco, pas le meilleur poste.
    per_product = defaultdict(lambda: defaultdict(Decimal))
    for run in ctx.runs:
        row = stat.setdefault(run.shift_code, defaultdict(Decimal))
        row["runs"] += 1
        if run.step == ProductionRun.Step.SECHAGE and _kg(run.output_lot):
            row["dried"] += run.output_quantity
            cell = per_product[(run.output_lot.article.name, run.shift_code)]
            cell["dried"] += run.output_quantity
            cell["input"] += run.input_quantity
    stops = [production_selectors.decorate_stop(s, now=ctx.now, start=ctx.start, end=ctx.now)
             for s in production_selectors.line_stops(start=ctx.start, end=ctx.now, include_cancelled=False,
                                                      site_id=ctx.site_id)]
    for stop in stops:
        row = stat.setdefault(stop.shift_code, defaultdict(Decimal))
        row["stops"] += 1
        if not stop.planned:
            row["unplanned"] += stop.duration_hours
    if not ctx.runs and not stops:
        return ctx.tile("shifts", "Postes", unit="postes", empty=True, source=source)

    def name(code):
        return labels.get(code, code) if code else "Sans poste"

    order = {code: i for i, code in enumerate(stat)}
    rows = [[name(code), int(st["runs"]), _fmt(st["dried"], "kg"), _fmt(st["unplanned"], "h"), int(st["stops"])]
            for code, st in stat.items()]
    yields = [[product, name(code), _fmt(cell["dried"], "kg"),
               _fmt(cell["dried"] * 100 / cell["input"], "%") if cell["input"] else "Non calculable"]
              for (product, code), cell in sorted(per_product.items(), key=lambda kv: (kv[0][0], order.get(kv[0][1], 99)))]
    tile = ctx.tile(
        "shifts", "Postes", value=len(active), unit="postes", value_label="actifs", status=INFO, source=source,
        subtitle=", ".join(f"{name(c).split(' (')[0]} : {_fmt(st['dried'], 'kg')} séchés" for c, st in stat.items()),
        detail=[
            _bars("Kilos séchés par poste (tous produits)", "kg",
                  [{"label": name(c), "value": _num(st["dried"])} for c, st in stat.items()]),
            _table("Comparaison des postes", ["Poste", "Déclarations", "Kilos séchés", "Arrêts non planifiés",
                                              "Arrêts"], rows),
            _table("Rendement du séchage par produit et par poste", ["Produit", "Poste", "Kilos séchés",
                                                                     "Rendement"], yields),
        ],
    )
    # La valeur (nombre de postes actifs) n'a pas d'historique : pas de comparaison avec la periode d'avant.
    tile["no_compare"] = True
    return tile


def tile_handover(ctx):
    from dashboard.selectors import _table, _when

    source = "Passations de poste (écran Passation) : points de l'équipe sortante et résumé figé du poste."
    last = production_selectors.handovers(site_id=ctx.site_id, limit=1)
    last = last[0] if last else None
    link = {"href": "/passation", "label": "Ouvrir les passations"}
    if last is None:
        return ctx.tile("handover", "Passation de poste", empty=True, scope="now", source=source, link=link,
                        subtitle="Aucune passation écrite")
    author = last.user.get_full_name() or last.user.username if last.user else "inconnu"
    ack = getattr(last, "ack", None)
    if ack is None:
        status = WARN
        subtitle = f"{last.shift_label} : à lire. Écrite par {author} le {_when(last.created_at)}"
    else:
        reader = ack.user.get_full_name() or ack.user.username if ack.user else "inconnu"
        status = OK
        subtitle = f"{last.shift_label} : lue par {reader} le {_when(ack.created_at)}"
    summary = last.summary or {}
    facts = [
        ["Déclarations d'étape", str(summary.get("runs", {}).get("count", 0))],
        ["Arrêts pendant le poste", str(summary.get("stops", {}).get("count", 0))],
        ["Arrêts encore en cours", str(len(summary.get("ongoing_stops", [])))],
        ["Lots bloqués", str(summary.get("blocked_lots", {}).get("count", 0))],
        ["Actions ouvertes", str(summary.get("open_actions", {}).get("count", 0))],
    ]
    return ctx.tile(
        "handover", "Passation de poste", value=len(last.points), unit="points", status=status, scope="now",
        source=source, subtitle=subtitle, link=link,
        detail=[
            _table("Points de l'équipe sortante", ["Point"], [[p["label"]] for p in last.points]),
            _table("Résumé du poste", ["Élément", "Nombre"], facts),
        ],
    )


def has_active_shifts():
    return bool(production_selectors.active_shifts())
