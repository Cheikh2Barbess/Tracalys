"""Regles metier de la declaration d'etape de production. Toute ecriture passe par ici.

Une declaration = un lot produit, a partir d'un ou plusieurs lots consommes en tout ou en partie.
Controles : pas de melange bio et non bio, pas plus de produit que de matiere, pas de consommation avant
l'entree du lot, saisie tardive justifiee. Le rendement hors fourchette est signale, pas bloque.
"""

import datetime
from decimal import Decimal

from django.db import IntegrityError, models, transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from audit.services import record_audit
from catalog.models import Article, OrganicStatus
from events.services import publish_event
from lots import reasons as lot_reasons
from lots import services as lots
from lots.models import Lot, LotLink, Movement, ReceptionSort
from production import reasons
from production.models import (
    DryerTrolley,
    Equipment,
    LineStop,
    PipelineSetting,
    ProductionInput,
    ProductionRun,
    ProductRoute,
    RouteArticle,
    RouteStep,
    HandoverAck,
    RunCancellation,
    ShiftHandover,
    ShiftSetting,
    StepSetting,
)
from production import shifts as shift_catalog

ORGANIC_LABEL = dict(OrganicStatus.choices)


def counts_in_balance(lot, output_article):
    """Une matiere compte dans le bilan si elle est dans la meme unite que le produit et n'est pas un emballage."""
    return lot.article.article_type != Article.Type.EMBALLAGE and lot.article.base_unit == output_article.base_unit


def output_organic_status(input_lots):
    """Statut bio du produit. Melanger des statuts differents est interdit (separation, reglement (UE) 2018/848)."""
    statuses = {lot.organic_status for lot in input_lots if lot.article.article_type != Article.Type.EMBALLAGE}
    if len(statuses) > 1:
        detail = ", ".join(
            f"{lot.code} ({ORGANIC_LABEL.get(lot.organic_status, 'statut bio non renseigné')})"
            for lot in input_lots if lot.article.article_type != Article.Type.EMBALLAGE
        )
        raise ValidationError({"inputs": [
            f"Mélange interdit : ces lots n'ont pas le même statut bio. {detail}."
        ]})
    return statuses.pop() if statuses else ""


def yield_status(run):
    """« sans_reference », « conforme », « bas » ou « haut »."""
    if run.input_quantity == 0 or run.yield_min_pct is None:
        return "sans_reference"
    pct = run.output_quantity * 100 / run.input_quantity
    if pct < run.yield_min_pct:
        return "bas"
    if pct > run.yield_max_pct:
        return "haut"
    return "conforme"


def _active_steps():
    # Import local : selectors importe deja ce module (yield_status).
    from production.selectors import active_steps

    return active_steps()


def _route_steps_by_article():
    from production.selectors import route_steps_by_article

    return route_steps_by_article()


def _route_errors(step, inputs, output_article):
    """Etape hors du parcours du produit obtenu ou d'un lot consomme (emballages exclus)."""
    routes = _route_steps_by_article()
    if not routes or step not in ProductionRun.Step.values:
        return {}
    label = ProductionRun.Step(step).label
    errors = {}
    route = routes.get(output_article.id)
    if route and step not in route["steps"]:
        errors["step"] = [f"L'étape « {label} » ne fait pas partie du parcours « {route['route']} » "
                          f"du produit {output_article.code}."]
    for lot, _ in inputs:
        if lot.article.article_type == Article.Type.EMBALLAGE:
            continue
        route = routes.get(lot.article_id)
        if route and step not in route["steps"]:
            errors["inputs"] = [f"Le lot {lot.code} ({lot.article.code}) suit le parcours « {route['route']} », "
                                f"qui ne prévoit pas l'étape « {label} »."]
            break
    return errors


def _run_values(run):
    return {
        "step": run.step, "equipment_id": str(run.equipment_id) if run.equipment_id else None,
        "site_id": str(run.site_id) if run.site_id else None, "output_lot_id": str(run.output_lot_id),
        "input_quantity": str(run.input_quantity), "output_quantity": str(run.output_quantity),
        "waste_quantity": str(run.waste_quantity), "waste_code": run.waste_code,
        "started_at": run.started_at.isoformat(), "ended_at": run.ended_at.isoformat(),
        "late_reason_code": run.late_reason_code, "shift_code": run.shift_code,
        "returned_to_ripening": {str(i.lot_id): str(i.returned_quantity) for i in run.inputs.all() if i.returned_quantity},
        **({"package_count": run.package_count} if run.package_count is not None else {}),
        **({"bag_count": run.bag_count} if run.bag_count is not None else {}),
    }


def _packaging_errors(step, caliber, package_count, bag_count):
    """Calibre (calibrage) et nombres de colis et de sachets (conditionnement, option « colis_sachets »)."""
    from catalog.models import ListValue
    from production.pipeline import module_active

    errors = {}
    if step == ProductionRun.Step.CALIBRAGE:
        if caliber is None:
            errors["caliber"] = ["Choisissez le calibre (liste « Calibre » des référentiels)."]
        elif caliber.list_code != ListValue.List.CALIBRE or not caliber.is_active:
            errors["caliber"] = ["Choisissez un calibre actif de la liste."]
    elif caliber is not None:
        errors["caliber"] = ["Le calibre se choisit à l'étape de calibrage."]
    if package_count is not None or bag_count is not None:
        if step != ProductionRun.Step.CONDITIONNEMENT:
            errors["package_count"] = ["Colis et sachets se comptent au conditionnement."]
        elif not module_active("colis_sachets"):
            errors["package_count"] = ["« Nombre de colis et de sachets » est désactivé pour votre entreprise "
                                       "(écran Pipeline)."]
        elif (package_count is not None and package_count < 1) or (bag_count is not None and bag_count < 1):
            errors["package_count"] = ["Au moins 1 colis et 1 sachet, ou laissez vide."]
        elif package_count is not None and bag_count is not None and bag_count < package_count:
            errors["bag_count"] = ["Moins de sachets que de colis : vérifiez les comptes."]
    return errors


def _check_no_mixing(input_lots):
    """Option « sans_melange » : tous les lots consommes (hors emballages) viennent du meme lot de reception.

    Reponse du pilote (08/12/2026) : les fruits de producteurs differents ne sont jamais melanges. Le registre de
    production montre un seul lot matiere par lot fini."""
    from production.pipeline import module_active

    if not module_active("sans_melange"):
        return
    matter = [lot for lot in input_lots if lot.article.article_type != Article.Type.EMBALLAGE]
    roots = lots.selectors.root_lot_ids([lot.id for lot in matter])
    origins = set().union(*roots.values()) if roots else set()
    if len(origins) > 1:
        codes = sorted(Lot.objects.filter(pk__in=origins).values_list("code", flat=True))
        raise ValidationError({"inputs": [
            f"Mélange interdit (réglage de votre entreprise) : ces lots viennent de plusieurs lots de réception "
            f"({', '.join(codes)}). Déclarez une étape par lot de réception."
        ]})


def _check_unripe_route(step, input_lots):
    """Tri a la reception : un lot classe « pas mûr » part au mûrissement, pas au lavage ni ailleurs."""
    if step == ProductionRun.Step.MURISSEMENT:
        return
    unripe = [lot for lot in input_lots if ReceptionSort.objects.filter(unripe_lot=lot).exists()]
    if unripe:
        raise ValidationError({"inputs": [
            f"Le lot {unripe[0].code} a été trié « pas mûr » à la réception : il passe d'abord par le mûrissement."
        ]})


@transaction.atomic
def declare_run(*, tenant_id, user, step, inputs, output_article, output_quantity, output_unit=None, equipment=None,
                site=None, started_at=None, ended_at=None, waste_quantity=None, waste_code="", waste_comment="",
                date_type="", expiry_date=None, late_reason_code="", late_comment="", shift="", returns=None,
                caliber=None, package_count=None, bag_count=None):
    """Declare une etape. `inputs` = liste de (lot, quantite en unite de base du lot). `shift` : code du poste,
    vide = le poste actif qui contient le debut. `returns` = {lot_id: quantite remise en stock de murissement}
    (sortie du lot avec le reste, pas assez mure : elle reste dans le lot, seule la quantite consommee sort).

    `caliber` : calibre (liste « calibre »), obligatoire au calibrage des fruits frais, interdit ailleurs. Hors
    calibrage, le lot produit herite du calibre commun de ses lots consommes.
    `package_count`, `bag_count` : nombre de colis et de sachets, au conditionnement seulement (option du client)."""
    returns = {k: v for k, v in (returns or {}).items() if v}
    errors = {}
    if step not in ProductionRun.Step.values:
        errors["step"] = ["Choisissez une étape de la liste."]
    elif step not in {s["code"] for s in _active_steps()}:
        errors["step"] = [f"L'étape « {ProductionRun.Step(step).label} » est désactivée pour votre entreprise."]
    if not inputs:
        errors["inputs"] = ["Ajoutez au moins un lot consommé."]
    if not output_article.is_active:
        errors["output_article"] = ["Cet article est désactivé."]
    if output_article.article_type == Article.Type.MATIERE and step != ProductionRun.Step.MURISSEMENT:
        errors["output_article"] = ["Une matière première ne se produit pas (sauf au mûrissement)."]
    if output_article.article_type == Article.Type.EMBALLAGE:
        errors["output_article"] = ["Un emballage ne se produit pas."]
    if equipment is not None and not equipment.is_active:
        errors["equipment"] = ["Cet équipement est désactivé."]
    lot_ids = [lot.id for lot, _ in inputs]
    if len(set(lot_ids)) != len(lot_ids):
        errors["inputs"] = ["Un même lot apparaît deux fois : regroupez les quantités."]
    if returns:
        from production.pipeline import module_active

        if not module_active("retour_murissement"):
            errors["inputs"] = ["« Retour en stock de mûrissement » est désactivé pour votre entreprise (écran Pipeline)."]
        elif any(v < 0 or v != v.quantize(lots.THOUSANDTH) for v in returns.values()):
            errors["inputs"] = ["Retour en mûrissement : quantité positive, 3 décimales au maximum."]
        elif set(returns) - set(lot_ids):
            errors["inputs"] = ["Un retour en mûrissement porte sur un lot consommé par cette déclaration."]
    errors.update(_packaging_errors(step, caliber, package_count, bag_count))
    if not errors:
        errors = _route_errors(step, inputs, output_article)
    if errors:
        raise ValidationError(errors)

    ended_at, late_reason_code, late_comment = lots.check_entry_time(ended_at, late_reason_code, late_comment,
                                                                     field="ended_at")
    started_at = started_at or ended_at
    if started_at > ended_at:
        raise ValidationError({"started_at": ["Le début doit précéder la fin."]})
    shift = resolve_shift(shift, started_at)
    if equipment is not None and equipment.site_id:
        if site is not None and site.id != equipment.site_id:
            raise ValidationError({"equipment": ["Cet équipement est sur un autre site."]})
        site = equipment.site
    site = lots.default_site(site, user)

    output_base = lots.to_base_quantity(article=output_article, quantity=output_quantity,
                                        unit=output_unit or output_article.base_unit)
    locked = []
    for lot, qty in inputs:
        if qty is None or qty <= 0:
            raise ValidationError({"inputs": [f"Quantité consommée du lot {lot.code} : strictement positive."]})
        if qty != qty.quantize(lots.THOUSANDTH):
            raise ValidationError({"inputs": ["3 décimales au maximum."]})
        locked.append((Lot.objects.select_for_update(of=("self",)).select_related("article", "site").get(pk=lot.pk), qty))
    if site is not None:
        elsewhere = [lot for lot, _ in locked if lot.site_id and lot.site_id != site.id]
        if elsewhere:
            lot = elsewhere[0]
            raise ValidationError({"inputs": [
                f"Le lot {lot.code} est à {lot.site.name}, pas à {site.name} : transférez-le d'abord."
            ]})
    status = output_organic_status([lot for lot, _ in locked])
    _check_no_mixing([lot for lot, _ in locked])
    _check_unripe_route(step, [lot for lot, _ in locked])
    if step != ProductionRun.Step.CALIBRAGE:
        matter = [lot for lot, _ in locked if lot.article.article_type != Article.Type.EMBALLAGE]
        same = matter and len({lot.caliber_id for lot in matter}) == 1
        caliber = matter[0].caliber if same else None

    mass_in = sum((qty for lot, qty in locked if counts_in_balance(lot, output_article)), Decimal("0"))
    if mass_in and output_base > mass_in:
        raise ValidationError({"output_quantity": [
            f"Quantité produite ({output_base} {output_article.base_unit}) supérieure à la matière consommée "
            f"({mass_in} {output_article.base_unit}) : vérifiez les pesées."
        ]})
    waste = waste_quantity or Decimal("0")
    if waste < 0:
        raise ValidationError({"waste_quantity": ["Quantité de déchets positive ou nulle."]})
    if waste:
        waste_code, waste_comment = lot_reasons.check(reasons.WASTE, waste_code, waste_comment, field="waste_code")
        if mass_in and output_base + waste > mass_in:
            raise ValidationError({"waste_quantity": ["Produit + déchets dépassent la matière consommée."]})
    else:
        waste_code, waste_comment = "", ""

    if not expiry_date and output_article.shelf_life_days:
        # DDM proposee depuis la duree de vie de l'article : une saisie de moins a l'atelier.
        expiry_date = timezone.localtime(ended_at).date() + datetime.timedelta(days=output_article.shelf_life_days)
        date_type = date_type or Lot.DateType.DDM
    output_lot = lots.create_lot(
        tenant_id=tenant_id, user=user, article=output_article, quantity=output_base,
        entry_type=Movement.Type.PRODUCTION, date_type=date_type or "", expiry_date=expiry_date,
        occurred_at=ended_at, organic_status=status, site=site, late_reason_code=late_reason_code,
        late_comment=late_comment, caliber=caliber,
    )
    run = ProductionRun.objects.create(
        tenant_id=tenant_id, step=step, equipment=equipment, site=site, output_lot=output_lot,
        input_quantity=mass_in, output_quantity=output_base, waste_quantity=waste, waste_code=waste_code,
        waste_comment=waste_comment, yield_min_pct=output_article.yield_min_pct,
        yield_max_pct=output_article.yield_max_pct, started_at=started_at, ended_at=ended_at, user=user,
        late_reason_code=late_reason_code, late_comment=late_comment, shift_code=shift,
        package_count=package_count, bag_count=bag_count,
    )
    for lot, qty in locked:
        returned = returns.get(lot.id, Decimal("0"))
        reason = ""
        if returned:
            balance = lots.selectors.lot_balance(lot.id)
            if qty + returned > balance:
                raise ValidationError({"inputs": [
                    f"Lot {lot.code} : consommé ({qty}) plus retour en mûrissement ({returned}) dépassent le stock "
                    f"({balance})."
                ]})
            unit = lot.article.get_base_unit_display()
            reason = f"Sortie de {qty + returned} {unit}, dont {returned} {unit} remis en stock de mûrissement"
        movement = lots.record_exit(
            tenant_id=tenant_id, user=user, lot_id=lot.id, movement_type=Movement.Type.CONSOMMATION, quantity=qty,
            occurred_at=started_at, late_reason_code=late_reason_code, late_comment=late_comment,
            fefo_exclude={l.id for l, _ in locked}, reason=reason,
        )
        ProductionInput.objects.create(tenant_id=tenant_id, run=run, lot=lot, quantity=qty, movement=movement,
                                       returned_quantity=returned)
        lots.link_lots(tenant_id=tenant_id, user=user, parent=lot, child=output_lot)

    record_audit(tenant_id=tenant_id, user=user, action="create", entity=run, new_values=_run_values(run))
    publish_event(tenant_id=tenant_id, event_type="production.declared",
                  payload={"run_id": str(run.id), "output_lot_id": str(output_lot.id), "step": step})
    deviation = yield_status(run)
    if deviation in ("bas", "haut"):
        publish_event(tenant_id=tenant_id, event_type="production.yield_deviation", payload={
            "run_id": str(run.id), "direction": deviation,
            "yield_pct": str((run.output_quantity * 100 / run.input_quantity).quantize(Decimal("0.01"))),
        })
    return run


@transaction.atomic
def cancel_run(*, tenant_id, user, run_id, reason_code, comment=""):
    """Annule une declaration tant que le lot produit n'a servi a rien.

    Rien n'est efface : chaque consommation et la production recoivent un contre-mouvement, le lot produit est
    bloque (motif « déclaration annulée »), et une ligne d'annulation garde qui, quand et pourquoi.
    """
    reason_code, comment = lot_reasons.check(reasons.RUN_CANCEL, reason_code, comment)
    # La table des declarations est en insertion seule (pas de verrou FOR UPDATE possible) : on verrouille le lot
    # produit, ce qui suffit a eviter deux annulations simultanees (et l'unicite de RunCancellation.run).
    run = ProductionRun.objects.filter(pk=run_id).first()
    if run is None:
        raise ValidationError({"run": ["Déclaration introuvable."]})
    output = Lot.objects.select_for_update().get(pk=run.output_lot_id)
    if RunCancellation.objects.filter(run=run).exists():
        raise ValidationError({"run": ["Cette déclaration est déjà annulée."]})
    entry = output.movements.filter(movement_type=Movement.Type.PRODUCTION).first()
    used = output.movements.exclude(pk=entry.pk).exists() or LotLink.objects.filter(parent_lot=output).exists()
    if used:
        raise ValidationError({"run": [
            f"Le lot produit {output.code} a déjà servi (consommé, expédié ou ajusté) : "
            "annulez d'abord ce qui le suit."
        ]})
    lots.reverse_movement(tenant_id=tenant_id, user=user, movement_id=entry.id, reason_code=reason_code,
                          comment=comment)
    for production_input in run.inputs.select_related("movement"):
        lots.reverse_movement(tenant_id=tenant_id, user=user, movement_id=production_input.movement_id,
                              reason_code=reason_code, comment=comment)
    old = lots._lot_values(output)
    output.status, output.block_code = Lot.Status.BLOQUE, lot_reasons.RUN_CANCELLED
    output.block_reason = lot_reasons.text(lot_reasons.BLOCK_AUTO, lot_reasons.RUN_CANCELLED, "")
    output.save(update_fields=["status", "block_code", "block_reason", "updated_at"])
    record_audit(tenant_id=tenant_id, user=user, action="block", entity=output, old_values=old,
                 new_values=lots._lot_values(output))
    cancellation = RunCancellation.objects.create(
        tenant_id=tenant_id, run=run, reason_code=reason_code, comment=comment, user=user,
    )
    record_audit(tenant_id=tenant_id, user=user, action="cancel", entity=run, old_values=_run_values(run),
                 new_values={"reason_code": reason_code,
                             "reason": lot_reasons.text(reasons.RUN_CANCEL, reason_code, comment)})
    publish_event(tenant_id=tenant_id, event_type="production.cancelled",
                  payload={"run_id": str(run.id), "output_lot_id": str(output.id), "reason_code": reason_code})
    return cancellation


# Equipements -------------------------------------------------------------------

EQUIPMENT_FIELDS = ["code", "name", "equipment_type", "is_active"]


def _equipment_values(e):
    values = {f: getattr(e, f) for f in EQUIPMENT_FIELDS}
    values["site_id"] = str(e.site_id) if e.site_id else None
    return values


def _check_equipment_code(code, exclude_id=None):
    qs = Equipment.objects.filter(code__iexact=code)
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    if qs.exists():
        raise ValidationError({"code": [f"L'équipement {code} existe déjà."]})


@transaction.atomic
def create_equipment(*, tenant_id, user, code, name, equipment_type, site=None, is_active=True):
    from core.sites import entry_site

    site = entry_site(user, site)
    code = code.strip()
    _check_equipment_code(code)
    equipment = Equipment.objects.create(tenant_id=tenant_id, code=code, name=name, equipment_type=equipment_type,
                                         site=site, is_active=is_active)
    record_audit(tenant_id=tenant_id, user=user, action="create", entity=equipment,
                 new_values=_equipment_values(equipment))
    publish_event(tenant_id=tenant_id, event_type="equipment.created", payload={"equipment_id": str(equipment.id)})
    return equipment


@transaction.atomic
def update_equipment(*, tenant_id, user, equipment, **changes):
    from core.sites import entry_site

    if "site" in changes:
        changes["site"] = entry_site(user, changes["site"])
    old = _equipment_values(equipment)
    if "code" in changes:
        changes["code"] = changes["code"].strip()
        _check_equipment_code(changes["code"], exclude_id=equipment.pk)
    for field, value in changes.items():
        setattr(equipment, field, value)
    equipment.save()
    new = _equipment_values(equipment)
    if new != old:
        record_audit(tenant_id=tenant_id, user=user, action="update", entity=equipment, old_values=old, new_values=new)
        publish_event(tenant_id=tenant_id, event_type="equipment.updated", payload={"equipment_id": str(equipment.id)})
    return equipment


@transaction.atomic
def configure_steps(*, tenant_id, user, steps):
    """Active et ordonne les etapes de l'entreprise. `steps` = liste ordonnee de {"code", "is_active"}.

    Les etapes non citees sont desactivees et rangees apres, dans l'ordre du catalogue.
    Les declarations deja faites ne changent pas.
    """
    catalog = list(ProductionRun.Step.values)
    cited = [s["code"] for s in steps]
    if not steps:
        raise ValidationError({"steps": ["Choisissez au moins une étape."]})
    unknown = [c for c in cited if c not in catalog]
    if unknown:
        raise ValidationError({"steps": [f"Étape inconnue : {', '.join(unknown)}."]})
    if len(set(cited)) != len(cited):
        raise ValidationError({"steps": ["Une même étape apparaît deux fois."]})
    if not any(s["is_active"] for s in steps):
        raise ValidationError({"steps": ["Gardez au moins une étape active."]})

    wanted = {s["code"]: (bool(s["is_active"]), i) for i, s in enumerate(steps)}
    rest = [c for c in catalog if c not in wanted]
    for i, code in enumerate(rest):
        wanted[code] = (False, len(steps) + i)

    existing = {s.step: s for s in StepSetting.objects.select_for_update()}
    changed = False
    for code, (is_active, position) in wanted.items():
        setting = existing.get(code)
        new = {"step": code, "is_active": is_active, "position": position}
        if setting is None:
            setting = StepSetting.objects.create(tenant_id=tenant_id, **new)
            record_audit(tenant_id=tenant_id, user=user, action="create", entity=setting, new_values=new)
            changed = True
            continue
        old = {"step": code, "is_active": setting.is_active, "position": setting.position}
        if old != new:
            setting.is_active, setting.position = is_active, position
            setting.save(update_fields=["is_active", "position", "updated_at"])
            record_audit(tenant_id=tenant_id, user=user, action="update", entity=setting, old_values=old,
                         new_values=new)
            changed = True
    if changed:
        publish_event(tenant_id=tenant_id, event_type="production.steps_configured",
                      payload={"active": [c for c, (a, _) in sorted(wanted.items(), key=lambda x: x[1][1]) if a]})


def _clean_route(*, route_id, name, steps, articles):
    """Valide un parcours. `articles` = articles deja trouves (la RLS cache ceux d'un autre client)."""
    errors = {}
    name = (name or "").strip()
    if not name:
        errors["name"] = ["Donnez un nom au parcours."]
    elif ProductRoute.objects.filter(name__iexact=name).exclude(pk=route_id).exists():
        errors["name"] = ["Un parcours porte déjà ce nom."]
    active = {s["code"] for s in _active_steps()}
    if not steps:
        errors["steps"] = ["Choisissez au moins une étape."]
    elif any(c not in ProductionRun.Step.values for c in steps):
        errors["steps"] = ["Étape inconnue."]
    elif len(set(steps)) != len(steps):
        errors["steps"] = ["Une même étape apparaît deux fois."]
    elif any(c not in active for c in steps):
        off = [ProductionRun.Step(c).label for c in steps if c not in active]
        errors["steps"] = [f"Activez d'abord ces étapes pour l'entreprise : {', '.join(off)}."]
    if not articles:
        errors["articles"] = ["Rattachez au moins un article."]
    elif any(a.article_type == Article.Type.EMBALLAGE for a in articles):
        errors["articles"] = ["Un emballage ne suit pas de parcours."]
    else:
        taken = (RouteArticle.objects.filter(article__in=articles).exclude(route_id=route_id)
                 .select_related("article", "route").order_by("article__code").first())
        if taken is not None:
            errors["articles"] = [f"L'article {taken.article.code} est déjà dans le parcours « {taken.route.name} »."]
    if errors:
        raise ValidationError(errors)
    return name


def _route_values(route):
    return {
        "name": route.name, "is_active": route.is_active,
        "steps": list(route.steps.order_by("position").values_list("step", flat=True)),
        "articles": sorted(str(a) for a in route.articles.values_list("article_id", flat=True)),
    }


def _set_route_members(*, tenant_id, route, steps, articles):
    # `steps` est ordonnee : sa place dans la liste est l'ordre du parcours (1, 2, 3...).
    RouteStep.objects.filter(route=route).exclude(step__in=steps).delete()
    have = {r.step: r for r in RouteStep.objects.filter(route=route)}
    for position, code in enumerate(steps, start=1):
        row = have.get(code)
        if row is None:
            RouteStep.objects.create(tenant_id=tenant_id, route=route, step=code, position=position)
        elif row.position != position:
            row.position = position
            row.save(update_fields=["position", "updated_at"])
    ids = [a.id for a in articles]
    RouteArticle.objects.filter(route=route).exclude(article_id__in=ids).delete()
    have = set(RouteArticle.objects.filter(route=route).values_list("article_id", flat=True))
    RouteArticle.objects.bulk_create(
        [RouteArticle(tenant_id=tenant_id, route=route, article=a) for a in articles if a.id not in have]
    )


@transaction.atomic
def create_route(*, tenant_id, user, name, steps, articles, is_active=True):
    """Cree le parcours d'un produit : les etapes permises pour ses articles."""
    name = _clean_route(route_id=None, name=name, steps=steps, articles=articles)
    route = ProductRoute.objects.create(tenant_id=tenant_id, name=name, is_active=is_active)
    _set_route_members(tenant_id=tenant_id, route=route, steps=steps, articles=articles)
    new = _route_values(route)
    record_audit(tenant_id=tenant_id, user=user, action="create", entity=route, new_values=new)
    publish_event(tenant_id=tenant_id, event_type="production.route_created",
                  payload={"route_id": str(route.id), "steps": new["steps"]})
    return route


@transaction.atomic
def update_route(*, tenant_id, user, route, name, steps, articles, is_active):
    """Remplace le nom, l'etat, les etapes et les articles d'un parcours. Les declarations faites ne changent pas."""
    route = ProductRoute.objects.select_for_update().get(pk=route.pk)
    name = _clean_route(route_id=route.id, name=name, steps=steps, articles=articles)
    old = _route_values(route)
    route.name, route.is_active = name, is_active
    route.save(update_fields=["name", "is_active", "updated_at"])
    _set_route_members(tenant_id=tenant_id, route=route, steps=steps, articles=articles)
    new = _route_values(route)
    if new != old:
        record_audit(tenant_id=tenant_id, user=user, action="update", entity=route, old_values=old, new_values=new)
        publish_event(tenant_id=tenant_id, event_type="production.route_updated",
                      payload={"route_id": str(route.id), "steps": new["steps"], "is_active": is_active})
    return route


@transaction.atomic
def configure_pipeline(*, tenant_id, user, steps):
    """Active ou desactive des etapes du pipeline. `steps` = liste de {"code", "is_active"} (seulement les changements).

    Etape de production : passe par configure_steps (meme reglage que l'ecran des etapes, ordre garde).
    Module facultatif : PipelineSetting. Etape obligatoire ou prevue : refusee.
    """
    from production.pipeline import BY_CODE, Kind
    from production.selectors import step_catalog

    codes = [s["code"] for s in steps]
    if not steps:
        raise ValidationError({"steps": ["Aucun changement."]})
    if len(set(codes)) != len(codes):
        raise ValidationError({"steps": ["Une même étape apparaît deux fois."]})
    unknown = [c for c in codes if c not in BY_CODE]
    if unknown:
        raise ValidationError({"steps": [f"Étape inconnue : {', '.join(unknown)}."]})
    locked = [BY_CODE[c]["label"] for c in codes if BY_CODE[c]["kind"] in (Kind.OBLIGATOIRE, Kind.PREVU)]
    if locked:
        raise ValidationError({"steps": [f"Étape non modifiable (toujours active ou pas encore construite) : "
                                         f"{', '.join(locked)}."]})

    wanted = {s["code"]: bool(s["is_active"]) for s in steps}
    production = {c: a for c, a in wanted.items() if BY_CODE[c]["kind"] == Kind.TRANSFORMATION}
    if production:
        rows = step_catalog()
        configure_steps(tenant_id=tenant_id, user=user, steps=[
            {"code": r["code"], "is_active": production.get(r["code"], r["is_active"])} for r in rows
        ])
    existing = {p.code: p for p in PipelineSetting.objects.select_for_update()}
    for code, is_active in wanted.items():
        if BY_CODE[code]["kind"] != Kind.MODULE:
            continue
        setting = existing.get(code)
        if setting is None:
            setting = PipelineSetting.objects.create(tenant_id=tenant_id, code=code, is_active=is_active)
            record_audit(tenant_id=tenant_id, user=user, action="create", entity=setting,
                         new_values={"code": code, "is_active": is_active})
        elif setting.is_active != is_active:
            old = {"code": code, "is_active": setting.is_active}
            setting.is_active = is_active
            setting.save(update_fields=["is_active", "updated_at"])
            record_audit(tenant_id=tenant_id, user=user, action="update", entity=setting, old_values=old,
                         new_values={"code": code, "is_active": is_active})
    publish_event(tenant_id=tenant_id, event_type="production.pipeline_configured", payload={"changes": wanted})


# Arrets de ligne ------------------------------------------------------------------

FUTURE_TOLERANCE = datetime.timedelta(minutes=5)


def _stop_values(stop):
    return {
        "equipment_id": str(stop.equipment_id), "cause_code": stop.cause_code, "comment": stop.comment,
        "started_at": stop.started_at.isoformat(), "ended_at": stop.ended_at.isoformat() if stop.ended_at else None,
        "cancel_reason_code": stop.cancel_reason_code, "shift_code": stop.shift_code,
    }


def _check_not_future(value, field):
    if value > timezone.now() + FUTURE_TOLERANCE:
        raise ValidationError({field: ["Cette heure est dans le futur."]})


def _check_overlap(stop_equipment_id, started_at, ended_at, exclude_id=None):
    """Un equipement n'a qu'un arret a la fois (deux arrets ne se chevauchent pas, un seul en cours)."""
    qs = LineStop.objects.filter(equipment_id=stop_equipment_id, cancelled_at__isnull=True)
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    if ended_at is None and qs.filter(ended_at__isnull=True).exists():
        raise ValidationError({"equipment": ["Cet équipement a déjà un arrêt en cours : terminez-le d'abord."]})
    upper = ended_at or timezone.now() + FUTURE_TOLERANCE
    clash = qs.filter(started_at__lt=upper).filter(models.Q(ended_at__isnull=True) | models.Q(ended_at__gt=started_at))
    if clash.exists():
        raise ValidationError({"started_at": ["Un autre arrêt de cet équipement couvre déjà cette période."]})


@transaction.atomic
def declare_stop(*, tenant_id, user, equipment, cause_code, comment="", started_at=None, ended_at=None, shift=""):
    """Declare un arret : en cours (sans fin) ou deja termine (debut et fin). Cause dans la liste fermee."""
    cause_code, comment = lot_reasons.check(reasons.STOP_CAUSES, cause_code, comment, field="cause_code")
    if not equipment.is_active:
        raise ValidationError({"equipment": ["Cet équipement est désactivé."]})
    if user.site_id and equipment.site_id != user.site_id:
        raise ValidationError({"equipment": ["Cet équipement n'est pas sur votre site."]})
    started_at = started_at or timezone.now()
    _check_not_future(started_at, "started_at")
    if ended_at is not None:
        _check_not_future(ended_at, "ended_at")
        if ended_at < started_at:
            raise ValidationError({"ended_at": ["La fin doit être après le début."]})
    shift = resolve_shift(shift, started_at)
    # Verrou sur l'equipement : deux declarations simultanees du meme arret ne passent pas toutes les deux.
    Equipment.objects.select_for_update().filter(pk=equipment.pk).first()
    _check_overlap(equipment.pk, started_at, ended_at)
    stop = LineStop.objects.create(
        tenant_id=tenant_id, equipment=equipment, site=equipment.site, started_at=started_at, ended_at=ended_at,
        cause_code=cause_code, comment=comment, user=user, ended_by=user if ended_at else None, shift_code=shift,
    )
    record_audit(tenant_id=tenant_id, user=user, action="create", entity=stop, new_values=_stop_values(stop))
    publish_event(tenant_id=tenant_id, event_type="production.stop_declared",
                  payload={"stop_id": str(stop.id), "equipment_id": str(equipment.id), "cause_code": cause_code,
                           "planned": cause_code in reasons.PLANNED_STOPS})
    return stop


def _open_stop(stop_id):
    stop = LineStop.objects.select_for_update().filter(pk=stop_id).first()
    if stop is None:
        raise NotFound("Arrêt introuvable.")
    if stop.cancelled_at is not None:
        raise ValidationError({"stop": ["Cet arrêt est annulé."]})
    return stop


@transaction.atomic
def end_stop(*, tenant_id, user, stop_id, ended_at=None):
    """Termine un arret en cours (une seule fois)."""
    stop = _open_stop(stop_id)
    if stop.ended_at is not None:
        raise ValidationError({"stop": ["Cet arrêt est déjà terminé."]})
    ended_at = ended_at or timezone.now()
    _check_not_future(ended_at, "ended_at")
    if ended_at < stop.started_at:
        raise ValidationError({"ended_at": ["La fin doit être après le début."]})
    old = _stop_values(stop)
    stop.ended_at, stop.ended_by = ended_at, user
    stop.save(update_fields=["ended_at", "ended_by", "updated_at"])
    record_audit(tenant_id=tenant_id, user=user, action="update", entity=stop, old_values=old,
                 new_values=_stop_values(stop))
    publish_event(tenant_id=tenant_id, event_type="production.stop_ended",
                  payload={"stop_id": str(stop.id), "equipment_id": str(stop.equipment_id)})
    return stop


@transaction.atomic
def cancel_stop(*, tenant_id, user, stop_id, reason_code, comment=""):
    """Annule un arret declare par erreur. La ligne reste, marquee annulee, et sort des calculs."""
    reason_code, comment = lot_reasons.check(reasons.STOP_CANCEL, reason_code, comment)
    stop = _open_stop(stop_id)
    old = _stop_values(stop)
    stop.cancelled_at, stop.cancelled_by = timezone.now(), user
    stop.cancel_reason_code, stop.cancel_comment = reason_code, comment
    stop.save(update_fields=["cancelled_at", "cancelled_by", "cancel_reason_code", "cancel_comment", "updated_at"])
    record_audit(tenant_id=tenant_id, user=user, action="cancel", entity=stop, old_values=old,
                 new_values={**_stop_values(stop),
                             "reason": lot_reasons.text(reasons.STOP_CANCEL, reason_code, comment)})
    publish_event(tenant_id=tenant_id, event_type="production.stop_cancelled",
                  payload={"stop_id": str(stop.id), "reason_code": reason_code})
    return stop


# Postes et passation ------------------------------------------------------------------------------------------

def resolve_shift(code, moment):
    """Poste d'une saisie : celui choisi (doit etre actif), sinon le poste actif qui contient ce moment."""
    from production.selectors import active_shifts, shift_at

    active = active_shifts()
    if not code:
        return shift_at(moment, active)
    if not active:
        raise ValidationError({"shift": ["Aucun poste n'est actif pour votre entreprise (réglage des postes)."]})
    if code not in {r["code"] for r in active}:
        raise ValidationError({"shift": ["Choisissez un poste actif de la liste."]})
    return code


def _shift_values(setting):
    return {"code": setting.code, "is_active": setting.is_active, "start": setting.start_time.strftime("%H:%M"),
            "end": setting.end_time.strftime("%H:%M")}


@transaction.atomic
def configure_shifts(*, tenant_id, user, shifts):
    """Active ou desactive des postes et regle leurs heures. `shifts` = liste de {"code", "is_active", "start",
    "end"} (heures facultatives : sans heure, celle deja reglee ou la valeur par defaut)."""
    codes = [s["code"] for s in shifts]
    if not shifts:
        raise ValidationError({"shifts": ["Aucun changement."]})
    if len(set(codes)) != len(codes):
        raise ValidationError({"shifts": ["Un même poste apparaît deux fois."]})
    unknown = [c for c in codes if c not in shift_catalog.BY_CODE]
    if unknown:
        raise ValidationError({"shifts": [f"Poste inconnu : {', '.join(unknown)}."]})
    existing = {s.code: s for s in ShiftSetting.objects.select_for_update()}
    changes = {}
    for row in shifts:
        code, item = row["code"], shift_catalog.BY_CODE[row["code"]]
        setting = existing.get(code)
        start = row.get("start") or (setting.start_time if setting else item["start"])
        end = row.get("end") or (setting.end_time if setting else item["end"])
        if start == end:
            raise ValidationError({"shifts": [f"{item['name']} : le début et la fin ne peuvent pas être égaux."]})
        is_active = bool(row["is_active"])
        if setting is None:
            setting = ShiftSetting.objects.create(tenant_id=tenant_id, code=code, is_active=is_active,
                                                  start_time=start, end_time=end)
            record_audit(tenant_id=tenant_id, user=user, action="create", entity=setting,
                         new_values=_shift_values(setting))
            changes[code] = _shift_values(setting)
            continue
        old = _shift_values(setting)
        setting.is_active, setting.start_time, setting.end_time = is_active, start, end
        if _shift_values(setting) != old:
            setting.save(update_fields=["is_active", "start_time", "end_time", "updated_at"])
            record_audit(tenant_id=tenant_id, user=user, action="update", entity=setting, old_values=old,
                         new_values=_shift_values(setting))
            changes[code] = _shift_values(setting)
    if changes:
        publish_event(tenant_id=tenant_id, event_type="production.shifts_configured", payload={"changes": changes})


MAX_POINTS = 20


def _clean_points(points):
    """Points codes de la passation. `points` = liste de {"code", "lot", "equipment", "comment"} (objets deja
    trouves par la vue). Renvoie les points a enregistrer, avec leur libelle."""
    if not points:
        raise ValidationError({"points": ["Ajoutez au moins un point (ou « Rien à signaler »)."]})
    if len(points) > MAX_POINTS:
        raise ValidationError({"points": [f"{MAX_POINTS} points au maximum."]})
    codes = [p["code"] for p in points]
    unknown = [c for c in codes if c not in shift_catalog.POINTS]
    if unknown:
        raise ValidationError({"points": ["Choisissez les points dans la liste."]})
    if shift_catalog.NOTHING in codes and len(codes) > 1:
        raise ValidationError({"points": ["« Rien à signaler » ne va pas avec d'autres points."]})
    cleaned = []
    for p in points:
        item = shift_catalog.POINTS[p["code"]]
        lot, equipment, comment = p.get("lot"), p.get("equipment"), (p.get("comment") or "").strip()
        if item["needs"] == "lot" and lot is None:
            raise ValidationError({"points": [f"{item['label']} : choisissez le lot."]})
        if item["needs"] == "equipment" and equipment is None:
            raise ValidationError({"points": [f"{item['label']} : choisissez l'équipement."]})
        if item["needs"] == "comment" and not comment:
            raise ValidationError({"points": ["« Autre » : précisez."]})
        if p["code"] == lot_reasons.OTHER:
            text = f"Autre : {comment}"
        else:
            target = (f"{equipment.code} ({equipment.name})" if equipment is not None else
                      lot.code if lot is not None else "")
            text = f"{item['label']} : {target}" if target else item["label"]
            if comment:
                text = f"{text}. {comment}"
        cleaned.append({
            "code": p["code"], "label": text, "comment": comment,
            "lot_id": str(lot.id) if lot is not None else None, "lot_code": lot.code if lot is not None else None,
            "equipment_id": str(equipment.id) if equipment is not None else None,
            "equipment_code": equipment.code if equipment is not None else None,
        })
    return cleaned


def _last_window(row, now):
    """Le dernier poste `row` commence (au plus tard maintenant)."""
    day = timezone.localdate(now)
    begin, end = shift_catalog.window(row["start_time"], row["end_time"], day)
    if begin > now:
        begin, end = shift_catalog.window(row["start_time"], row["end_time"], day - datetime.timedelta(days=1))
    return begin, end


@transaction.atomic
def create_handover(*, tenant_id, user, shift, points, shift_date=None, site=None):
    """Passation de poste : l'equipe sortante laisse des points codes, Tracalys joint le resume fige du poste."""
    from production.selectors import active_shifts, shift_summary

    row = next((r for r in active_shifts() if r["code"] == shift), None)
    if row is None:
        raise ValidationError({"shift": ["Choisissez un poste actif de la liste."]})
    now = timezone.now()
    if shift_date:
        begin, end = shift_catalog.window(row["start_time"], row["end_time"], shift_date)
        if begin > now:
            raise ValidationError({"shift_date": ["Ce poste n'a pas encore commencé."]})
    else:
        begin, end = _last_window(row, now)
    site = lots.default_site(site, user)
    for p in points:
        for obj in (p.get("lot"), p.get("equipment")):
            if obj is not None and user.site_id and obj.site_id != user.site_id:
                raise ValidationError({"points": [f"{obj.code} n'est pas sur votre site."]})
    cleaned = _clean_points(points)
    handover = ShiftHandover.objects.create(
        tenant_id=tenant_id, site=site, shift_code=shift, shift_label=row["label"], shift_start=begin,
        shift_end=end, points=cleaned, summary=shift_summary(start=begin, end=end, site_id=site.id if site else None,
                                                             now=now),
        user=user,
    )
    record_audit(tenant_id=tenant_id, user=user, action="create", entity=handover, new_values={
        "shift_code": shift, "shift_start": begin.isoformat(), "site_id": str(site.id) if site else None,
        "points": [p["code"] for p in cleaned],
    })
    publish_event(tenant_id=tenant_id, event_type="production.handover_created", payload={
        "handover_id": str(handover.id), "shift_code": shift, "site_id": str(site.id) if site else None,
        "points": [p["code"] for p in cleaned],
    })
    return handover


@transaction.atomic
def acknowledge_handover(*, tenant_id, user, handover_id):
    """L'equipe entrante prend connaissance de la passation : une seule fois, pas par son auteur."""
    # Table en insertion seule : pas de verrou (SELECT FOR UPDATE demande le droit de modifier). L'unicite de la
    # prise de connaissance tient a la contrainte de la base.
    handover = ShiftHandover.objects.get(pk=handover_id)
    if handover.user_id == user.id:
        raise ValidationError({"handover": ["Vous avez écrit cette passation : l'équipe suivante en prend "
                                            "connaissance."]})
    already = ValidationError({"handover": ["Cette passation a déjà été lue par l'équipe suivante."]})
    if HandoverAck.objects.filter(handover=handover).exists():
        raise already
    try:
        with transaction.atomic():
            ack = HandoverAck.objects.create(tenant_id=tenant_id, handover=handover, user=user)
    except IntegrityError:
        raise already
    record_audit(tenant_id=tenant_id, user=user, action="create", entity=ack,
                 new_values={"handover_id": str(handover.id)})
    publish_event(tenant_id=tenant_id, event_type="production.handover_acknowledged",
                  payload={"handover_id": str(handover.id)})
    return ack


# Fiche four (chariots) ------------------------------------------------------------------------------


def _trolley_values(t):
    return {
        "equipment_id": str(t.equipment_id), "lot_id": str(t.lot_id), "trolley_code": t.trolley_code,
        "tray_count": t.tray_count, "loaded_at": t.loaded_at.isoformat(), "temp_in_c": str(t.temp_in_c),
        "rh_in_pct": str(t.rh_in_pct), "unloaded_at": t.unloaded_at.isoformat() if t.unloaded_at else None,
        "temp_out_c": str(t.temp_out_c) if t.temp_out_c is not None else None,
        "rh_out_pct": str(t.rh_out_pct) if t.rh_out_pct is not None else None,
        "late_reason_code": t.late_reason_code,
    }


def _check_readings(temp, rh, suffix):
    errors = {}
    if temp is None or not (Decimal("-10") <= temp <= Decimal("150")):
        errors[f"temp_{suffix}_c"] = ["Température entre -10 et 150 °C."]
    if rh is None or not (Decimal("0") <= rh <= Decimal("100")):
        errors[f"rh_{suffix}_pct"] = ["Humidité relative entre 0 et 100 %."]
    if errors:
        raise ValidationError(errors)


@transaction.atomic
def load_trolley(*, tenant_id, user, equipment, lot, trolley_code, tray_count, temp_in_c, rh_in_pct, loaded_at=None,
                 late_reason_code="", late_comment=""):
    """Entree d'un chariot dans un four. Jamais deux fruits dans un meme four en meme temps (reponse du pilote)."""
    from production.pipeline import require_module

    require_module("releves_sechoir")
    code = " ".join((trolley_code or "").upper().split())
    errors = {}
    if not code:
        errors["trolley_code"] = ["Code du chariot obligatoire."]
    if not tray_count or tray_count <= 0:
        errors["tray_count"] = ["Nombre de claies : au moins 1."]
    if equipment.equipment_type != Equipment.Type.SECHOIR:
        errors["equipment"] = ["Choisissez un four ou séchoir."]
    elif not equipment.is_active:
        errors["equipment"] = ["Ce four est désactivé."]
    elif user.site_id and equipment.site_id != user.site_id:
        errors["equipment"] = ["Ce four n'est pas sur votre site."]
    if lot.article.article_type == Article.Type.EMBALLAGE:
        errors["lot"] = ["Un emballage ne passe pas au four."]
    elif lot.status != Lot.Status.DISPONIBLE:
        errors["lot"] = [f"Le lot {lot.code} est {lot.get_status_display().lower()}."]
    elif equipment.site_id and lot.site_id and lot.site_id != equipment.site_id:
        errors["lot"] = [f"Le lot {lot.code} n'est pas sur le site de ce four."]
    if errors:
        raise ValidationError(errors)
    _check_readings(temp_in_c, rh_in_pct, "in")
    loaded_at, late_reason_code, late_comment = lots.check_entry_time(loaded_at, late_reason_code, late_comment,
                                                                      field="loaded_at")
    # Verrou sur le four : deux entrees simultanees ne contournent pas la regle « un seul fruit ».
    Equipment.objects.select_for_update().filter(pk=equipment.pk).first()
    inside = DryerTrolley.objects.filter(equipment=equipment, unloaded_at__isnull=True, cancelled_at__isnull=True)
    other = inside.exclude(lot__article_id=lot.article_id).select_related("lot__article").first()
    if other is not None:
        raise ValidationError({"lot": [
            f"Le four {equipment.code} contient déjà {other.lot.article.name} (chariot {other.trolley_code}) : "
            "pas de mélange de fruits dans une charge. Sortez d'abord ce chariot."
        ]})
    if inside.filter(trolley_code=code).exists():
        raise ValidationError({"trolley_code": [f"Le chariot {code} est déjà dans le four {equipment.code}."]})
    trolley = DryerTrolley.objects.create(
        tenant_id=tenant_id, equipment=equipment, site=equipment.site or lot.site, lot=lot, trolley_code=code,
        tray_count=tray_count, loaded_at=loaded_at, temp_in_c=temp_in_c, rh_in_pct=rh_in_pct, user=user,
        late_reason_code=late_reason_code, late_comment=late_comment,
    )
    record_audit(tenant_id=tenant_id, user=user, action="create", entity=trolley, new_values=_trolley_values(trolley))
    publish_event(tenant_id=tenant_id, event_type="production.trolley_loaded", payload={
        "trolley_id": str(trolley.id), "equipment_id": str(equipment.id), "lot_id": str(lot.id)})
    return trolley


def _open_trolley(trolley_id):
    trolley = DryerTrolley.objects.select_for_update().filter(pk=trolley_id).first()
    if trolley is None:
        raise NotFound("Chariot introuvable.")
    if trolley.cancelled_at is not None:
        raise ValidationError({"trolley": ["Ce chariot est annulé."]})
    return trolley


@transaction.atomic
def unload_trolley(*, tenant_id, user, trolley_id, temp_out_c, rh_out_pct, unloaded_at=None):
    """Sortie d'un chariot (une seule fois), avec les releves de sortie."""
    trolley = _open_trolley(trolley_id)
    if trolley.unloaded_at is not None:
        raise ValidationError({"trolley": [f"Le chariot {trolley.trolley_code} est déjà sorti."]})
    _check_readings(temp_out_c, rh_out_pct, "out")
    unloaded_at = unloaded_at or timezone.now()
    _check_not_future(unloaded_at, "unloaded_at")
    if unloaded_at < trolley.loaded_at:
        raise ValidationError({"unloaded_at": ["La sortie doit être après l'entrée."]})
    old = _trolley_values(trolley)
    trolley.unloaded_at, trolley.unloaded_by = unloaded_at, user
    trolley.temp_out_c, trolley.rh_out_pct = temp_out_c, rh_out_pct
    trolley.save(update_fields=["unloaded_at", "unloaded_by", "temp_out_c", "rh_out_pct", "updated_at"])
    record_audit(tenant_id=tenant_id, user=user, action="update", entity=trolley, old_values=old,
                 new_values=_trolley_values(trolley))
    publish_event(tenant_id=tenant_id, event_type="production.trolley_unloaded", payload={
        "trolley_id": str(trolley.id), "equipment_id": str(trolley.equipment_id), "lot_id": str(trolley.lot_id)})
    return trolley


@transaction.atomic
def cancel_trolley(*, tenant_id, user, trolley_id, reason_code, comment=""):
    """Annule un chariot saisi par erreur. La ligne reste, marquee annulee."""
    reason_code, comment = lot_reasons.check(reasons.TROLLEY_CANCEL, reason_code, comment)
    trolley = _open_trolley(trolley_id)
    old = _trolley_values(trolley)
    trolley.cancelled_at, trolley.cancelled_by = timezone.now(), user
    trolley.cancel_reason_code, trolley.cancel_comment = reason_code, comment
    trolley.save(update_fields=["cancelled_at", "cancelled_by", "cancel_reason_code", "cancel_comment", "updated_at"])
    record_audit(tenant_id=tenant_id, user=user, action="cancel", entity=trolley, old_values=old,
                 new_values={**_trolley_values(trolley),
                             "reason": lot_reasons.text(reasons.TROLLEY_CANCEL, reason_code, comment)})
    publish_event(tenant_id=tenant_id, event_type="production.trolley_cancelled",
                  payload={"trolley_id": str(trolley.id), "reason_code": reason_code})
    return trolley
