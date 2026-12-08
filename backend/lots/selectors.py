"""Lectures des lots et recherches de tracabilite. La RLS de PostgreSQL filtre par client."""

from decimal import Decimal

from django.db import connection
from django.db.models import (
    F, BooleanField, Case, Count, DecimalField, Exists, IntegerField, OuterRef, Prefetch, Q, Subquery, Sum, Value, When,
)
from django.db.models.functions import Coalesce
from django.http import Http404

from catalog.models import Article, ListValue, Parcel, Partner
from core.sites import check_user_site, locked_site_id, on_user_site
from lots.models import ApprovalRequest, Downgrade, Lot, LotLink, Movement
from tenants.models import User

ZERO = Value(Decimal("0"), output_field=DecimalField(max_digits=18, decimal_places=3))
# Garde-fou contre une boucle de genealogie (ne devrait jamais arriver).
MAX_DEPTH = 20


def lots(*, article_id=None, status=None, search=None):
    qs = (
        Lot.objects.select_related("article", "supplier", "parcel", "site", "variety", "carrier")
        .annotate(balance=Coalesce(Sum("movements__quantity"), ZERO))
        .order_by("-created_at")
    )
    if article_id:
        qs = qs.filter(article_id=article_id)
    if status:
        qs = qs.filter(status=status)
    if search:
        qs = qs.filter(Q(code__icontains=search) | Q(supplier_lot_code__icontains=search))
    return qs


def lot_or_404(*, lot_id):
    """Lot, quel que soit le site : la fiche d'un lot fait partie de la tracabilite (toute l'entreprise)."""
    lot = lots().filter(pk=lot_id).first()
    if lot is None:  # inexistant OU appartenant a un autre client
        raise Http404
    return lot


def lot_to_act_on_or_404(*, user, lot_id):
    """Lot sur lequel l'utilisateur agit (blocage, controle, transfert, demande) : un lot d'un autre site est
    introuvable pour un utilisateur rattache a un site."""
    lot = lot_or_404(lot_id=lot_id)
    check_user_site(user, lot.site_id)
    return lot


def lot_balance(lot_id):
    return Movement.objects.filter(lot_id=lot_id).aggregate(total=Coalesce(Sum("quantity"), ZERO))["total"]


def movements_of(*, lot):
    return Movement.objects.filter(lot=lot).select_related("user", "partner").order_by("created_at", "id")


def movement_or_404(*, movement_id):
    movement = Movement.objects.select_related("lot").filter(pk=movement_id).first()
    if movement is None:
        raise Http404
    return movement


def find_origin_lots(*, lot_id=None, search=None):
    """Lot(s) de depart d'une recherche : par identifiant, ou par code interne / n° de lot fournisseur exact."""
    if lot_id:
        return list(lots().filter(pk=lot_id))
    return list(lots().filter(Q(code__iexact=search) | Q(supplier_lot_code__iexact=search)))


def _related_lot_ids(origin_ids, direction):
    """Requete recursive sur LotLink. direction = 'down' (enfants) ou 'up' (parents)."""
    start, follow = ("parent_lot_id", "child_lot_id") if direction == "down" else ("child_lot_id", "parent_lot_id")
    sql = f"""
        WITH RECURSIVE related(lot_id, depth) AS (
            SELECT {follow}, 1 FROM lots_lotlink WHERE {start} = ANY(%s::uuid[])
            UNION
            SELECT l.{follow}, r.depth + 1
            FROM lots_lotlink l JOIN related r ON l.{start} = r.lot_id
            WHERE r.depth < %s
        )
        SELECT lot_id, MIN(depth) FROM related GROUP BY lot_id
    """
    with connection.cursor() as cursor:
        cursor.execute(sql, [[str(i) for i in origin_ids], MAX_DEPTH])
        return {row[0]: row[1] for row in cursor.fetchall()}


def root_lot_ids(lot_ids):
    """Lots de depart (sans parent : receptions, le plus souvent) de chacun de ces lots. {lot_id: {racines}}.
    Un lot sans parent est sa propre racine."""
    result = {}
    for lot_id in lot_ids:
        ancestors = set(_related_lot_ids([lot_id], "up"))
        if not ancestors:
            result[lot_id] = {lot_id}
            continue
        with_parents = set(LotLink.objects.filter(child_lot_id__in=ancestors).values_list("child_lot_id", flat=True))
        result[lot_id] = ancestors - with_parents
    return result


def downstream(*, origins):
    """US-14 : lots produits a partir des lots d'origine, puis expeditions (clients, quantites, dates)."""
    depths = _related_lot_ids([o.id for o in origins], "down")
    found = list(lots().filter(pk__in=depths.keys()))
    for lot in found:
        lot.depth = depths[lot.id]
    all_ids = [o.id for o in origins] + [lot.id for lot in found]
    shipments = (
        Movement.objects.filter(lot_id__in=all_ids, movement_type=Movement.Type.EXPEDITION, reversed_by__isnull=True)
        .select_related("lot", "partner")
        .order_by("occurred_at")
    )
    return found, list(shipments)


def upstream(*, origins):
    """US-15 : lots de matieres entres dans les lots d'origine, avec leurs fournisseurs."""
    depths = _related_lot_ids([o.id for o in origins], "up")
    found = list(lots().filter(pk__in=depths.keys()))
    for lot in found:
        lot.depth = depths[lot.id]
    return found


def approval_requests(*, user, status=None):
    """Demandes de double validation. Un operateur ne voit que les siennes."""
    qs = ApprovalRequest.objects.select_related("lot__article", "requested_by", "decided_by").order_by("-created_at")
    if user.role == User.Role.OPERATEUR:
        qs = qs.filter(requested_by=user)
    if status:
        qs = qs.filter(status=status)
    return on_user_site(qs, user, "lot__site_id")


def approval_or_404(*, user, request_id):
    req = approval_requests(user=user).filter(pk=request_id).first()
    if req is None:
        raise Http404
    return req


# Ecran de reception ---------------------------------------------------------


def reception_articles():
    """Articles actifs, avec leurs conditionnements et varietes, pour la liste deroulante de l'ecran de reception."""
    varieties = ListValue.objects.filter(list_code=ListValue.List.VARIETE, is_active=True).order_by("label")
    return (
        Article.objects.filter(is_active=True)
        .prefetch_related("conversions", Prefetch("list_values", queryset=varieties, to_attr="active_varieties"))
        .order_by("article_type", "code")
    )


def reception_carriers():
    return ListValue.objects.filter(list_code=ListValue.List.TRANSPORTEUR, is_active=True).order_by("label")


def reception_suppliers():
    active = Parcel.objects.filter(is_active=True).order_by("code")
    return (
        Partner.objects.filter(is_supplier=True, is_active=True)
        .prefetch_related(Prefetch("parcels", queryset=active, to_attr="active_parcels"))
        .order_by("name")
    )


def recent_receptions(*, user, limit=50):
    """Dernieres receptions. Un operateur ne voit que les siennes, les seules qu'il peut annuler.

    `can_reverse` reprend les regles de services.reverse_movement : pas deja annulee, lot ni detruit ni
    utilise depuis (aucun autre mouvement, aucun lot fabrique a partir de lui).
    """
    others = (
        Movement.objects.filter(lot_id=OuterRef("lot_id")).exclude(pk=OuterRef("pk"))
        .values("lot_id").annotate(n=Count("id")).values("n")
    )
    reversal = Movement.objects.filter(reverses=OuterRef("pk"))
    qs = (
        Movement.objects.filter(movement_type=Movement.Type.RECEPTION)
        .select_related("lot__article", "lot__parcel", "lot__variety", "lot__carrier", "partner", "user")
        .annotate(
            pallet_count=Count("lot__pallets"),
            crate_count=Sum("lot__pallets__crate_count"),
            waste_kg=Sum("lot__pallets__waste_kg"),
            other_movements=Coalesce(Subquery(others, output_field=IntegerField()), 0),
            reversed=Exists(reversal),
            reversal_reason=Subquery(reversal.values("reason")[:1]),
            used_in_production=Exists(LotLink.objects.filter(parent_lot_id=OuterRef("lot_id"))),
        )
        .annotate(can_reverse=Case(
            When(Q(reversed=False, other_movements=0, used_in_production=False) & ~Q(lot__status=Lot.Status.DETRUIT),
                 then=Value(True)),
            default=Value(False), output_field=BooleanField(),
        ))
        .order_by("-created_at", "-id")
    )
    if user.role == User.Role.OPERATEUR:
        qs = qs.filter(user=user)
    return on_user_site(qs, user, "lot__site_id")[:limit]


# Rapport de rappel ------------------------------------------------------------


def find_recall_origins(*, search):
    """Point de depart d'un rappel : un code de lot (carton, palette), un n° de lot fournisseur, ou un n° de
    conteneur (tous les lots charges dedans)."""
    from shipping.models import ShipmentLine
    from shipping.services import normalize_container

    found = find_origin_lots(search=search)
    if found:
        return found, None
    container = normalize_container(search)
    lot_ids = list(
        ShipmentLine.objects.filter(shipment__container_number=container).values_list("lot_id", flat=True)
    ) if container else []
    return list(lots().filter(pk__in=lot_ids)), (container if lot_ids else None)


def last_quality_checks(lot_ids):
    from lots.models import QualityCheck

    latest = {}
    for check in QualityCheck.objects.filter(lot_id__in=lot_ids).order_by("lot_id", "-checked_at", "-created_at"):
        latest.setdefault(check.lot_id, check)
    return latest


def transfers(*, user=None, limit=100):
    """Transferts. Un utilisateur rattache a un site voit ceux qui partent de son site ou y arrivent."""
    from lots.models import LotTransfer

    qs = LotTransfer.objects.select_related("source_lot", "lot__article", "from_site", "to_site", "user")
    if locked_site_id(user):
        qs = qs.filter(Q(from_site_id=user.site_id) | Q(to_site_id=user.site_id))
    return qs.order_by("-occurred_at", "-created_at")[:limit]


def transferable_lots():
    """Lots qui peuvent changer d'usine : du stock, pas detruits (un lot bloque voyage avec son blocage)."""
    return lots().filter(balance__gt=0).exclude(status=Lot.Status.DETRUIT).order_by("site__name", "article__code", "code")


def quality_clearance(lot, _depth=0):
    """Le lot peut-il partir chez un client du point de vue qualite ? Retourne (ok, explication).
    L'explication est vide quand le lot a lui-meme un controle conforme.

    - Son dernier controle qualite decide s'il en a un.
    - Sinon, un lot ne d'un transfert partiel herite du controle du lot d'origine.
    - Sinon, une palette (palettisation) est controlee quand tous les cartons qui la composent le sont.
    """
    from lots.models import QualityCheck

    if _depth > 10:
        return False, f"Le lot {lot.code} n'a jamais été contrôlé."
    check = QualityCheck.objects.filter(lot=lot).order_by("-checked_at", "-created_at").first()
    if check is not None:
        if check.result == QualityCheck.Result.CONFORME:
            return True, ""
        return False, f"Le dernier contrôle qualité du lot {lot.code} est non conforme."
    transfer = lot.transfers_in.exclude(source_lot=lot).select_related("source_lot").first()
    if transfer is not None:
        ok, why = quality_clearance(transfer.source_lot, _depth + 1)
        return ok, (f"Contrôle du lot d'origine {transfer.source_lot.code}" if ok else why)
    run = getattr(lot, "production_run", None)
    if run is not None and run.step == "palettisation" and getattr(run, "cancellation", None) is None:
        inputs = [i.lot for i in run.inputs.select_related("lot__article")
                  if i.lot.article.article_type != Article.Type.EMBALLAGE]
        for child in inputs:
            ok, why = quality_clearance(child, _depth + 1)
            if not ok:
                return False, why
        if inputs:
            return True, "Palette : tous les cartons sont contrôlés"
    return False, f"Le lot {lot.code} n'a jamais été contrôlé : enregistrez d'abord un contrôle qualité."


def recall_report(*, origins):
    """Rappel depuis un carton, une palette ou un conteneur.

    1. Contenu : de quoi sont faits les lots de depart (remontee jusqu'aux receptions, parcelles, producteurs).
    2. Perimetre : tout ce qui a ete fabrique avec les memes matieres d'origine (le rappel prudent).
    3. Ou c'est : stock a bloquer, et expeditions (client, conteneur, document d'export).
    """
    from production.selectors import runs_using_lots
    from shipping.models import ShipmentLine

    contents = upstream(origins=origins)
    known = {lot.id: lot for lot in [*origins, *contents]}
    with_parents = set(LotLink.objects.filter(child_lot_id__in=known.keys()).values_list("child_lot_id", flat=True))
    roots = [lot for lot in known.values() if lot.id not in with_parents]
    # Les emballages restent dans le contenu, mais n'elargissent pas le perimetre (un lot de cartons vides
    # touche toutes les productions de la saison).
    scope = [lot for lot in roots if lot.article.article_type != Article.Type.EMBALLAGE]
    derived, _ = downstream(origins=scope)
    affected = {lot.id: lot for lot in [*scope, *derived]}
    for lot in [*origins, *contents]:
        if lot.article.article_type != Article.Type.EMBALLAGE:
            affected.setdefault(lot.id, lot)
    ids = list(affected.keys())

    movements = (
        Movement.objects.filter(lot_id__in=ids, movement_type=Movement.Type.EXPEDITION, reversed_by__isnull=True)
        .select_related("lot__article", "partner").order_by("occurred_at")
    )
    lines = {
        line.movement_id: line.shipment
        for line in ShipmentLine.objects.filter(movement__in=movements).select_related("shipment")
    }
    shipments = [(m, lines.get(m.id)) for m in movements]
    receptions = {
        m.lot_id: m for m in Movement.objects.filter(lot_id__in=[r.id for r in roots],
                                                     movement_type=Movement.Type.RECEPTION)
    }
    in_stock = [lot for lot in affected.values() if lot.balance > 0 and lot.status != Lot.Status.DETRUIT]
    return {
        "origins": origins,
        "contents": sorted(contents, key=lambda lot: (lot.depth, lot.code)),
        "roots": sorted(roots, key=lambda lot: lot.code),
        "receptions": receptions,
        "affected": sorted(affected.values(), key=lambda lot: lot.code),
        "in_stock": sorted(in_stock, key=lambda lot: lot.code),
        "runs": sorted(runs_using_lots(ids), key=lambda r: r.ended_at),
        "shipments": shipments,
        "quality": last_quality_checks(ids),
    }


# FEFO (premier perime, premier sorti) ---------------------------------------------------------------------------------

def fefo_candidates(*, article_id, site_id, today=None):
    """Lots utilisables d'un article a un site, du plus tot perime au plus tard : disponibles, avec du stock, date
    non depassee. Les lots sans date viennent en dernier."""
    from django.utils import timezone

    today = today or timezone.localdate()
    qs = lots(article_id=article_id, status=Lot.Status.DISPONIBLE).filter(balance__gt=0).filter(
        Q(expiry_date__isnull=True) | Q(expiry_date__gte=today))
    qs = qs.filter(site_id=site_id) if site_id else qs.filter(site__isnull=True)
    return qs.order_by(F("expiry_date").asc(nulls_last=True), "created_at")


def fefo_older_lot(lot, *, exclude=(), shipping=False):
    """Lot du meme article, au meme site, qui expire plus tot que `lot` et reste utilisable (None sinon). Les lots
    de `exclude` (pris dans la meme operation) ne comptent pas. Pour une expedition, un lot plus ancien qui n'a pas
    le feu vert qualite ne pouvait pas partir : il ne compte pas."""
    if lot.expiry_date is None:
        return None
    older = (fefo_candidates(article_id=lot.article_id, site_id=lot.site_id)
             .filter(expiry_date__lt=lot.expiry_date).exclude(pk=lot.pk).exclude(pk__in=list(exclude)))
    for candidate in older:
        if not shipping or quality_clearance(candidate)[0]:
            return candidate
    return None


def fefo_first_ids(lot_list):
    """Parmi des lots, ceux qu'il faut prendre en premier : le plus tot perime de chaque article et site (a egalite
    de date, tous)."""
    first = {}
    for lot in lot_list:
        if lot.expiry_date is None:
            continue
        key = (lot.article_id, lot.site_id)
        if key not in first or lot.expiry_date < first[key]:
            first[key] = lot.expiry_date
    return {lot.id for lot in lot_list if lot.expiry_date is not None
            and lot.expiry_date == first[(lot.article_id, lot.site_id)]}


def downgrades(*, user, limit=100):
    qs = Downgrade.objects.select_related("source_lot__article", "lot__article", "user").order_by("-occurred_at")
    return on_user_site(qs, user, "lot__site_id")[:limit]


def downgradable_lots(*, user):
    """Lots disponibles avec du stock, hors emballages et matieres premieres (des morceaux se declassent)."""
    qs = (
        lots().filter(status=Lot.Status.DISPONIBLE)
        .exclude(article__article_type__in=[Article.Type.EMBALLAGE, Article.Type.MATIERE])
        .filter(balance__gt=0)
    )
    return on_user_site(qs, user)[:300]


# Tri a la reception -----------------------------------------------------------------------------------------------

def reception_sorts(*, user, limit=100):
    from lots.models import ReceptionSort

    qs = ReceptionSort.objects.select_related(
        "source_lot__article", "source_lot__supplier", "source_lot__variety", "ripe_lot", "unripe_lot", "user",
    ).order_by("-occurred_at")
    return on_user_site(qs, user, "source_lot__site_id")[:limit]


def sortable_lots(*, user):
    """Lots recus (matiere premiere, sans lot parent) disponibles avec du stock : ce qui reste a trier."""
    qs = (
        lots().filter(status=Lot.Status.DISPONIBLE, article__article_type=Article.Type.MATIERE, balance__gt=0)
        .exclude(pk__in=LotLink.objects.values("child_lot_id"))
    )
    return on_user_site(qs, user)[:300]
