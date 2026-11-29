"""Reglages du tableau de bord par l'Admin de l'entreprise : seuils des couleurs et cibles de production."""

import datetime
from decimal import Decimal, InvalidOperation

from django.db import transaction
from rest_framework.exceptions import ValidationError

from audit.services import record_audit
from dashboard.indicators import HIGHER, THRESHOLDS
from dashboard.models import DashboardOption, DashboardThreshold, DataExport, ProductionTarget, SavedView, StockLevel
from dashboard import reasons
from events.services import publish_event
from lots import reasons as lot_reasons


def _values(row):
    return {"code": row.code, "green": str(row.green), "red": str(row.red)}


@transaction.atomic
def set_threshold(*, tenant_id, user, code, green, red):
    if code not in THRESHOLDS:
        raise ValidationError({"code": ["Indicateur inconnu."]})
    item = THRESHOLDS[code]
    green, red = Decimal(green), Decimal(red)
    if item["unit"] == "%" and not (0 <= green <= 100 and 0 <= red <= 100):
        raise ValidationError({"green": ["Un pourcentage va de 0 à 100."]})
    if item["unit"] in ("lots", "h") and (green < 0 or red < 0):
        raise ValidationError({"green": ["Le seuil ne peut pas être négatif."]})
    if item["direction"] == HIGHER and green < red:
        raise ValidationError({"green": ["Ici, plus c'est haut, mieux c'est : le seuil vert doit être au moins égal au seuil rouge."]})
    if item["direction"] != HIGHER and green > red:
        raise ValidationError({"green": ["Ici, plus c'est bas, mieux c'est : le seuil vert doit être au plus égal au seuil rouge."]})

    row = DashboardThreshold.objects.select_for_update().filter(code=code).first()
    if row is None:
        row = DashboardThreshold.objects.create(tenant_id=tenant_id, code=code, green=green, red=red)
        record_audit(tenant_id=tenant_id, user=user, action="create", entity=row, new_values=_values(row))
    else:
        old = _values(row)
        if (row.green, row.red) == (green, red):
            return row
        row.green, row.red = green, red
        row.save(update_fields=["green", "red", "updated_at"])
        record_audit(tenant_id=tenant_id, user=user, action="update", entity=row, old_values=old,
                     new_values=_values(row))
    publish_event(tenant_id=tenant_id, event_type="dashboard.threshold_changed", payload=_values(row))
    return row


@transaction.atomic
def reset_threshold(*, tenant_id, user, code):
    """Retour a la valeur par defaut : le reglage de l'entreprise est retire (trace au journal)."""
    if code not in THRESHOLDS:
        raise ValidationError({"code": ["Indicateur inconnu."]})
    row = DashboardThreshold.objects.select_for_update().filter(code=code).first()
    if row is None:
        return
    record_audit(tenant_id=tenant_id, user=user, action="delete", entity=row, old_values=_values(row))
    row.delete()
    publish_event(tenant_id=tenant_id, event_type="dashboard.threshold_reset", payload={"code": code})


# Cibles de production ---------------------------------------------------------------------


@transaction.atomic
def set_targets(*, tenant_id, user, article, year, months, reason_code="", reason_comment="", site=None):
    """Cibles d'un article pour les 12 mois d'une annee. `months` = 12 valeurs (unite de base) ou None (pas de cible).

    Une cible changee ou retiree passe au journal d'audit (ancienne et nouvelle valeur), avec un evenement. Changer
    ou retirer une cible deja saisie demande un motif dans une liste fermee (la premiere saisie n'en demande pas).
    """
    from dashboard.product_selectors import target_articles

    if not target_articles().filter(pk=article.pk).exists():
        raise ValidationError({"article": ["Seuls les produits (semi-finis et finis actifs) reçoivent une cible."]})
    if not 2000 <= int(year) <= 2100:
        raise ValidationError({"year": ["Année invalide."]})
    if len(months) != 12:
        raise ValidationError({"months": ["Il faut 12 valeurs, une par mois (vide si pas de cible)."]})
    wanted = {}
    for index, value in enumerate(months):
        if value in (None, ""):
            continue
        try:
            value = Decimal(str(value))
        except InvalidOperation:
            raise ValidationError({"months": [f"Mois {index + 1} : nombre attendu."]})
        if value <= 0:
            raise ValidationError({"months": [f"Mois {index + 1} : la cible doit être positive (vide pour aucune)."]})
        wanted[datetime.date(int(year), index + 1, 1)] = value.quantize(Decimal("0.001"))
    if site is not None and site.tenant_id != tenant_id:
        raise ValidationError({"site": ["Site introuvable."]})
    # Une cible par article, mois et site (site vide = cible de l'entreprise) : la saisie d'un site ne touche pas
    # celle d'un autre.
    existing = {t.month: t for t in ProductionTarget.objects.select_for_update().filter(
        article=article, month__year=year, site=site)}
    touched = [m for m, row in existing.items() if wanted.get(m) != row.quantity]
    reason = ""
    if touched:
        if not reason_code:
            raise ValidationError({"reason_code": ["Une cible déjà saisie change : choisissez le motif."]})
        reason_code, reason_comment = lot_reasons.check(reasons.TARGET_CHANGE, reason_code, reason_comment,
                                                        field="reason_code")
        reason = lot_reasons.text(reasons.TARGET_CHANGE, reason_code, reason_comment)
    changed = []
    for month in sorted(set(existing) | set(wanted)):
        row, value = existing.get(month), wanted.get(month)
        if row is None:
            row = ProductionTarget.objects.create(tenant_id=tenant_id, article=article, month=month, site=site,
                                                  quantity=value)
            record_audit(tenant_id=tenant_id, user=user, action="create", entity=row, new_values=_target_values(row))
        elif value is None:
            record_audit(tenant_id=tenant_id, user=user, action="delete", entity=row, old_values=_target_values(row),
                         new_values={"reason_code": reason_code, "reason": reason})
            row.delete()
        elif row.quantity != value:
            old = _target_values(row)
            row.quantity = value
            row.save(update_fields=["quantity", "updated_at"])
            record_audit(tenant_id=tenant_id, user=user, action="update", entity=row, old_values=old,
                         new_values={**_target_values(row), "reason_code": reason_code, "reason": reason})
        else:
            continue
        changed.append(month.isoformat())
    if changed:
        publish_event(tenant_id=tenant_id, event_type="dashboard.targets_changed",
                      payload={"article_id": str(article.id), "months": changed, "reason_code": reason_code,
                               "site_id": str(site.id) if site else None})


def _target_values(row):
    return {"article_id": str(row.article_id), "month": row.month.isoformat(), "quantity": str(row.quantity),
            "site_id": str(row.site_id) if row.site_id else None}


@transaction.atomic
def record_export(*, tenant_id, user, kind, params, row_count):
    """Trace d'un export CSV (insertion seule), au journal d'audit, avec un evenement."""
    export = DataExport.objects.create(tenant_id=tenant_id, user=user, kind=kind, params=params, row_count=row_count)
    record_audit(tenant_id=tenant_id, user=user, action="export", entity=export,
                 new_values={"kind": kind, "params": params, "row_count": row_count})
    publish_event(tenant_id=tenant_id, event_type="dashboard.data_exported",
                  payload={"export_id": str(export.id), "kind": kind, "params": params, "row_count": row_count})
    return export


# Options d'affichage ----------------------------------------------------------------------

@transaction.atomic
def set_option(*, tenant_id, user, code, enabled):
    """Active ou desactive une option d'affichage du tableau de bord (Admin). Au journal d'audit."""
    if code not in DashboardOption.Code.values:
        raise ValidationError({"code": ["Option inconnue."]})
    row = DashboardOption.objects.select_for_update().filter(code=code).first()
    if row is None:
        if not enabled:
            return None
        row = DashboardOption.objects.create(tenant_id=tenant_id, code=code, enabled=True)
        record_audit(tenant_id=tenant_id, user=user, action="create", entity=row,
                     new_values={"code": code, "enabled": True})
    elif row.enabled != enabled:
        row.enabled = enabled
        row.save(update_fields=["enabled", "updated_at"])
        record_audit(tenant_id=tenant_id, user=user, action="update", entity=row,
                     old_values={"code": code, "enabled": not enabled}, new_values={"code": code, "enabled": enabled})
    else:
        return row
    publish_event(tenant_id=tenant_id, event_type="dashboard.option_changed",
                  payload={"code": code, "enabled": enabled})
    return row


# Vues enregistrees ------------------------------------------------------------------------------------------------

MAX_VIEWS = 20
PERIOD_LABELS = {7: "7 derniers jours", 30: "30 derniers jours", 90: "3 derniers mois", 365: "12 derniers mois"}


def view_label(*, days, site=None, filters):
    """Nom d'une vue, construit a partir de ses filtres (pas de texte libre)."""
    parts = []
    if site is not None:
        parts.append(site.name)
    if filters.product is not None:
        parts.append(filters.product.name)
    if filters.equipment is not None:
        parts.append(f"{filters.equipment.code} {filters.equipment.name}")
    if filters.shift:
        parts.append(filters.as_dict()["shift"]["label"])
    if not parts:
        parts.append("Toute l'entreprise")
    parts.append(PERIOD_LABELS.get(days, f"{days} jours"))
    return ", ".join(parts)


def _view_values(view):
    return {"label": view.label, "is_default": view.is_default}


@transaction.atomic
def create_view(*, tenant_id, user, days, site, filters):
    mine = SavedView.objects.filter(user=user)
    if mine.count() >= MAX_VIEWS:
        raise ValidationError({"non_field_errors": [f"{MAX_VIEWS} vues au plus : supprimez-en une."]})
    shift = filters.shift or ""
    if mine.filter(days=days, site=site, product=filters.product, equipment=filters.equipment,
                   shift_code=shift).exists():
        raise ValidationError({"non_field_errors": ["Cette vue est déjà enregistrée."]})
    view = SavedView.objects.create(
        tenant_id=tenant_id, user=user, days=days, site=site, product=filters.product, equipment=filters.equipment,
        shift_code=shift, label=view_label(days=days, site=site, filters=filters),
    )
    record_audit(tenant_id=tenant_id, user=user, action="create", entity=view, new_values=_view_values(view))
    publish_event(tenant_id=tenant_id, event_type="dashboard.view_saved", payload={"view_id": str(view.id)})
    return view


@transaction.atomic
def set_default_view(*, tenant_id, user, view, is_default):
    """Marque la vue par defaut (et retire la marque de l'ancienne), ou retire la marque."""
    if view.is_default == is_default:
        return view
    if is_default:
        for old in SavedView.objects.filter(user=user, is_default=True).exclude(pk=view.pk):
            old.is_default = False
            old.save(update_fields=["is_default", "updated_at"])
            record_audit(tenant_id=tenant_id, user=user, action="update", entity=old,
                         old_values={"is_default": True}, new_values={"is_default": False})
    view.is_default = is_default
    view.save(update_fields=["is_default", "updated_at"])
    record_audit(tenant_id=tenant_id, user=user, action="update", entity=view,
                 old_values={"is_default": not is_default}, new_values={"is_default": is_default})
    publish_event(tenant_id=tenant_id, event_type="dashboard.view_default_changed",
                  payload={"view_id": str(view.id), "is_default": is_default})
    return view


@transaction.atomic
def delete_view(*, tenant_id, user, view):
    record_audit(tenant_id=tenant_id, user=user, action="delete", entity=view, old_values=_view_values(view))
    publish_event(tenant_id=tenant_id, event_type="dashboard.view_deleted", payload={"view_id": str(view.id)})
    view.delete()


# Seuils de stock --------------------------------------------------------------------------------------------------

LEVEL_FIELDS = ("minimum", "safety", "maximum")
LEVEL_LABELS = {"minimum": "Le minimum", "safety": "Le stock de sécurité", "maximum": "Le maximum"}
LEVEL_TO = {"minimum": "au minimum", "safety": "au stock de sécurité", "maximum": "au maximum"}


def _level_values(row):
    return {"article_id": str(row.article_id), "site_id": str(row.site_id) if row.site_id else None,
            **{f: str(getattr(row, f)) if getattr(row, f) is not None else None for f in LEVEL_FIELDS}}


@transaction.atomic
def set_stock_level(*, tenant_id, user, article, site=None, minimum=None, safety=None, maximum=None):
    """Seuils de stock d'un article (unite de base), pour l'entreprise (site vide) ou un site. Minimum <= securite <=
    maximum, aucun negatif. Tout vide : les seuils sont retires. Au journal d'audit, avec un evenement.
    Retourne la ligne, ou None quand les seuils sont retires."""
    values = {"minimum": minimum, "safety": safety, "maximum": maximum}
    for field, value in values.items():
        if value is not None and value < 0:
            raise ValidationError({field: [f"{LEVEL_LABELS[field]} ne peut pas être négatif."]})
    given = [(f, v) for f, v in values.items() if v is not None]
    for (low_field, low), (high_field, high) in zip(given, given[1:]):
        if low > high:
            raise ValidationError({high_field: [
                f"{LEVEL_LABELS[high_field]} doit être au moins égal {LEVEL_TO[low_field]}."]})
    if site is not None and site.tenant_id != tenant_id:
        raise ValidationError({"site": ["Site introuvable."]})
    row = StockLevel.objects.select_for_update().filter(article=article, site=site).first()
    if not given:
        if row is None:
            return None
        record_audit(tenant_id=tenant_id, user=user, action="delete", entity=row, old_values=_level_values(row))
        publish_event(tenant_id=tenant_id, event_type="dashboard.stock_level_removed",
                      payload={"article_id": str(article.id), "site_id": str(site.id) if site else None})
        row.delete()
        return None
    if row is None:
        row = StockLevel.objects.create(tenant_id=tenant_id, article=article, site=site, **values)
        record_audit(tenant_id=tenant_id, user=user, action="create", entity=row, new_values=_level_values(row))
    else:
        old = _level_values(row)
        for field, value in values.items():
            setattr(row, field, value)
        row.save()
        if old == _level_values(row):
            return row
        record_audit(tenant_id=tenant_id, user=user, action="update", entity=row, old_values=old,
                     new_values=_level_values(row))
    publish_event(tenant_id=tenant_id, event_type="dashboard.stock_level_set",
                  payload={"article_id": str(article.id), "site_id": str(site.id) if site else None})
    return row
