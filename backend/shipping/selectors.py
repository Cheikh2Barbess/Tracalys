"""Lectures des expeditions. La RLS de PostgreSQL filtre par client."""

from django.db.models import Prefetch
from django.http import Http404

from shipping.models import Shipment, ShipmentLine


def shipments(*, container=None, customer_id=None):
    lines = ShipmentLine.objects.select_related("lot__article", "movement").order_by("lot__code")
    qs = (
        Shipment.objects.select_related("customer", "site", "user")
        .prefetch_related(Prefetch("lines", queryset=lines))
        .order_by("-shipped_at", "-created_at")
    )
    if container:
        qs = qs.filter(container_number__icontains=container.replace(" ", ""))
    if customer_id:
        qs = qs.filter(customer_id=customer_id)
    return qs


def shipment_or_404(*, shipment_id):
    shipment = shipments().filter(pk=shipment_id).first()
    if shipment is None:
        raise Http404
    return shipment


def _day(value):
    return value.isoformat() if value else None


def trace_sheet(*, shipment, with_producers=False):
    """Fiche de tracabilite par lot pour le client (une expedition contient toujours plusieurs lots).

    Pour chaque lot expedie : produit, quantite, statut bio, date limite, dernier controle qualite (le sien ou celui
    d'un lot dont il est issu), etapes de fabrication, et origine (receptions : date, variete, recolte, parcelle).
    Le nom des producteurs n'apparait que si on le demande (donnee commerciale de l'entreprise).
    """
    from catalog.models import Article
    from lots import selectors as lot_selectors
    from lots.models import LotLink, Movement, QualityCheck
    from production.selectors import runs_using_lots

    sheets = []
    for line in shipment.lines.all():
        if hasattr(line.movement, "reversed_by"):
            continue  # ligne annulee : le lot n'est pas parti
        lot = lot_selectors.lots().filter(pk=line.lot_id).first()
        contents = [c for c in lot_selectors.upstream(origins=[lot])
                    if c.article.article_type != Article.Type.EMBALLAGE]
        family = [lot, *contents]
        ids = [x.id for x in family]
        with_parents = set(LotLink.objects.filter(child_lot_id__in=ids).values_list("child_lot_id", flat=True))
        roots = [x for x in family if x.id not in with_parents and x.id != lot.id]
        receptions = {m.lot_id: m.occurred_at for m in Movement.objects.filter(
            lot_id__in=[r.id for r in roots], movement_type=Movement.Type.RECEPTION)}
        depth = {lot.id: 0, **{c.id: c.depth for c in contents}}
        check = (QualityCheck.objects.filter(lot_id__in=ids, result=QualityCheck.Result.CONFORME)
                 .select_related("lot").order_by("checked_at"))
        # Le controle le plus proche du lot expedie (le sien d'abord), puis le plus recent.
        best = min(check, key=lambda c: (depth.get(c.lot_id, 99), -c.checked_at.timestamp()), default=None)
        runs = sorted(runs_using_lots(ids), key=lambda r: r.ended_at)
        origins = []
        for r in sorted(roots, key=lambda x: x.code):
            row = {
                "lot_code": r.code, "article_name": r.article.name, "organic_status": r.organic_status,
                "received_on": _day(receptions[r.id].date()) if r.id in receptions else None,
                "variety": r.variety.label if r.variety_id else None, "harvest_date": _day(r.harvest_date),
                "parcel_code": r.parcel.code if r.parcel_id else None,
                "parcel_locality": r.parcel.locality if r.parcel_id else None,
            }
            if with_producers:
                row["producer"] = r.supplier.name if r.supplier_id else None
            origins.append(row)
        harvests = sorted(r.harvest_date for r in roots if r.harvest_date)
        sheets.append({
            "lot_code": lot.code, "article_code": lot.article.code, "article_name": lot.article.name,
            "base_unit": lot.article.base_unit, "quantity": str(line.quantity), "organic_status": lot.organic_status,
            "date_type": lot.date_type, "expiry_date": _day(lot.expiry_date), "production_date": _day(lot.production_date),
            "quality": None if best is None else {
                "lot_code": best.lot.code, "checked_on": _day(best.checked_at.date()),
                "moisture_pct": str(best.moisture_pct) if best.moisture_pct is not None else None,
                "aw": str(best.aw) if best.aw is not None else None,
                "ph": str(best.ph) if best.ph is not None else None,
                "criteria": sorted(best.checks),
            },
            "steps": [{"step": r.get_step_display(), "ended_on": _day(r.ended_at.date()),
                       "equipment": r.equipment.code if r.equipment_id else None,
                       "lot_code": r.output_lot.code} for r in runs if getattr(r, "cancelled", None) is None],
            "origins": origins,
            "summary": {
                "producers": len({r.supplier_id for r in roots if r.supplier_id}),
                "parcels": len({r.parcel_id for r in roots if r.parcel_id}),
                "varieties": sorted({r.variety.label for r in roots if r.variety_id}),
                "harvest_from": _day(harvests[0]) if harvests else None,
                "harvest_to": _day(harvests[-1]) if harvests else None,
            },
        })
    return {
        "shipment": {
            "id": str(shipment.id), "shipped_on": _day(shipment.shipped_at.date()),
            "customer_name": shipment.customer.name, "customer_city": shipment.customer.city,
            "container_number": shipment.container_number, "seal_number": shipment.seal_number,
            "export_document_ref": shipment.export_document_ref, "bill_of_lading": shipment.bill_of_lading,
            "site_name": shipment.site.name if shipment.site_id else None,
        },
        "with_producers": with_producers,
        "lots": sheets,
    }
