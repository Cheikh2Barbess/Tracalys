"""Stocks avances : seuils minimum, securite et maximum par article, et respect du FEFO (premier perime, premier
sorti). Lectures seules, la RLS filtre par entreprise.

- Stock = lots disponibles, avec du stock, dont la date limite n'est pas depassee (un lot bloque ou perime ne sert
  ni en production ni chez un client).
- Jours de couverture = stock divise par les sorties moyennes par jour (consommations et expeditions non annulees)
  des 30 derniers jours.
- Seuils : ceux de l'entreprise (site vide) quand le tableau de bord montre toute l'entreprise, ceux du site quand
  un site est choisi. Les seuils de l'entreprise ne s'appliquent pas au stock d'un seul site (ils ne sont pas faits
  pour la meme quantite).
"""

import datetime
from collections import defaultdict
from decimal import Decimal

from django.db.models import Q
from django.utils import timezone

from catalog.models import Article
from dashboard import charts
from dashboard.indicators import BAD, INFO, OK, WARN, worst
from dashboard.models import StockLevel
from dashboard.product_selectors import _fmt
from lots import selectors as lot_selectors
from lots.models import FefoDeviation, Lot, Movement

COVER_WINDOW_DAYS = 30
EXIT_TYPES = (Movement.Type.CONSOMMATION, Movement.Type.EXPEDITION)
UNITS = {"kg": "kg", "l": "L", "unite": "unités"}


def _unit(article):
    return UNITS.get(article.base_unit, article.base_unit)


def usable_stock(site_id=None, today=None):
    """Article (id) vers stock utilisable (unite de base)."""
    today = today or timezone.localdate()
    lots = lot_selectors.lots(status=Lot.Status.DISPONIBLE).filter(balance__gt=0).filter(
        Q(expiry_date__isnull=True) | Q(expiry_date__gte=today))
    if site_id:
        lots = lots.filter(site_id=site_id)
    stock = defaultdict(Decimal)
    for article_id, balance in lots.values_list("article_id", "balance"):
        stock[article_id] += balance
    return stock


def daily_exits(site_id=None, now=None):
    """Article (id) vers sorties moyennes par jour sur les 30 derniers jours."""
    now = now or timezone.now()
    exits = Movement.objects.filter(movement_type__in=EXIT_TYPES, occurred_at__gte=now - datetime.timedelta(
        days=COVER_WINDOW_DAYS), occurred_at__lte=now, reversed_by__isnull=True)
    if site_id:
        exits = exits.filter(lot__site_id=site_id)
    used = defaultdict(Decimal)
    for article_id, quantity in exits.values_list("lot__article_id", "quantity"):
        used[article_id] -= quantity
    return {k: v / COVER_WINDOW_DAYS for k, v in used.items() if v > 0}


def levels(site_id=None):
    """Article (id) vers seuils de ce perimetre (site vide = entreprise)."""
    rows = StockLevel.objects.filter(site_id=site_id) if site_id else StockLevel.objects.filter(site__isnull=True)
    return {r.article_id: r for r in rows}


def level_status(stock, level):
    """(statut, explication) d'un stock face a ses seuils. Rouge sous le minimum, jaune sous la securite ou au-dessus
    du maximum, vert sinon."""
    if level.minimum is not None and stock < level.minimum:
        return BAD, "Sous le minimum"
    if level.safety is not None and stock < level.safety:
        return WARN, "Sous le stock de sécurité"
    if level.maximum is not None and stock > level.maximum:
        return WARN, "Surstock"
    return OK, "Dans les seuils"


def level_bullet(name, stock, level, status, unit):
    """Bullet d'un article : la barre = stock utilisable, le fond = zones des seuils de l'Admin
    (rouge sous le minimum, jaune sous la securite, vert jusqu'au maximum, jaune au-dela)."""
    bounds = [v for v in (level.minimum, level.safety, level.maximum, stock) if v is not None]
    top = float(max(bounds)) * 1.15 if bounds and max(bounds) else 1
    zones, start = [], 0.0
    for bound, st in ((level.minimum, BAD), (level.safety, WARN), (level.maximum, OK)):
        if bound is not None and float(bound) > start:
            zones.append({"from": start, "to": float(bound), "status": st})
            start = float(bound)
    zones.append({"from": start, "to": top, "status": WARN if level.maximum is not None else OK})
    marks = [{"label": lab, "value": v} for lab, v in (("Minimum", level.minimum), ("Sécurité", level.safety),
                                                      ("Maximum", level.maximum)) if v is not None]
    return charts.bullet_item(f"{name} ({unit})", stock, status=status, zones=zones, marks=marks, top=top)


def cover_days(stock, daily):
    return stock / daily if daily else None


def level_rows(site_id=None):
    """Ecran des seuils : chaque article actif avec son stock, ses sorties par jour et ses seuils."""
    stock, daily, found = usable_stock(site_id), daily_exits(site_id), levels(site_id)
    rows = []
    for a in Article.objects.filter(is_active=True).order_by("article_type", "code"):
        level = found.get(a.id)
        days = cover_days(stock[a.id], daily.get(a.id))
        status, label = level_status(stock[a.id], level) if level else (None, "")
        rows.append({
            "id": a.id, "code": a.code, "name": a.name, "article_type": a.article_type, "unit": a.base_unit,
            "stock": stock[a.id], "daily_exits": daily.get(a.id),
            "cover_days": round(days, 1) if days is not None else None,
            "minimum": level.minimum if level else None, "safety": level.safety if level else None,
            "maximum": level.maximum if level else None, "status": status, "status_label": label,
        })
    return rows


# Tuiles ---------------------------------------------------------------------------------------------------------------

def _cell(text, status):
    return {"text": text, "status": status}


def _table(title, columns, rows):
    return {"kind": "table", "title": title, "columns": columns, "rows": rows}


def tile_stock_levels(ctx):
    scope = "du site" if ctx.site_id else "de l'entreprise"
    source = (f"Stock utilisable (lots disponibles, non périmés) face aux seuils {scope} réglés par l'Admin. "
              f"Couverture : sorties moyennes par jour des {COVER_WINDOW_DAYS} derniers jours (consommations et "
              "expéditions).")
    found = {k: v for k, v in levels(ctx.site_id).items() if ctx.keeps(k)}
    title = "Niveaux de stock"
    if not found:
        return ctx.tile("stock_levels", title, unit="articles", empty=True, scope="now", source=source,
                        subtitle="Aucun seuil de stock réglé", link={"href": "/dashboard/stocks",
                                                                    "label": "Régler les seuils"})
    stock, daily = usable_stock(ctx.site_id, ctx.today), daily_exits(ctx.site_id, ctx.now)
    articles = {a.id: a for a in Article.objects.filter(pk__in=found)}
    rated = []
    for article_id, level in found.items():
        a = articles[article_id]
        status, label = level_status(stock[article_id], level)
        days = cover_days(stock[article_id], daily.get(article_id))
        rated.append((status, a, level, label, days))
    order = {BAD: 0, WARN: 1, OK: 2, INFO: 3}
    rated.sort(key=lambda r: (order[r[0]], r[1].name))
    out = [r for r in rated if r[0] != OK]
    unit = lambda a, v: _fmt(v, _unit(a)) if v is not None else "Aucun"  # noqa: E731
    rows = [[a.name, _fmt(stock[a.id], _unit(a)), unit(a, level.minimum), unit(a, level.safety),
             unit(a, level.maximum),
             f"{_fmt(days)} jours" if days is not None else "Pas de sortie sur 30 jours", _cell(label, status)]
            for status, a, level, label, days in rated]
    below = sum(1 for r in rated if r[0] == BAD)
    over = sum(1 for r in rated if r[3] == "Surstock")
    subtitle = (f"{len(rated)} article(s) suivi(s) : {below} sous le minimum, "
                f"{len(out) - below - over} sous le stock de sécurité, {over} en surstock") if out else (
        f"{len(rated)} article(s) suivi(s), tous dans leurs seuils")
    return ctx.tile(
        "stock_levels", title, value=len(out), unit="articles", value_label="hors seuils",
        status=worst([r[0] for r in rated]), scope="now", source=source, subtitle=subtitle,
        link={"href": "/dashboard/stocks", "label": "Régler les seuils"},
        detail=[charts.bullet("Stock utilisable face aux seuils, par article", "",
                              [level_bullet(a.name, stock[a.id], level, status, _unit(a))
                               for status, a, level, label, days in rated]),
                _table("Stock par article", ["Article", "Stock utilisable", "Minimum", "Sécurité", "Maximum",
                                              "Couverture", "État"], rows)],
    )


def tile_fefo(ctx):
    source = ("Consommations et expéditions de la période (non annulées) sur des lots datés. Écart : un lot du même "
              "article, au même site, disponible et non périmé, expirait plus tôt au moment de la saisie.")
    threshold = ctx.threshold("fefo_respect_pct")
    exits = (Movement.objects.filter(movement_type__in=EXIT_TYPES, occurred_at__gte=ctx.start,
                                     occurred_at__lte=ctx.now, reversed_by__isnull=True,
                                     lot__expiry_date__isnull=False)
             .select_related("lot__article"))
    if ctx.site_id:
        exits = exits.filter(lot__site_id=ctx.site_id)
    exits = ctx._by_product(exits, "lot__article_id")
    exits = list(exits)
    title = "Respect du FEFO"
    if not exits:
        return ctx.tile("fefo", title, unit="%", empty=True, source=source, threshold=threshold)
    deviations = {d.movement_id: d for d in FefoDeviation.objects.filter(movement__in=exits).select_related(
        "lot__article", "older_lot", "movement")}
    ok = len(exits) - len(deviations)
    pct = Decimal(ok) * 100 / len(exits)
    series = defaultdict(list)
    for m in exits:
        series[ctx.bucket(timezone.localtime(m.occurred_at).date())].append(
            Decimal("0") if m.id in deviations else Decimal("100"))
    types = dict(Movement.Type.choices)
    rows = [[timezone.localtime(d.movement.occurred_at).strftime("%d/%m/%Y %H:%M"),
             types.get(d.movement.movement_type, d.movement.movement_type), d.lot.article.name,
             f"{d.lot.code} (date {d.lot.expiry_date:%d/%m/%Y})",
             f"{d.older_lot.code} (date {d.older_lot.expiry_date:%d/%m/%Y})", f"{d.days_earlier} j",
             _fmt(-d.movement.quantity, _unit(d.lot.article))]
            for d in sorted(deviations.values(), key=lambda d: d.movement.occurred_at, reverse=True)[:50]]
    status = ctx.status("fefo_respect_pct", pct)
    detail = [charts.bullet("Sorties dans l'ordre FEFO face au seuil de l'entreprise", "%", [charts.bullet_item(
                  "FEFO respecté", pct, status=status, target=threshold["green"], target_label="Seuil vert",
                  zones=charts.threshold_zones(threshold, 100), top=100)]),
              charts.fold(ctx.line("Sorties dans l'ordre FEFO", "%", {"FEFO respecté": series}, kind="avg"))]
    if rows:
        detail.append(_table("Écarts au FEFO", ["Date", "Sortie", "Article", "Lot pris", "Lot plus ancien disponible",
                                                "Avance", "Quantité"], rows))
    return ctx.tile(
        "fefo", title, value=float(round(pct, 1)), unit="%", value_label="des sorties sans écart",
        status=ctx.status("fefo_respect_pct", pct), threshold=threshold, source=source,
        subtitle=(f"{len(deviations)} écart(s) sur {len(exits)} sortie(s)" if deviations
                  else f"{len(exits)} sortie(s), toutes dans l'ordre FEFO"),
        detail=detail,
    )
