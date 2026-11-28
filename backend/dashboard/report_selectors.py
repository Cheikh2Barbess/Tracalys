"""Rapport de periode (un mois) : les indicateurs du tableau de bord calcules pour ce mois seulement, avec leurs
tableaux, pour l'impression en PDF depuis le navigateur et l'export CSV.

Les courbes ne sont pas reprises : un rapport imprime se lit en tableaux. Chaque section garde sa source.
"""

import calendar
import csv
import datetime
import io
from decimal import Decimal

from django.utils import timezone
from rest_framework.exceptions import ValidationError

from dashboard import product_selectors
from dashboard import selectors as dashboard_selectors
from dashboard.indicators import STATUS_LABELS
from tenants.models import Tenant

MONTH_NAMES = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
               "novembre", "décembre"]
# Ordre du rapport. Une section n'apparait que si le role la voit au tableau de bord.
SECTIONS = ["received", "produced", "shipped", "yields", "qc", "reception_conformity", "line_stops", "mttr",
            "blocked", "suppliers", "data_quality"]


def parse_month(value):
    """« 2026-11 » vers le premier jour du mois. Vide : le mois en cours. Mois futur ou mal ecrit : refuse."""
    today = timezone.localdate()
    if not value:
        return today.replace(day=1)
    try:
        year, month = (int(p) for p in str(value).split("-"))
        first = datetime.date(year, month, 1)
    except (TypeError, ValueError):
        raise ValidationError({"month": ["Mois attendu au format AAAA-MM."]})
    if first > today.replace(day=1):
        raise ValidationError({"month": ["Ce mois n'a pas encore commencé."]})
    return first


def _context(user, first, site=None):
    """Contexte du tableau de bord borne au mois : du 1er a 0 h jusqu'a la fin du mois (ou maintenant)."""
    tz = timezone.get_current_timezone()
    last_day = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    start = datetime.datetime.combine(first, datetime.time.min, tzinfo=tz)
    end = min(datetime.datetime.combine(last_day, datetime.time.max, tzinfo=tz), timezone.now())
    days = max(1, (end - start).days + (1 if (end - start).seconds else 0))
    ctx = dashboard_selectors.Context(user=user, days=days, now=end, site=site)
    ctx.start = start
    ctx.buckets = ctx._buckets()
    return ctx, start, end


def _text(cell):
    if isinstance(cell, dict):
        return str(cell.get("text", ""))
    return "" if cell is None else str(cell)


def tables_of(details):
    """Tous les tableaux d'une tuile, y compris ceux des onglets, en texte."""
    found = []
    for d in details:
        if d.get("kind") == "table":
            found.append({"title": d["title"], "columns": d["columns"],
                          "rows": [[_text(c) for c in row] for row in d["rows"]]})
        elif d.get("kind") == "tabs":
            for tab in d["tabs"]:
                for t in tables_of(tab["details"]):
                    found.append({**t, "title": f"{tab['label']} : {t['title']}"})
    return found


def _targets_section(ctx, first, end):
    source = ("Cibles mensuelles (Tableau de bord, Cibles) comparées aux déclarations d'étape du mois qui produisent "
              "l'article, hors annulations. Mois en cours : cible à date.")
    data = product_selectors.Targets(timezone.localdate(), site_id=ctx.site_id)
    rows, real_total, target_total = [], Decimal("0"), Decimal("0")
    for a, article in sorted(data.articles.items(), key=lambda e: e[1].name):
        if data.monthly[a].get(first) is None:
            continue
        target = data.target(a, first, timezone.localdate(end))
        real = data.real(a, first, timezone.localdate(end))
        pct = real * 100 / target if target else None
        status = ctx.status("target_attainment_pct", pct)
        rows.append([article.name, product_selectors._fmt(target, article.base_unit),
                     product_selectors._fmt(real, article.base_unit),
                     product_selectors._fmt(real - target, article.base_unit),
                     f"{product_selectors._fmt(pct, '%')} ({STATUS_LABELS[status].lower()})" if pct is not None
                     else "Pas de cible"])
        real_total += real
        target_total += target or 0
    pct = real_total * 100 / target_total if target_total else None
    status = ctx.status("target_attainment_pct", pct) if pct is not None else "info"
    return {
        "code": "targets", "title": "Réel contre cible", "value": product_selectors._num(pct),
        "unit": "%", "value_label": "de la cible du mois" if pct is not None else "Aucune cible ce mois-ci",
        "status": status, "status_label": STATUS_LABELS[status], "subtitle": f"{len(rows)} produit(s) avec une cible",
        "source": source, "scope": "period",
        "tables": [{"title": "Par produit", "columns": ["Produit", "Cible", "Réel", "Écart", "Atteinte"],
                    "rows": rows}] if rows else [],
    }


def monthly_report(*, user, month=None, site=None):
    first = parse_month(month)
    ctx, start, end = _context(user, first, site)
    allowed = set(dashboard_selectors.ROLE_TILES.get(user.role, []))
    sections = []
    if "targets" in allowed:
        sections.append(_targets_section(ctx, first, end))
    for code in SECTIONS:
        if code not in allowed:
            continue
        tile = dashboard_selectors.TILES[code](ctx)
        sections.append({
            "code": code, "title": tile["title"], "value": tile["value"], "unit": tile["unit"],
            "value_label": tile["value_label"], "status": tile["status"], "status_label": tile["status_label"],
            "subtitle": tile["subtitle"], "source": tile["source"], "scope": tile["scope"], "empty": tile["empty"],
            "tables": tables_of(tile["detail"]),
        })
    tenant = Tenant.objects.filter(pk=user.tenant_id).values_list("name", flat=True).first()
    return {
        "month": first.strftime("%Y-%m"), "label": f"{MONTH_NAMES[first.month - 1]} {first.year}",
        "from": start, "to": end, "complete": end.date() >= first.replace(
            day=calendar.monthrange(first.year, first.month)[1]),
        "generated_at": timezone.now(), "generated_by": user.get_full_name() or user.username, "company": tenant,
        "site": dashboard_selectors.site_ref(site), "sites": dashboard_selectors.site_options(user),
        "site_locked": bool(user.site_id), "sections": sections,
    }


def tile_tables(*, user, code, days, site=None, filters=None):
    # Les tuiles fictives (groupe C) ne sortent jamais de l'ecran : pas d'export de chiffres inventes. Une tuile
    # masquee par un filtre ne s'exporte pas non plus.
    if code.startswith("fx_") or code not in dashboard_selectors.role_tiles(user, site, filters):
        raise ValidationError({"tile": ["Indicateur inconnu ou non visible pour votre rôle."]})
    if days not in dashboard_selectors.PERIODS:
        raise ValidationError({"days": [f"Période possible : {', '.join(map(str, dashboard_selectors.PERIODS))} jours."]})
    ctx = dashboard_selectors.Context(user=user, days=days, site=site, filters=filters)
    tile = dashboard_selectors.TILES[code](ctx)
    return [{"code": code, "title": tile["title"], "tables": tables_of(tile["detail"])}]


def to_csv(sections):
    """CSV pour Excel en francais : point-virgule, UTF-8 avec BOM. Un bloc par tableau. Renvoie (texte, lignes)."""
    out = io.StringIO()
    out.write("﻿")
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    count = 0
    for section in sections:
        for table in section["tables"]:
            writer.writerow(["Section", section["title"]])
            writer.writerow(["Tableau", table["title"]])
            writer.writerow(table["columns"])
            writer.writerows(table["rows"])
            writer.writerow([])
            count += len(table["rows"])
    return out.getvalue(), count
