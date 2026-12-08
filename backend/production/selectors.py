"""Lectures de la production et du bilan matiere. La RLS de PostgreSQL filtre par client."""

from collections import OrderedDict
from decimal import Decimal

from django.db.models import Prefetch, Q
from django.http import Http404
from django.utils import timezone

from lots import reasons as lot_reasons
from lots import selectors as lot_selectors
from lots import services as lot_services
from lots.models import Lot, LotLink, Movement
from production.models import (
    DEFAULT_ACTIVE_STEPS,
    Equipment,
    LineStop,
    DryerTrolley,
    PipelineSetting,
    ProductionInput,
    ProductionRun,
    ProductRoute,
    RouteArticle,
    RouteStep,
    ShiftHandover,
    ShiftSetting,
    StepSetting,
)
from production import reasons
from production import shifts as shift_catalog_module
from production.services import yield_status

PCT = Decimal("0.01")


def step_catalog():
    """Toutes les etapes du catalogue avec le reglage de l'entreprise : actives d'abord, dans l'ordre choisi.

    Une etape sans reglage garde son etat par defaut et sa place dans le catalogue.
    """
    settings = {s.step: s for s in StepSetting.objects.all()}
    catalog = list(ProductionRun.Step.choices)
    rows = []
    for index, (code, label) in enumerate(catalog):
        setting = settings.get(code)
        if setting is None:
            rows.append({"code": code, "label": label, "is_active": code in DEFAULT_ACTIVE_STEPS,
                         "position": index})
        else:
            rows.append({"code": code, "label": label, "is_active": setting.is_active, "position": setting.position})
    return sorted(rows, key=lambda r: (not r["is_active"], r["position"]))


def active_steps():
    """Etapes proposees a la declaration, dans l'ordre choisi par l'entreprise."""
    return [r for r in step_catalog() if r["is_active"]]


def step_order():
    """Code d'etape vers sa place dans la liste de l'entreprise (actives d'abord)."""
    return {r["code"]: i for i, r in enumerate(step_catalog())}


def routes():
    """Parcours de l'entreprise, avec leurs etapes (dans l'ordre du parcours) et leurs articles."""
    order = step_order()
    labels = dict(ProductionRun.Step.choices)
    found = list(
        ProductRoute.objects.prefetch_related(
            Prefetch("steps", queryset=RouteStep.objects.all()),
            Prefetch("articles", queryset=RouteArticle.objects.select_related("article").order_by("article__code")),
        ).order_by("name")
    )
    for route in found:
        codes = _ordered([(s.step, s.position) for s in route.steps.all()], order)
        route.step_rows = [{"code": c, "label": labels.get(c, c)} for c in codes]
        route.article_rows = [{"id": ra.article_id, "code": ra.article.code, "name": ra.article.name}
                              for ra in route.articles.all()]
    return found


def route_or_404(*, route_id):
    route = next((r for r in routes() if r.id == route_id), None)
    if route is None:
        raise Http404
    return route


def route_steps_by_article():
    """Article (id) vers les etapes permises par son parcours actif, dans l'ordre du parcours.

    Un article absent du resultat n'a pas de parcours actif : il suit les etapes de l'entreprise.
    """
    order = step_order()
    steps = {}
    for route_id, step, position in RouteStep.objects.filter(route__is_active=True).values_list(
        "route_id", "step", "position"
    ):
        steps.setdefault(route_id, []).append((step, position))
    result = {}
    for route_id, article_id, name in RouteArticle.objects.filter(route__is_active=True).values_list(
        "route_id", "article_id", "route__name"
    ):
        result[article_id] = {"route": name, "route_id": str(route_id),
                              "steps": _ordered(steps.get(route_id, []), order)}
    return result


def active_routes():
    """Parcours actifs et leurs etapes dans l'ordre du parcours (ecran de declaration)."""
    return [{"id": str(r.id), "name": r.name, "steps": [s["code"] for s in r.step_rows]}
            for r in routes() if r.is_active]


def _ordered(pairs, order):
    """Etapes (code, position) dans l'ordre du parcours. A egalite (anciennes lignes), ordre de l'entreprise."""
    return [c for c, _ in sorted(pairs, key=lambda p: (p[1], order.get(p[0], len(order))))]


def pipeline():
    """Les 8 blocs du pipeline et leurs etapes, avec l'etat pour l'entreprise et le verrou (non modifiable)."""
    from production.pipeline import BLOCKS, CATALOG, Kind

    production = {r["code"]: r for r in step_catalog()}
    modules = dict(PipelineSetting.objects.values_list("code", "is_active"))
    blocks = {n: {"number": n, "label": label, "steps": []} for n, label in BLOCKS}
    for item in CATALOG:
        row = {"code": item["code"], "kind": item["kind"], "kind_label": Kind(item["kind"]).label,
               "path": item.get("path"), "phase": item.get("phase")}
        if item["kind"] == Kind.TRANSFORMATION:
            step = production[item["code"]]
            row.update(label=step["label"], is_active=step["is_active"], locked=False)
        elif item["kind"] == Kind.MODULE:
            row.update(label=item["label"], is_active=modules.get(item["code"], item.get("default", True)), locked=False)
        else:
            row.update(label=item["label"], is_active=item["kind"] == Kind.OBLIGATOIRE, locked=True)
        blocks[item["block"]]["steps"].append(row)
    return [blocks[n] for n, _ in BLOCKS]


def equipment_list(*, active=None, site_id=None):
    qs = Equipment.objects.select_related("site").order_by("code")
    if active is not None:
        qs = qs.filter(is_active=active)
    if site_id:
        qs = qs.filter(site_id=site_id)
    return qs


def equipment_or_404(*, equipment_id):
    equipment = equipment_list().filter(pk=equipment_id).first()
    if equipment is None:
        raise Http404
    return equipment


def runs(*, date_from=None, date_to=None, step=None, site_id=None, equipment_id=None, include_cancelled=True):
    inputs = ProductionInput.objects.select_related("lot__article", "lot__parcel").order_by("lot__code")
    qs = (
        ProductionRun.objects.select_related("equipment", "site", "output_lot__article", "output_lot__caliber", "user",
                                             "cancellation__user")
        .prefetch_related(Prefetch("inputs", queryset=inputs))
        .order_by("-ended_at", "-created_at")
    )
    if date_from:
        qs = qs.filter(ended_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(ended_at__date__lte=date_to)
    if step:
        qs = qs.filter(step=step)
    if site_id:
        qs = qs.filter(site_id=site_id)
    if equipment_id:
        qs = qs.filter(equipment_id=equipment_id)
    if not include_cancelled:
        qs = qs.filter(cancellation__isnull=True)
    return qs


def run_or_404(*, run_id):
    run = runs().filter(pk=run_id).first()
    if run is None:
        raise Http404
    return run


def decorate(run):
    """Ajoute rendement, ecart et saisie tardive, calcules (jamais stockes en double)."""
    run.yield_pct = (run.output_quantity * 100 / run.input_quantity).quantize(PCT) if run.input_quantity else None
    run.yield_status = yield_status(run)
    # Matiere qui n'est ni dans le produit ni dans les dechets declares : eau evaporee au sechage, ou perte
    # non expliquee aux autres etapes.
    run.unexplained_quantity = (
        run.input_quantity - run.output_quantity - run.waste_quantity if run.input_quantity else None
    )
    run.cancelled = getattr(run, "cancellation", None)  # RelatedObjectDoesNotExist herite d'AttributeError
    run.late = bool(run.late_reason_code) or lot_services.is_late(occurred_at=run.ended_at, created_at=run.created_at)
    return run


def material_balance(*, date_from=None, date_to=None, step=None, site_id=None):
    """Bilan matiere : chaque declaration avec son rendement, puis un total par etape.
    Les declarations annulees n'y entrent pas (leurs mouvements sont defaits)."""
    found = [decorate(r) for r in runs(date_from=date_from, date_to=date_to, step=step, site_id=site_id,
                                       include_cancelled=False)]
    totals = OrderedDict()
    for step_code, label in ProductionRun.Step.choices:
        rows = [r for r in found if r.step == step_code]
        if not rows:
            continue
        unit = rows[0].output_lot.article.base_unit
        same_unit = [r for r in rows if r.output_lot.article.base_unit == unit]
        inp = sum((r.input_quantity for r in same_unit), Decimal("0"))
        out = sum((r.output_quantity for r in same_unit), Decimal("0"))
        waste = sum((r.waste_quantity for r in same_unit), Decimal("0"))
        totals[step_code] = {
            "step": step_code, "step_label": label, "unit": unit, "runs": len(rows),
            "input_quantity": inp, "output_quantity": out, "waste_quantity": waste,
            "yield_pct": (out * 100 / inp).quantize(PCT) if inp else None,
            "deviations": sum(1 for r in rows if r.yield_status in ("bas", "haut")),
            "late_entries": sum(1 for r in rows if r.late),
        }
    return found, list(totals.values())


def production_options():
    """Ce qu'il faut pour declarer une etape : lots disponibles, articles produits, equipements."""
    available = [
        lot for lot in lot_selectors.lots(status=Lot.Status.DISPONIBLE).filter(balance__gt=0)
        if not lot_services.is_expired(lot)
    ]
    return available


def runs_using_lots(lot_ids):
    """Declarations qui ont produit l'un de ces lots (pour le rapport de rappel)."""
    return [decorate(r) for r in runs().filter(Q(output_lot_id__in=lot_ids))]


def mark_cancellable(found):
    """Une declaration s'annule tant que son lot produit n'a servi a rien (aucun autre mouvement, aucun enfant)."""
    ids = [r.output_lot_id for r in found]
    used = set(
        Movement.objects.filter(lot_id__in=ids).exclude(movement_type=Movement.Type.PRODUCTION)
        .values_list("lot_id", flat=True)
    ) | set(LotLink.objects.filter(parent_lot_id__in=ids).values_list("parent_lot_id", flat=True))
    for r in found:
        r.cancellable = r.cancelled is None and r.output_lot_id not in used
    return found


# Arrets de ligne ------------------------------------------------------------------


def line_stops(*, start=None, end=None, include_cancelled=True, equipment_id=None, site_id=None):
    """Arrets qui touchent la periode [start, end] (un arret en cours touche toujours le present)."""
    qs = LineStop.objects.select_related("equipment", "site", "user", "ended_by", "cancelled_by").order_by(
        "-started_at")
    if start is not None:
        qs = qs.filter(Q(ended_at__isnull=True) | Q(ended_at__gte=start))
    if end is not None:
        qs = qs.filter(started_at__lte=end)
    if not include_cancelled:
        qs = qs.filter(cancelled_at__isnull=True)
    if equipment_id:
        qs = qs.filter(equipment_id=equipment_id)
    if site_id:
        qs = qs.filter(site_id=site_id)
    return qs


def decorate_stop(stop, *, now=None, start=None, end=None):
    """Duree (en heures, bornee a la periode si elle est donnee), cause lisible, planifie ou non, en cours ou non."""
    now = now or timezone.now()
    stop.ongoing = stop.ended_at is None and stop.cancelled_at is None
    stop.planned = stop.cause_code in reasons.PLANNED_STOPS
    stop.cause_label = lot_reasons.text(reasons.STOP_CAUSES, stop.cause_code, stop.comment)
    finish = stop.ended_at or now
    begin = max(stop.started_at, start) if start else stop.started_at
    finish = min(finish, end) if end else finish
    stop.duration_hours = max(Decimal((finish - begin).total_seconds()) / Decimal(3600), Decimal("0"))
    stop.cancel_reason = (lot_reasons.text(reasons.STOP_CANCEL, stop.cancel_reason_code, stop.cancel_comment)
                          if stop.cancelled_at else "")
    return stop


def stop_or_404(*, stop_id):
    stop = line_stops().filter(pk=stop_id).first()
    if stop is None:
        raise Http404
    return decorate_stop(stop)


def product_names():
    """Article (id) vers le nom de son produit : le parcours ou il est rattache (« Mangue séchée »).

    Un article hors parcours est son propre produit (son nom).
    """
    return {a: name for a, name in RouteArticle.objects.values_list("article_id", "route__name")}


# Postes et passation ------------------------------------------------------------------------------------------

def shift_catalog():
    """Les postes du catalogue avec le reglage de l'entreprise (actif, heures). Sans reglage : inactif, heures par
    defaut."""
    settings = {s.code: s for s in ShiftSetting.objects.all()}
    rows = []
    for item in shift_catalog_module.CATALOG:
        setting = settings.get(item["code"])
        start = setting.start_time if setting else item["start"]
        end = setting.end_time if setting else item["end"]
        rows.append({
            "code": item["code"], "name": item["name"], "is_active": bool(setting and setting.is_active),
            "start": start.strftime("%H:%M"), "end": end.strftime("%H:%M"), "start_time": start, "end_time": end,
            "label": shift_catalog_module.label(item["code"], start, end),
            "default_hours": start == item["start"] and end == item["end"],
        })
    return rows


def active_shifts():
    return [r for r in shift_catalog() if r["is_active"]]


def shift_labels():
    """Code -> libelle avec heures, pour tous les postes (meme inactifs : une ancienne declaration garde le sien)."""
    return {r["code"]: r["label"] for r in shift_catalog()}


def shift_at(moment, active=None):
    """Premier poste actif (ordre du catalogue) dont les heures contiennent ce moment. "" sans poste actif."""
    local = timezone.localtime(moment).time()
    for row in active if active is not None else active_shifts():
        if shift_catalog_module.contains(row["start_time"], row["end_time"], local):
            return row["code"]
    return ""


def options_shifts(now=None):
    """Postes actifs pour une liste deroulante, et celui de maintenant (pre-rempli)."""
    active = active_shifts()
    return ([{"code": r["code"], "label": r["label"]} for r in active],
            shift_at(now or timezone.now(), active))


def handovers(*, site_id=None, limit=50):
    qs = ShiftHandover.objects.select_related("site", "user", "ack__user").order_by("-created_at")
    if site_id:
        qs = qs.filter(site_id=site_id)
    return qs[:limit]


def handover_or_404(*, handover_id, user=None):
    found = ShiftHandover.objects.select_related("site", "user", "ack__user").filter(pk=handover_id).first()
    if found is None or (user is not None and user.site_id and found.site_id != user.site_id):
        raise Http404
    return found


def shift_summary(*, start, end, site_id=None, now=None):
    """Resume d'un poste, fige dans la passation : ce qui a ete declare pendant le poste et l'etat au moment de la
    passation (arrets en cours, lots bloques, actions ouvertes)."""
    from actions.models import Action

    now = now or timezone.now()
    found = runs(site_id=site_id, include_cancelled=False).filter(ended_at__gte=start, ended_at__lt=end)
    by_step = OrderedDict()
    for run in found:
        row = by_step.setdefault(run.step, {"step": run.step, "label": run.get_step_display(), "count": 0,
                                            "kg": Decimal("0"), "unit": run.output_lot.article.base_unit})
        row["count"] += 1
        row["kg"] += run.output_quantity
    stops = [decorate_stop(s, now=now, start=start, end=min(end, now))
             for s in line_stops(start=start, end=end, include_cancelled=False, site_id=site_id)]
    ongoing = [decorate_stop(s, now=now) for s in line_stops(include_cancelled=False, site_id=site_id)
               .filter(ended_at__isnull=True, started_at__lte=now)]
    blocked = Lot.objects.filter(status=Lot.Status.BLOQUE).order_by("code")
    if site_id:
        blocked = blocked.filter(site_id=site_id)
    actions = Action.objects.filter(status__in=[Action.Status.OUVERTE, Action.Status.EN_COURS])
    if site_id:
        actions = actions.filter(Q(line_stop__site_id=site_id) | Q(equipment__site_id=site_id) |
                                 Q(lot__site_id=site_id) |
                                 Q(line_stop__isnull=True, equipment__isnull=True, lot__isnull=True))
    blocked_codes = list(blocked.values_list("code", flat=True)[:21])
    return {
        "window": {"start": timezone.localtime(start).isoformat(), "end": timezone.localtime(end).isoformat()},
        "runs": {"count": sum(r["count"] for r in by_step.values()),
                 "by_step": [{**r, "kg": str(r["kg"].quantize(Decimal("0.001")))} for r in by_step.values()]},
        "stops": {"count": len(stops),
                  "unplanned_hours": float(round(sum((s.duration_hours for s in stops if not s.planned),
                                                     Decimal("0")), 1))},
        "ongoing_stops": [{"equipment": s.equipment.code, "cause": s.cause_label,
                           "since": timezone.localtime(s.started_at).isoformat()} for s in ongoing],
        "blocked_lots": {"count": blocked.count(), "codes": blocked_codes[:20]},
        "open_actions": {"count": actions.count(),
                         "overdue": actions.filter(due_date__lt=timezone.localdate(now)).count()},
    }


def trolleys(*, user, day=None, equipment_id=None, open_only=False, lot_id=None):
    """Chariots de la fiche four : ceux d'un jour (entres ce jour-la ou encore dedans), d'un four, d'un lot."""
    from core.sites import on_user_site

    qs = DryerTrolley.objects.select_related("equipment", "lot__article", "site", "user", "unloaded_by")
    if day is not None:
        qs = qs.filter(Q(loaded_at__date=day) | Q(unloaded_at__isnull=True, cancelled_at__isnull=True,
                                                  loaded_at__date__lt=day))
    if equipment_id:
        qs = qs.filter(equipment_id=equipment_id)
    if lot_id:
        qs = qs.filter(lot_id=lot_id)
    if open_only:
        qs = qs.filter(unloaded_at__isnull=True, cancelled_at__isnull=True)
    return on_user_site(qs.order_by("equipment__code", "loaded_at"), user)


def trolley_or_404(*, trolley_id, user):
    trolley = trolleys(user=user).filter(pk=trolley_id).first()
    if trolley is None:
        raise Http404
    return trolley


# Registre de production ----------------------------------------------------------------------------------------

MAX_WALK = 30


def _register_runs(*, date_from, date_to, site_id):
    """Declarations qui donnent un produit fini pour la premiere fois (conditionnement le plus souvent) : un lot
    fini fait d'autres lots finis (palette de cartons) n'est pas une nouvelle ligne du registre."""
    found = runs(date_from=date_from, date_to=date_to, site_id=site_id, include_cancelled=False).filter(
        output_lot__article__article_type="fini").select_related("output_lot__article")
    rows = []
    for run in found:
        matter = [i for i in run.inputs.all() if i.lot.article.article_type != "emballage"]
        if matter and all(i.lot.article.article_type == "fini" for i in matter):
            continue
        rows.append(run)
    return rows


def _origins(found):
    """Pour chaque declaration, la matiere de depart qui y est entree, par lot d'origine (sans parent).

    On remonte la genealogie en partageant chaque lot au prorata : une declaration qui a produit 100 kg dont 40 kg
    ont servi ici apporte 40 % de chacun de ses lots consommes. Un transfert ou un declassement passe la quantite
    telle quelle au lot source. Retour : liste (par declaration) de {lot_id: quantite}."""
    from lots.models import Downgrade, LotTransfer, ReceptionSort

    result = [dict() for _ in found]
    frontier = []
    for index, run in enumerate(found):
        for i in run.inputs.all():
            if _counts(i.lot, run.output_lot.article):
                frontier.append((index, i.lot_id, i.quantity))
    for _ in range(MAX_WALK):
        if not frontier:
            break
        ids = {lot_id for _, lot_id, _ in frontier}
        producing = {
            r.output_lot_id: r for r in ProductionRun.objects.filter(output_lot_id__in=ids, cancellation__isnull=True)
            .select_related("output_lot__article").prefetch_related(
                Prefetch("inputs", queryset=ProductionInput.objects.select_related("lot__article")))
        }
        moved = {t.lot_id: t.source_lot_id for t in LotTransfer.objects.filter(lot_id__in=ids)
                 if t.source_lot_id != t.lot_id}
        moved.update({d.lot_id: d.source_lot_id for d in Downgrade.objects.filter(lot_id__in=ids)})
        for s in ReceptionSort.objects.filter(Q(ripe_lot_id__in=ids) | Q(unripe_lot_id__in=ids)):
            moved.update({child: s.source_lot_id for child in (s.ripe_lot_id, s.unripe_lot_id) if child})
        following = []
        for index, lot_id, amount in frontier:
            run = producing.get(lot_id)
            if run is not None and run.output_quantity:
                share = amount / run.output_quantity
                for i in run.inputs.all():
                    if _counts(i.lot, run.output_lot.article):
                        following.append((index, i.lot_id, i.quantity * share))
            elif lot_id in moved:
                following.append((index, moved[lot_id], amount))
            else:
                result[index][lot_id] = result[index].get(lot_id, Decimal("0")) + amount
        frontier = following
    return result


def _counts(lot, output_article):
    from production.services import counts_in_balance

    return counts_in_balance(lot, output_article)


def production_register(*, date_from=None, date_to=None, site_id=None):
    """Registre de production, comme le registre papier du pilote (08/12/2026) : une ligne par lot fini, avec ses
    lots matiere d'origine, le volume traite, le volume fini, l'ecart, les colis et les sachets.

    « Volume traite » : matiere de depart (reception) entree dans ce lot fini, calculee depuis la genealogie, pas
    saisie. « Ecart » = volume traite moins volume fini (eau evaporee et dechets). Rien n'est stocke en double."""
    found = _register_runs(date_from=date_from, date_to=date_to, site_id=site_id)
    origins = _origins(found)
    all_ids = {lot_id for o in origins for lot_id in o}
    roots = {lot.id: lot for lot in Lot.objects.filter(pk__in=all_ids).select_related("article", "supplier",
                                                                                       "variety")}
    rows = []
    for run, origin in zip(found, origins):
        treated = sum(origin.values(), Decimal("0")).quantize(Decimal("0.001"))
        out = run.output_quantity
        lot = run.output_lot
        rows.append({
            "run_id": run.id,
            "date": timezone.localtime(run.ended_at).date(),
            "step": run.step, "step_label": run.get_step_display(),
            "site_name": run.site.name if run.site_id else None,
            "article_code": lot.article.code, "article_name": lot.article.name,
            "unit": lot.article.base_unit,
            "organic_status": lot.organic_status,
            "caliber": lot.caliber.label if lot.caliber_id else None,
            "origins": [
                {"lot_id": roots[i].id, "code": roots[i].code, "supplier_lot_code": roots[i].supplier_lot_code,
                 "supplier": roots[i].supplier.name if roots[i].supplier_id else None,
                 "variety": roots[i].variety.label if roots[i].variety_id else None,
                 "date": roots[i].production_date, "quantity": q.quantize(Decimal("0.001"))}
                for i, q in sorted(origin.items(), key=lambda kv: roots[kv[0]].code) if i in roots
            ],
            "treated_quantity": treated, "output_quantity": out,
            "gap_quantity": (treated - out) if treated else None,
            "yield_pct": (out * 100 / treated).quantize(PCT) if treated else None,
            "lot_id": lot.id, "lot_code": lot.code,
            "package_count": run.package_count, "bag_count": run.bag_count,
            "bag_avg": (out / run.bag_count).quantize(Decimal("0.001")) if run.bag_count else None,
            "package_avg": (out / run.package_count).quantize(Decimal("0.001")) if run.package_count else None,
        })
    rows.sort(key=lambda r: (r["date"], r["lot_code"]))
    kg = [r for r in rows if r["unit"] == "kg"]
    treated = sum((r["treated_quantity"] for r in kg), Decimal("0"))
    out = sum((r["output_quantity"] for r in kg if r["treated_quantity"]), Decimal("0"))
    totals = {
        "rows": len(rows),
        "treated_quantity": treated,
        "output_quantity": sum((r["output_quantity"] for r in kg), Decimal("0")),
        "gap_quantity": treated - out if treated else None,
        "yield_pct": (out * 100 / treated).quantize(PCT) if treated else None,
        "package_count": sum(r["package_count"] or 0 for r in rows),
        "bag_count": sum(r["bag_count"] or 0 for r in rows),
    }
    return rows, totals


def _fr(value, decimals=3):
    if value is None:
        return ""
    return f"{Decimal(value):.{decimals}f}".replace(".", ",")


def register_csv(rows, totals):
    """Registre au format CSV pour Excel en francais (point-virgule, UTF-8 avec BOM, virgule decimale)."""
    import csv
    import io

    from catalog.models import OrganicStatus

    organic = dict(OrganicStatus.choices)
    out = io.StringIO()
    out.write("﻿")
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    writer.writerow(["Date de préparation", "N° lot MP", "N° lot fournisseur", "Produit", "Statut bio", "Calibre",
                     "Volume traité", "Volume produit fini", "Écart", "Rendement (%)", "Unité", "N° lot produit fini",
                     "Nbre colis", "Nbre sachets", "Poids moyen d'un sachet"])
    for r in rows:
        writer.writerow([
            r["date"].strftime("%d/%m/%Y"),
            " + ".join(o["code"] for o in r["origins"]),
            " + ".join(o["supplier_lot_code"] for o in r["origins"] if o["supplier_lot_code"]),
            f"{r['article_code']} {r['article_name']}", organic.get(r["organic_status"], ""), r["caliber"] or "",
            _fr(r["treated_quantity"]), _fr(r["output_quantity"]), _fr(r["gap_quantity"]), _fr(r["yield_pct"], 2),
            r["unit"], r["lot_code"], r["package_count"] or "", r["bag_count"] or "", _fr(r["bag_avg"]),
        ])
    writer.writerow([])
    writer.writerow(["Total (kg)", "", "", "", "", "", _fr(totals["treated_quantity"]), _fr(totals["output_quantity"]),
                     _fr(totals["gap_quantity"]), _fr(totals["yield_pct"], 2), "kg", "", totals["package_count"],
                     totals["bag_count"], ""])
    return out.getvalue()
