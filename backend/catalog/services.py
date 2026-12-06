"""Regles metier du referentiel (US-02). Toute ecriture passe par ici."""

from decimal import Decimal

from django.db import transaction
from rest_framework.exceptions import ValidationError

from audit.services import record_audit
from catalog import selectors
from catalog.models import Article, ArticleAllergen, ListValue, Parcel, Partner, UnitConversion
from events.services import publish_event

ARTICLE_FIELDS = [
    "code", "name", "article_type", "base_unit", "shelf_life_days", "storage", "is_active", "yield_min_pct", "yield_max_pct",
    "aw_max", "ph_max",
]
PARCEL_FIELDS = ["code", "locality", "area_ha", "organic_status", "is_active"]
PARTNER_FIELDS = ["name", "is_supplier", "is_customer", "address", "city", "contact_name", "phone", "email", "is_active"]


# Allergenes ---------------------------------------------------------------


def check_allergen_declaration(*, article_type, allergens):
    """Verifie la declaration d'allergenes. Renvoie le dictionnaire {code: presence} ou None.

    Regle PRD : une matiere premiere porte TOUS les allergenes de la liste, chacun declare
    (contient, peut contenir, absent). « absent » n'est jamais deduit d'une ligne manquante.
    """
    if allergens is None:
        if article_type == Article.Type.MATIERE:
            raise ValidationError({"allergens": ["Déclaration des allergènes obligatoire pour une matière première."]})
        return None
    codes = selectors.allergen_codes()
    unknown = sorted(set(allergens) - set(codes))
    missing = [c for c in codes if c not in allergens]
    errors = []
    if unknown:
        errors.append(f"Allergènes inconnus : {', '.join(unknown)}.")
    if missing:
        errors.append(f"Allergènes non déclarés : {', '.join(missing)}.")
    bad = sorted(c for c, p in allergens.items() if p not in ArticleAllergen.Presence.values)
    if bad:
        errors.append(f"Présence invalide pour : {', '.join(bad)} (contient, peut_contenir ou absent).")
    if errors:
        raise ValidationError({"allergens": errors})
    return {c: allergens[c] for c in codes}


def _allergen_map(article):
    return {row.allergen.code: row.presence for row in article.allergen_rows.select_related("allergen")}


def _write_allergens(*, tenant_id, article, allergens):
    by_code = {a.code: a for a in selectors.allergen_list()}
    ArticleAllergen.objects.filter(article=article).delete()
    ArticleAllergen.objects.bulk_create(
        ArticleAllergen(tenant_id=tenant_id, article=article, allergen=by_code[code], presence=presence)
        for code, presence in allergens.items()
    )


# Articles -----------------------------------------------------------------


def _json(value):
    # Les decimaux vont dans le journal (JSON) sous forme de texte exact.
    return str(value) if isinstance(value, Decimal) else value


def article_snapshot(article):
    values = {f: _json(getattr(article, f)) for f in ARTICLE_FIELDS}
    values["allergens"] = _allergen_map(article) if article.allergens_declared else None
    return values


def _check_code_free(code, exclude_id=None):
    qs = Article.objects.filter(code=code)
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    if qs.exists():
        raise ValidationError({"code": [f"Le code {code} existe déjà."]})


def check_yield_range(minimum, maximum):
    """Fourchette de rendement attendu : les deux bornes ou aucune, 0 < min <= max <= 100."""
    if minimum is None and maximum is None:
        return
    if minimum is None or maximum is None:
        raise ValidationError({"yield_min_pct": ["Saisissez les deux bornes du rendement attendu, ou aucune."]})
    if not (0 < minimum <= maximum <= 100):
        raise ValidationError({"yield_min_pct": ["Rendement attendu : 0 < minimum ≤ maximum ≤ 100 %."]})


@transaction.atomic
def check_specs(aw_max, ph_max):
    """Specification qualite : aw maximum entre 0 et 1, pH maximum entre 0 et 14 (vide = pas de specification)."""
    errors = {}
    if aw_max is not None and not (0 < aw_max <= 1):
        errors["aw_max"] = ["aw maximum entre 0 et 1 (exemple : 0,65)."]
    if ph_max is not None and not (0 < ph_max <= 14):
        errors["ph_max"] = ["pH maximum entre 0 et 14."]
    if errors:
        raise ValidationError(errors)


def create_article(*, tenant_id, user, allergens=None, audit_action="create", **fields):
    check_yield_range(fields.get("yield_min_pct"), fields.get("yield_max_pct"))
    check_specs(fields.get("aw_max"), fields.get("ph_max"))
    allergens = check_allergen_declaration(article_type=fields.get("article_type"), allergens=allergens)
    _check_code_free(fields["code"])
    article = Article.objects.create(tenant_id=tenant_id, allergens_declared=allergens is not None, **fields)
    if allergens is not None:
        _write_allergens(tenant_id=tenant_id, article=article, allergens=allergens)
    record_audit(
        tenant_id=tenant_id, user=user, action=audit_action, entity=article, new_values=article_snapshot(article)
    )
    publish_event(
        tenant_id=tenant_id, event_type="article.created", payload={"article_id": str(article.id), "code": article.code}
    )
    return article


@transaction.atomic
def update_article(*, tenant_id, user, article, allergens=None, **changes):
    if "base_unit" in changes and changes["base_unit"] != article.base_unit:
        # Stock et mouvements sont stockes dans l'unite de base : la changer fausserait l'historique.
        raise ValidationError({"base_unit": ["L'unité de base ne peut pas être modifiée après la création."]})
    changes.pop("base_unit", None)
    if "code" in changes:
        _check_code_free(changes["code"], exclude_id=article.pk)

    check_yield_range(changes.get("yield_min_pct", article.yield_min_pct),
                      changes.get("yield_max_pct", article.yield_max_pct))
    check_specs(changes.get("aw_max", article.aw_max), changes.get("ph_max", article.ph_max))
    old = article_snapshot(article)
    new_type = changes.get("article_type", article.article_type)
    if allergens is not None:
        allergens = check_allergen_declaration(article_type=new_type, allergens=allergens)
    elif new_type == Article.Type.MATIERE and not article.allergens_declared:
        check_allergen_declaration(article_type=new_type, allergens=None)  # leve l'erreur

    for field, value in changes.items():
        setattr(article, field, value)
    if allergens is not None:
        article.allergens_declared = True
    article.save()
    if allergens is not None:
        _write_allergens(tenant_id=tenant_id, article=article, allergens=allergens)

    new = article_snapshot(article)
    if new != old:
        record_audit(tenant_id=tenant_id, user=user, action="update", entity=article, old_values=old, new_values=new)
        publish_event(
            tenant_id=tenant_id,
            event_type="article.updated",
            payload={"article_id": str(article.id), "fields": sorted(k for k in new if new[k] != old[k])},
        )
    return article


@transaction.atomic
def import_articles(*, tenant_id, user, rows):
    """Cree tous les articles d'un fichier deja valide. Tout ou rien (une seule transaction)."""
    created = [create_article(tenant_id=tenant_id, user=user, audit_action="import", **row) for row in rows]
    publish_event(tenant_id=tenant_id, event_type="articles.imported", payload={"count": len(created)})
    return created


# Conversions d'unites -----------------------------------------------------


@transaction.atomic
def create_conversion(*, tenant_id, user, article, unit_name, factor):
    unit_name = unit_name.strip()
    if unit_name.lower() in {u.lower() for u in Article.Unit.values} | {"unité", "litre", "kilo"}:
        # Pas de conversion entre unites de base (kg <-> L : densite non geree).
        raise ValidationError({"unit_name": ["Choisissez un conditionnement (sac, carton...), pas une unité de base."]})
    if selectors.conversions_of(article=article).filter(unit_name__iexact=unit_name).exists():
        raise ValidationError({"unit_name": [f"La conversion « {unit_name} » existe déjà pour cet article."]})
    conversion = UnitConversion.objects.create(tenant_id=tenant_id, article=article, unit_name=unit_name, factor=factor)
    record_audit(
        tenant_id=tenant_id, user=user, action="create", entity=conversion,
        new_values={"article_id": str(article.id), "unit_name": unit_name, "factor": str(factor)},
    )
    publish_event(
        tenant_id=tenant_id, event_type="unit_conversion.created",
        payload={"conversion_id": str(conversion.id), "article_id": str(article.id)},
    )
    return conversion


# Partenaires --------------------------------------------------------------


def partner_snapshot(partner):
    return {f: getattr(partner, f) for f in PARTNER_FIELDS}


def _check_partner_rules(*, name, is_supplier, is_customer, exclude_id=None):
    if not (is_supplier or is_customer):
        raise ValidationError({"non_field_errors": ["Un partenaire est fournisseur, client, ou les deux."]})
    qs = Partner.objects.filter(name__iexact=name)
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    if qs.exists():
        raise ValidationError({"name": [f"Le partenaire « {name} » existe déjà."]})


@transaction.atomic
def create_partner(*, tenant_id, user, audit_action="create", **fields):
    _check_partner_rules(
        name=fields["name"], is_supplier=fields.get("is_supplier", False), is_customer=fields.get("is_customer", False)
    )
    partner = Partner.objects.create(tenant_id=tenant_id, **fields)
    record_audit(
        tenant_id=tenant_id, user=user, action=audit_action, entity=partner, new_values=partner_snapshot(partner)
    )
    publish_event(tenant_id=tenant_id, event_type="partner.created", payload={"partner_id": str(partner.id)})
    return partner


@transaction.atomic
def update_partner(*, tenant_id, user, partner, **changes):
    old = partner_snapshot(partner)
    merged = {**old, **changes}
    _check_partner_rules(
        name=merged["name"], is_supplier=merged["is_supplier"], is_customer=merged["is_customer"],
        exclude_id=partner.pk,
    )
    for field, value in changes.items():
        setattr(partner, field, value)
    partner.save()
    new = partner_snapshot(partner)
    if new != old:
        record_audit(tenant_id=tenant_id, user=user, action="update", entity=partner, old_values=old, new_values=new)
        publish_event(tenant_id=tenant_id, event_type="partner.updated", payload={"partner_id": str(partner.id)})
    return partner


@transaction.atomic
def import_partners(*, tenant_id, user, rows):
    created = [create_partner(tenant_id=tenant_id, user=user, audit_action="import", **row) for row in rows]
    publish_event(tenant_id=tenant_id, event_type="partners.imported", payload={"count": len(created)})
    return created


# Parcelles -------------------------------------------------------------------


def parcel_snapshot(parcel):
    values = {f: _json(getattr(parcel, f)) for f in PARCEL_FIELDS}
    values["producer_id"] = str(parcel.producer_id)
    return values


def _check_parcel(*, code, producer, exclude_id=None):
    if not producer.is_supplier:
        raise ValidationError({"producer": ["Une parcelle appartient à un fournisseur (producteur ou groupement)."]})
    qs = Parcel.objects.filter(code__iexact=code)
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    if qs.exists():
        raise ValidationError({"code": [f"La parcelle {code} existe déjà."]})


@transaction.atomic
def create_parcel(*, tenant_id, user, producer, code, organic_status, locality="", area_ha=None, is_active=True):
    code = code.strip()
    _check_parcel(code=code, producer=producer)
    parcel = Parcel.objects.create(
        tenant_id=tenant_id, producer=producer, code=code, organic_status=organic_status, locality=locality,
        area_ha=area_ha, is_active=is_active,
    )
    record_audit(tenant_id=tenant_id, user=user, action="create", entity=parcel, new_values=parcel_snapshot(parcel))
    publish_event(tenant_id=tenant_id, event_type="parcel.created", payload={"parcel_id": str(parcel.id)})
    return parcel


@transaction.atomic
def update_parcel(*, tenant_id, user, parcel, **changes):
    """Modifie une parcelle (ex. passage de « en conversion » a « bio »). Les lots deja recus gardent leur statut."""
    old = parcel_snapshot(parcel)
    if "code" in changes:
        changes["code"] = changes["code"].strip()
    _check_parcel(code=changes.get("code", parcel.code), producer=changes.get("producer", parcel.producer),
                  exclude_id=parcel.pk)
    for field, value in changes.items():
        setattr(parcel, field, value)
    parcel.save()
    new = parcel_snapshot(parcel)
    if new != old:
        record_audit(tenant_id=tenant_id, user=user, action="update", entity=parcel, old_values=old, new_values=new)
        publish_event(tenant_id=tenant_id, event_type="parcel.updated", payload={"parcel_id": str(parcel.id)})
    return parcel


# Listes de choix (varietes, transporteurs) ---------------------------------------


def list_value_snapshot(value):
    return {"list_code": value.list_code, "label": value.label, "is_active": value.is_active,
            "article_id": str(value.article_id) if value.article_id else None}


def _check_list_value(*, list_code, label, article, exclude_id=None):
    if not label:
        raise ValidationError({"label": ["Libellé obligatoire."]})
    if list_code == ListValue.List.VARIETE:
        if article is None:
            raise ValidationError({"article": ["Une variété appartient à un article (ex. la mangue fraîche)."]})
        if article.article_type == Article.Type.EMBALLAGE:
            raise ValidationError({"article": ["Pas de variété pour un emballage."]})
    elif article is not None:
        raise ValidationError({"article": ["Seule une variété se rattache à un article."]})
    qs = ListValue.objects.filter(list_code=list_code, article=article, label__iexact=label)
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    if qs.exists():
        raise ValidationError({"label": [f"« {label} » existe déjà dans cette liste."]})


@transaction.atomic
def create_list_value(*, tenant_id, user, list_code, label, article=None, is_active=True):
    label = " ".join(label.split())
    _check_list_value(list_code=list_code, label=label, article=article)
    value = ListValue.objects.create(tenant_id=tenant_id, list_code=list_code, label=label, article=article,
                                     is_active=is_active)
    record_audit(tenant_id=tenant_id, user=user, action="create", entity=value, new_values=list_value_snapshot(value))
    publish_event(tenant_id=tenant_id, event_type="list_value.created", payload={"list_value_id": str(value.id)})
    return value


@transaction.atomic
def update_list_value(*, tenant_id, user, value, **changes):
    """Renomme ou desactive une valeur. La liste et l'article ne changent pas : les lots deja recus la gardent."""
    old = list_value_snapshot(value)
    if "label" in changes:
        value.label = " ".join(changes["label"].split())
    if "is_active" in changes:
        value.is_active = changes["is_active"]
    _check_list_value(list_code=value.list_code, label=value.label, article=value.article, exclude_id=value.pk)
    value.save()
    new = list_value_snapshot(value)
    if new != old:
        record_audit(tenant_id=tenant_id, user=user, action="update", entity=value, old_values=old, new_values=new)
        publish_event(tenant_id=tenant_id, event_type="list_value.updated", payload={"list_value_id": str(value.id)})
    return value
