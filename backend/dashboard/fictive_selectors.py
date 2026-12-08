"""Indicateurs du groupe C en DONNEES FICTIVES (decision du proprietaire, 28/11/2026).

TRS, micro-arrets, temperatures des sechoirs, energie et eau, ordres de fabrication, livraisons a l'heure,
maintenance preventive, couts et prevision de fin de saison : Tracalys ne mesure pas encore ces donnees (pas de
capteurs, pas d'OF, pas de couts saisis). Ces tuiles montrent a quoi ressembleront les indicateurs, avec :
- les vrais noms de l'entreprise (sechoirs, produits, clients), pour que l'ecran parle au client ;
- des chiffres INVENTES, tires d'un generateur pseudo-aleatoire a graine fixe : les memes a chaque affichage ;
- le drapeau `fictive` et une source qui commence par « Données fictives », affiches comme un badge par l'ecran.

Regles : cachees tant que l'Admin ne les active pas (DashboardOption « fictive »), jamais dans le rapport du mois
ni dans l'export CSV, pas de comparaison avec la periode d'avant, jamais lues par les alertes.
"""

import datetime
import random
from decimal import Decimal

from catalog.models import Article, Partner
from dashboard import charts
from dashboard.indicators import BAD, INFO, OK, WARN
from dashboard.models import DashboardOption
from production.models import Equipment

PREFIX = "fx_"
SOURCE = ("Données fictives, pour montrer l'indicateur. Les noms (séchoirs, produits, clients) sont les vôtres, les "
          "chiffres sont inventés et ne décrivent pas votre activité. ")


def is_fictive(code):
    return code.startswith(PREFIX)


def enabled():
    return DashboardOption.objects.filter(code=DashboardOption.Code.FICTIVE, enabled=True).exists()


class _Gen:
    """Tirages stables : la graine combine l'entreprise, la tuile et ce qu'on tire (nom, periode)."""

    def __init__(self, ctx, code):
        self.base = f"{ctx.user.tenant_id}:{code}"

    def rng(self, *parts):
        return random.Random(":".join([self.base, *map(str, parts)]))

    def num(self, low, high, *parts, places=1):
        return round(self.rng(*parts).uniform(low, high), places)

    def int(self, low, high, *parts):
        return self.rng(*parts).randint(low, high)


def _dryers(ctx):
    found = Equipment.objects.filter(equipment_type=Equipment.Type.SECHOIR, is_active=True)
    if ctx.site_id:
        found = found.filter(site_id=ctx.site_id)
    names = [f"{e.code} {e.name}" for e in found.order_by("code")[:6]]
    return names or ["Séchoir A (exemple)", "Séchoir B (exemple)"]


def _products():
    names = list(Article.objects.filter(is_active=True, article_type__in=[Article.Type.SEMI_FINI, Article.Type.FINI])
                 .order_by("name").values_list("name", flat=True)[:5])
    return names or ["Produit séché A (exemple)", "Produit séché B (exemple)"]


def _customers():
    names = list(Partner.objects.filter(is_customer=True).order_by("name").values_list("name", flat=True)[:5])
    return names or ["Client A (exemple)", "Client B (exemple)"]


def _fictive(tile, source):
    tile["fictive"] = True
    tile["no_compare"] = True
    tile["source"] = SOURCE + source
    return tile


def _around(ctx, gen, name, base, spread):
    """Courbe d'un equipement : une valeur par periode autour de `base`. Renvoie (points, moyenne des points), pour
    que le tableau et la tuile disent la meme chose que la courbe."""
    points = {key: round(base + gen.num(-spread, spread, name, key, places=2), 1) for key in ctx.buckets}
    mean = round(sum(points.values()) / len(points), 1)
    return {key: [Decimal(str(v))] for key, v in points.items()}, mean


def _level(value, good, bad, higher_is_better=True):
    if higher_is_better:
        return OK if value >= good else WARN if value >= bad else BAD
    return OK if value <= good else WARN if value <= bad else BAD


# Tuiles ------------------------------------------------------------------------------------------------------------

def tile_oee(ctx):
    from dashboard.selectors import _fmt, _table

    gen, dryers = _Gen(ctx, "fx_oee"), _dryers(ctx)
    rows, values, series, parts = [], [], {}, []
    for name in dryers:
        series[name], oee = _around(ctx, gen, name, gen.num(48, 70, name, "trs"), 8)
        # TRS = disponibilite x performance x qualite : la performance se deduit des deux autres.
        a, q = gen.num(82, 95, name, "a"), gen.num(93, 99.5, name, "q")
        p = round(oee * 10000 / (a * q), 1)
        values.append(oee)
        parts.append((a, p, q))
        rows.append([name, _fmt(a, "%"), _fmt(p, "%"), _fmt(q, "%"), _fmt(oee, "%")])
    value = round(sum(values) / len(values), 1)
    # Cascade des pertes : 100 % du temps d'ouverture, puis ce que chaque facteur fait perdre (moyenne des sechoirs).
    a, p, q = (sum(x[k] for x in parts) / len(parts) for k in range(3))
    # Fin de cascade = TRS de la tuile : la qualite moyenne fixe le palier avant elle (moyenne de produits).
    after_a, after_p = a, value * 100 / q
    waterfall = {"kind": "waterfall", "unit": "%", "title": "Du temps d'ouverture au TRS : ce que chaque perte enlève",
                 "steps": [
                     {"code": "open", "label": "Temps d'ouverture", "value": 100, "total": True, "estimate": False,
                      "note": "Base 100 %"},
                     {"code": "availability", "label": "Pertes de disponibilité", "value": round(after_a - 100, 1),
                      "total": False, "estimate": False, "note": "Arrêts (pannes, réglages)"},
                     {"code": "performance", "label": "Pertes de performance", "value": round(after_p - after_a, 1),
                      "total": False, "estimate": False, "note": "Cadence sous la cadence théorique"},
                     {"code": "quality", "label": "Pertes de qualité", "value": round(value - after_p, 1),
                      "total": False, "estimate": False, "note": "Kilos non conformes"},
                     {"code": "oee", "label": "TRS", "value": value, "total": True, "estimate": False,
                      "note": "Disponibilité × performance × qualité"},
                 ]}
    return _fictive(ctx.tile(
        "fx_oee", "TRS des séchoirs", value=value, unit="%", status=_level(value, 65, 50),
        subtitle="Disponibilité × performance × qualité, moyenne des séchoirs",
        detail=[
            waterfall,
            charts.fold(ctx.line("TRS par séchoir", "%", series, kind="avg")),
            _table("TRS par séchoir", ["Séchoir", "Disponibilité", "Performance", "Qualité", "TRS"], rows),
        ],
    ), "Calcul prévu : temps de marche, cadence théorique et kilos conformes, par séchoir.")


MICRO_CAUSES = ["Porte ouverte pour contrôle", "Attente d'opérateur", "Réglage de la température",
                "Chargement des claies", "Coupure électrique brève"]


def tile_micro_stops(ctx):
    from dashboard.selectors import _bars, _table

    gen, dryers = _Gen(ctx, "fx_micro_stops"), _dryers(ctx)
    counts = {name: gen.int(3, 25, name, ctx.days) * max(1, ctx.days // 30) for name in dryers}
    causes = [[cause, gen.int(2, 30, cause, ctx.days), f"{gen.int(1, 4, cause, 'min')} min"] for cause in MICRO_CAUSES]
    causes.sort(key=lambda r: -r[1])
    total = sum(counts.values())
    return _fictive(ctx.tile(
        "fx_micro_stops", "Micro-arrêts", value=total, unit="micro-arrêts", status=INFO,
        subtitle="Arrêts de moins de 5 minutes, souvent non déclarés",
        detail=[
            _bars("Micro-arrêts par séchoir", "micro-arrêts", [{"label": n, "value": v} for n, v in counts.items()]),
            _table("Causes les plus fréquentes", ["Cause", "Nombre", "Durée moyenne"], causes),
        ],
    ), "Mesure prévue : capteur de marche sur chaque séchoir (phase 3).")


def tile_process(ctx):
    from dashboard.selectors import _fmt, _table

    gen, dryers = _Gen(ctx, "fx_process"), _dryers(ctx)
    rows, inside, series = [], [], {}
    for name in dryers:
        series[name], mean = _around(ctx, gen, name, gen.num(59, 65, name, "t"), 2.5)
        share = gen.num(85, 99, name, "in")
        inside.append(share)
        rows.append([name, _fmt(mean, "°C"), _fmt(mean - gen.num(3, 6, name, "lo"), "°C"),
                     _fmt(mean + gen.num(3, 7, name, "hi"), "°C"), _fmt(gen.num(12, 25, name, "rh"), "%"),
                     _fmt(share, "%")])
    value = round(sum(inside) / len(inside), 1)
    return _fictive(ctx.tile(
        "fx_process", "Température des séchoirs", value=value, unit="%", value_label="du temps dans la plage",
        status=_level(value, 95, 90), subtitle="Plage visée 55 à 70 °C",
        detail=[
            ctx.line("Température moyenne par séchoir", "°C", series, kind="avg"),
            _table("Température et humidité de l'air", ["Séchoir", "Moyenne", "Minimum", "Maximum",
                                                        "Humidité de l'air", "Temps dans la plage"], rows),
        ],
    ), "Mesure prévue : sondes de température et d'humidité reliées à Tracalys (phase 3).")


def tile_energy(ctx):
    from dashboard.selectors import _fmt, _table

    gen, dryers = _Gen(ctx, "fx_energy"), _dryers(ctx)
    rows, per_kg, series = [], [], {}
    for name in dryers:
        series[name], kwh = _around(ctx, gen, name, gen.num(3.0, 5.5, name, "kwh"), 0.6)
        per_kg.append(kwh)
        rows.append([name, _fmt(kwh, "kWh/kg"), _fmt(gen.num(1.5, 4.0, name, "gaz"), "kg de gaz/100 kg"),
                     _fmt(gen.num(3, 9, name, "eau"), "L/kg")])
    value = round(sum(per_kg) / len(per_kg), 1)
    return _fictive(ctx.tile(
        "fx_energy", "Énergie et eau", value=value, unit="kWh/kg", value_label="par kilo séché",
        status=_level(value, 4, 5, higher_is_better=False), subtitle="Électricité, gaz et eau rapportés aux kilos séchés",
        detail=[
            ctx.line("Électricité par kilo séché", "kWh/kg", series, kind="avg"),
            _table("Consommation par séchoir", ["Séchoir", "Électricité", "Gaz", "Eau de lavage"], rows),
        ],
    ), "Mesure prévue : relevés de compteurs saisis ou compteurs connectés.")


ORDER_STATES = [("Terminé à l'heure", OK), ("Terminé en retard", WARN), ("En cours", None), ("Planifié", None),
                ("En retard", BAD)]


def tile_orders(ctx):
    from dashboard.selectors import _cell, _day, _fmt, _table

    gen, products = _Gen(ctx, "fx_orders"), _products()
    rows, late, open_orders = [], 0, 0
    for i in range(8):
        rng = gen.rng("of", i)
        product = products[i % len(products)]
        state, status = ORDER_STATES[rng.choice([0, 0, 0, 1, 2, 2, 3, 4])]
        late += status == BAD
        open_orders += not state.startswith("Terminé")
        planned = rng.randrange(200, 1500, 50)
        done = planned if state.startswith("Terminé") else 0 if state == "Planifié" else rng.randrange(0, planned, 50)
        # Date coherente avec l'etat : un OF en retard ou termine en retard etait du avant aujourd'hui.
        days = {"En retard": (-6, -1), "Terminé en retard": (-12, -2), "Planifié": (2, 12), "En cours": (0, 6)}
        due = ctx.today + datetime.timedelta(days=rng.randint(*days.get(state, (-10, 3))))
        rows.append([f"OF-{ctx.today.year}-{i + 101:03d}", product, _fmt(planned, "kg"), _fmt(done, "kg"),
                     _day(due), _cell(state, status)])
    return _fictive(ctx.tile(
        "fx_orders", "Ordres de fabrication", value=open_orders, unit="OF", value_label="ouverts",
        status=BAD if late else OK, scope="now", subtitle=f"{late} en retard" if late else "Aucun en retard",
        detail=[_table("Ordres de fabrication", ["OF", "Produit", "Prévu", "Réalisé", "Pour le", "État"], rows)],
    ), "Prévu : planification des ordres de fabrication dans Tracalys.")


def tile_otif(ctx):
    from dashboard.selectors import _fmt, _table

    gen, customers = _Gen(ctx, "fx_otif"), _customers()
    rows, shares = [], []
    for name in customers:
        count = gen.int(2, 12, name, ctx.days)
        on_time, full = gen.num(75, 100, name, "t"), gen.num(85, 100, name, "f")
        both = round(min(on_time, full) - gen.num(0, 5, name, "b"), 1)
        shares.append(both)
        rows.append([name, str(count), _fmt(on_time, "%"), _fmt(full, "%"), _fmt(max(both, 0), "%")])
    value = round(sum(shares) / len(shares), 1)
    return _fictive(ctx.tile(
        "fx_otif", "Livraisons à l'heure et complètes", value=value, unit="%", status=_level(value, 95, 85),
        subtitle="Commandes livrées à la date promise et en quantité complète",
        detail=[_table("Par client", ["Client", "Commandes", "À l'heure", "Complètes", "À l'heure et complètes"],
                       rows)],
    ), "Prévu : commandes clients avec date promise, comparées aux expéditions.")


MAINTENANCE_TASKS = ["Nettoyage des résistances", "Contrôle des ventilateurs", "Étalonnage de la sonde",
                     "Graissage des chariots", "Contrôle des joints de porte"]


def tile_maintenance(ctx):
    from dashboard.selectors import _cell, _day, _table

    gen, dryers = _Gen(ctx, "fx_maintenance"), _dryers(ctx)
    rows, late, total = [], 0, 0
    for name in dryers:
        for task in MAINTENANCE_TASKS[:3]:
            rng = gen.rng(name, task)
            total += 1
            due = ctx.today + datetime.timedelta(days=rng.randint(-6, 25))
            overdue = due < ctx.today
            late += overdue
            rows.append([name, task, _day(due), _cell("En retard", BAD) if overdue else "À faire"])
    rows.sort(key=lambda r: datetime.datetime.strptime(r[2], "%d/%m/%Y"))
    value = round((total - late) * 100 / total, 1)
    return _fictive(ctx.tile(
        "fx_maintenance", "Maintenance préventive", value=value, unit="%", value_label="du plan à jour",
        status=_level(value, 90, 75), scope="now", subtitle=f"{late} intervention(s) en retard",
        detail=[_table("Prochaines interventions", ["Équipement", "Intervention", "Pour le", "État"], rows)],
    ), "Prévu : plan de maintenance par équipement, avec ses fréquences.")


def tile_costs(ctx):
    from dashboard.selectors import _fmt, _table

    gen, products = _Gen(ctx, "fx_costs"), _products()
    rows, totals = [], []
    for name in products:
        parts = [gen.int(1500, 4500, name, "mat"), gen.int(300, 900, name, "nrj"), gen.int(400, 1200, name, "mo"),
                 gen.int(100, 400, name, "emb")]
        totals.append(sum(parts))
        rows.append([name, *[_fmt(p, "FCFA") for p in parts], _fmt(sum(parts), "FCFA")])
    value = round(sum(totals) / len(totals))
    return _fictive(ctx.tile(
        "fx_costs", "Coût de revient", value=value, unit="FCFA/kg", status=INFO,
        subtitle="Moyenne des produits, par kilo séché",
        detail=[_table("Coût par kilo séché", ["Produit", "Matière", "Énergie", "Main d'œuvre", "Emballage",
                                                "Total"], rows)],
    ), "Prévu : prix d'achat de la matière, énergie, heures et emballages rattachés aux lots.")


def tile_forecast(ctx):
    from dashboard.selectors import _fmt, _table

    gen, products = _Gen(ctx, "fx_forecast"), _products()
    rows, total = [], 0
    for name in products:
        done = gen.int(2, 30, name, "done") * 1000
        left = gen.int(1, 20, name, "left") * 1000
        total += done + left
        rows.append([name, _fmt(done, "kg"), _fmt(left, "kg"), _fmt(done + left, "kg"),
                     _fmt(gen.int(70, 110, name, "obj"), "%")])
    return _fictive(ctx.tile(
        "fx_forecast", "Prévision de fin de saison", value=total, unit="kg", value_label="séchés à la fin de saison",
        status=INFO, scope="now", subtitle="Kilos déjà séchés plus la tendance des dernières semaines",
        detail=[_table("Par produit", ["Produit", "Déjà séché", "Reste prévu", "Total prévu", "Part de l'objectif"],
                       rows)],
    ), "Prévu : tendance des déclarations de séchage, calendrier de saison et objectifs.")


TILES = {
    "fx_oee": tile_oee, "fx_micro_stops": tile_micro_stops, "fx_process": tile_process, "fx_energy": tile_energy,
    "fx_orders": tile_orders, "fx_otif": tile_otif, "fx_maintenance": tile_maintenance, "fx_costs": tile_costs,
    "fx_forecast": tile_forecast,
}
