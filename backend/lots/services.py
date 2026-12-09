"""Regles metier des lots et mouvements. Toute ecriture passe par ici.

Regles du PRD appliquees : quantites en unite de base, decimal exact (3 decimales), jamais de stock
negatif, lot bloque ou perime ni consommable ni expediable, annulation = contre-mouvement avec motif.
"""

import datetime
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from audit.services import record_audit
from catalog.models import Article, ListValue, OrganicStatus
from events.services import publish_event
from lots import reasons, selectors
from lots.models import (
    ApprovalRequest, Downgrade, FefoDeviation, Lot, LotLink, LotTransfer, Movement, QualityCheck, ReceptionPallet,
    ReceptionSort,
)
from production.pipeline import module_active, require_module
from tenants.models import User

THOUSANDTH = Decimal("0.001")
# Au-dela, la saisie est « tardive » : motif obligatoire, signalee dans le bilan (proposition du 27/11/2026).
LATE_ENTRY_TOLERANCE = datetime.timedelta(hours=2)
FUTURE_TOLERANCE = datetime.timedelta(minutes=5)
DOUBLE_VALIDATED_TYPES = {Movement.Type.REBUT, Movement.Type.AJUSTEMENT, Movement.Type.DESTRUCTION}


def to_base_quantity(*, article, quantity, unit):
    """Convertit une quantite saisie (unite de base ou conditionnement de l'article) en unite de base."""
    if quantity <= 0:
        raise ValidationError({"quantity": ["La quantité doit être strictement positive."]})
    if unit == article.base_unit:
        factor = Decimal("1")
    else:
        conversion = article.conversions.filter(unit_name__iexact=unit).first()
        if conversion is None:
            raise ValidationError({"unit": [f"Unité « {unit} » inconnue pour l'article {article.code}."]})
        factor = conversion.factor
    base = quantity * factor
    if base != base.quantize(THOUSANDTH):
        # Pas d'arrondi dans le calcul (regle Unites du PRD) : on refuse plutot que d'arrondir.
        raise ValidationError({"quantity": ["La quantité convertie dépasse 3 décimales. Saisissez-la en unité de base."]})
    return base.quantize(THOUSANDTH)


def _over_stock_message(lot, balance):
    """Message de refus lisible : stock disponible avec l'unite de base de l'article (ex. « 700 unités »)."""
    amount = f"{balance.normalize():f}".replace(".", ",")
    unit = lot.article.get_base_unit_display()
    if lot.article.base_unit == "unite":
        unit = "unité" if balance <= 1 else "unités"
    return f"Quantité supérieure au stock du lot (stock disponible : {amount} {unit})."


def check_entry_time(occurred_at, late_reason_code="", late_comment="", field="occurred_at"):
    """Saisie au moment du geste. Renvoie (date reelle, code, commentaire).

    Sans date : l'heure du serveur. Date dans le futur : refusee. Date bien avant l'heure du serveur :
    la saisie est tardive, un motif code est exige et la saisie reste signalee.
    """
    now = timezone.now()
    if occurred_at is None:
        return now, "", ""
    if occurred_at > now + FUTURE_TOLERANCE:
        raise ValidationError({field: ["Date dans le futur : saisissez ce qui a déjà eu lieu."]})
    if now - occurred_at <= LATE_ENTRY_TOLERANCE:
        return occurred_at, "", ""
    if not late_reason_code:
        raise ValidationError({"late_reason_code": [
            "Saisie faite plus de 2 heures après le geste : choisissez le motif de la saisie tardive."
        ]})
    code, comment = reasons.check(reasons.LATE_ENTRY, late_reason_code, late_comment, field="late_reason_code")
    return occurred_at, code, comment


def is_late(*, occurred_at, created_at):
    return created_at - occurred_at > LATE_ENTRY_TOLERANCE


def default_site(site=None, user=None):
    """Site d'une saisie : celui de l'utilisateur rattache a un site (un autre est refuse), sinon celui choisi,
    sinon le seul site de l'entreprise. Obligatoire s'il y en a plusieurs."""
    from core.sites import entry_site
    from tenants.models import Site

    site = entry_site(user, site)
    if site is not None:
        return site
    sites = list(Site.objects.all()[:2])
    if len(sites) > 1:
        raise ValidationError({"site": ["Choisissez le site (usine)."]})
    return sites[0] if sites else None


def _next_lot_code(article, day):
    # Verrou sur l'article : deux receptions simultanees ne peuvent pas prendre le meme numero.
    Article.objects.select_for_update().get(pk=article.pk)
    prefix = f"{article.code}-{day:%y%m%d}-"
    n = Lot.objects.filter(code__startswith=prefix).count() + 1
    return f"{prefix}{n:02d}"


def _lock(lot_id):
    lot = Lot.objects.select_for_update().filter(pk=lot_id).first()
    if lot is None:
        raise ValidationError({"lot": ["Lot introuvable."]})
    return lot


def is_expired(lot, today=None):
    today = today or timezone.localdate()
    return lot.date_type == Lot.DateType.DLC and lot.expiry_date is not None and lot.expiry_date < today


def _lot_values(lot):
    return {
        "code": lot.code, "article_id": str(lot.article_id), "status": lot.status,
        "supplier_id": str(lot.supplier_id) if lot.supplier_id else None, "supplier_lot_code": lot.supplier_lot_code,
        "date_type": lot.date_type, "expiry_date": lot.expiry_date.isoformat() if lot.expiry_date else None,
        "block_code": lot.block_code, "block_reason": lot.block_reason, "organic_status": lot.organic_status,
        "parcel_id": str(lot.parcel_id) if lot.parcel_id else None, "site_id": str(lot.site_id) if lot.site_id else None,
        "variety_id": str(lot.variety_id) if lot.variety_id else None,
        "harvest_date": lot.harvest_date.isoformat() if lot.harvest_date else None,
        "truck_plate": lot.truck_plate, "carrier_id": str(lot.carrier_id) if lot.carrier_id else None,
        **({"caliber_id": str(lot.caliber_id)} if lot.caliber_id else {}),
    }


def _movement(*, tenant_id, user, lot, movement_type, quantity, partner=None, reason="", occurred_at=None, reverses=None,
              reason_code="", late_reason_code="", late_comment=""):
    movement = Movement.objects.create(
        tenant_id=tenant_id, lot=lot, movement_type=movement_type, quantity=quantity, partner=partner,
        reason=reason, reason_code=reason_code, occurred_at=occurred_at or timezone.now(), user=user, reverses=reverses,
        late_reason_code=late_reason_code, late_comment=late_comment,
    )
    record_audit(
        tenant_id=tenant_id, user=user, action="create", entity=movement,
        new_values={"lot_id": str(lot.id), "type": movement_type, "quantity": str(quantity), "reason": reason,
                    "partner_id": str(partner.id) if partner else None},
    )
    publish_event(
        tenant_id=tenant_id, event_type="movement.recorded",
        payload={"movement_id": str(movement.id), "lot_id": str(lot.id), "type": movement_type,
                 "quantity": str(quantity)},
    )
    return movement


# Creation de lots --------------------------------------------------------


@transaction.atomic
def create_lot(*, tenant_id, user, article, quantity, entry_type, supplier=None, supplier_lot_code="",
               date_type="", expiry_date=None, temperature_c=None, visual_ok=None, block_reason="", block_code="",
               occurred_at=None, organic_status="", parcel=None, site=None, late_reason_code="", late_comment="",
               variety=None, harvest_date=None, truck_plate="", carrier=None, caliber=None):
    """Brique commune : cree un lot et son mouvement d'entree (reception ou production)."""
    if entry_type not in (Movement.Type.RECEPTION, Movement.Type.PRODUCTION):
        raise ValidationError({"entry_type": ["Type d'entrée invalide."]})
    when = occurred_at or timezone.now()
    day = timezone.localtime(when).date() if isinstance(when, datetime.datetime) else when
    lot = Lot.objects.create(
        tenant_id=tenant_id, article=article, code=_next_lot_code(article, day), supplier=supplier,
        supplier_lot_code=supplier_lot_code, date_type=date_type if expiry_date else "", expiry_date=expiry_date,
        production_date=day, reception_temperature_c=temperature_c, reception_visual_ok=visual_ok,
        status=Lot.Status.BLOQUE if block_reason else Lot.Status.DISPONIBLE, block_reason=block_reason,
        block_code=(block_code or reasons.RECEPTION_NON_CONFORME) if block_reason else "",
        organic_status=organic_status, parcel=parcel, site=site, variety=variety, harvest_date=harvest_date,
        truck_plate=truck_plate, carrier=carrier, caliber=caliber,
    )
    _movement(
        tenant_id=tenant_id, user=user, lot=lot, movement_type=entry_type, quantity=quantity, partner=supplier,
        occurred_at=when, late_reason_code=late_reason_code, late_comment=late_comment,
    )
    record_audit(tenant_id=tenant_id, user=user, action="create", entity=lot, new_values=_lot_values(lot))
    publish_event(tenant_id=tenant_id, event_type="lot.created", payload={"lot_id": str(lot.id), "code": lot.code})
    if block_reason:
        publish_event(
            tenant_id=tenant_id, event_type="lot.blocked", payload={"lot_id": str(lot.id), "reason_code": lot.block_code}
        )
    return lot


@transaction.atomic
def receive_lot(*, tenant_id, user, article, supplier, supplier_lot_code="", quantity=None, unit="", date_type=None,
                expiry_date=None, visual_ok=True, temperature_c=None, reason_code="", comment="", occurred_at=None,
                parcel=None, organic_status="", site=None, late_reason_code="", late_comment="", variety=None,
                harvest_date=None, truck_plate="", carrier=None, pallets=None):
    """US-04 (partie API) : reception d'un lot fournisseur.

    Statut bio : recopie de la parcelle quand elle est choisie, sinon choisi a la reception. Sans objet pour
    un emballage. Variete, date de recolte, camion et pesee par palette : options activables (ecran Pipeline).
    Avec des palettes, la quantite du lot est calculee (fruits moins dechets, en kg).
    """
    errors = {}
    pallets = pallets or []
    extra = _check_reception_details(
        article=article, supplier=supplier, parcel=parcel, variety=variety, harvest_date=harvest_date,
        truck_plate=truck_plate, carrier=carrier, pallets=pallets, occurred_at=occurred_at, errors=errors,
    )
    if pallets and not errors.get("pallets"):
        computed = sum((p["fruit_weight_kg"] - p.get("waste_kg", 0) for p in pallets), Decimal("0"))
        if computed <= 0:
            errors["pallets"] = ["Les déchets égalent le poids des fruits : rien n'entre en stock."]
        elif quantity is not None and quantity != computed:
            errors["quantity"] = [f"Avec la pesée par palette, la quantité est calculée ({computed} kg) : "
                                  "ne la saisissez pas."]
        quantity, unit = computed, article.base_unit
    elif quantity is None:
        errors["quantity"] = ["Quantité obligatoire (ou pesée par palette)."]
    organic_status = organic_status or ""
    if article.article_type == Article.Type.EMBALLAGE:
        if parcel is not None:
            errors["parcel"] = ["Pas de parcelle pour un emballage."]
        organic_status = ""
    elif parcel is not None:
        if parcel.producer_id != supplier.id:
            errors["parcel"] = ["Cette parcelle n'appartient pas à ce fournisseur."]
        elif not parcel.is_active:
            errors["parcel"] = ["Cette parcelle est désactivée."]
        elif organic_status and organic_status != parcel.organic_status:
            errors["organic_status"] = ["Le statut bio vient de la parcelle : il ne se choisit pas à la réception."]
        organic_status = parcel.organic_status
    elif organic_status not in OrganicStatus.values:
        errors["organic_status"] = ["Choisissez le statut bio du lot (bio, en conversion ou conventionnel)."]
    if not supplier.is_supplier:
        errors["supplier"] = ["Ce partenaire n'est pas un fournisseur."]
    if not article.is_active:
        errors["article"] = ["Cet article est désactivé."]
    if article.article_type != Article.Type.EMBALLAGE and not expiry_date and not article.shelf_life_days:
        errors["expiry_date"] = ["DLC ou DDM obligatoire pour cet article (ou une durée de vie dans le référentiel)."]
    if expiry_date and not date_type:
        errors["date_type"] = ["Préciser s'il s'agit d'une DLC ou d'une DDM."]
    if article.storage in (Article.Storage.REFRIGERE, Article.Storage.CONGELE) and temperature_c is None:
        errors["temperature_c"] = ["Température à réception obligatoire pour un article réfrigéré ou congelé."]
    if not visual_ok and pallets and pallets[0].get("ripeness") and not errors.get("pallets"):
        errors["pallets"] = ["Réception non conforme : le lot naît bloqué et ne peut pas être trié. Enregistrez "
                             "les palettes sans maturité, puis triez à l'écran Tri après déblocage."]
    if not visual_ok and not reason_code:
        errors["reason_code"] = ["Motif obligatoire quand la réception n'est pas conforme."]
    if errors:
        raise ValidationError(errors)
    block_reason = ""
    if not visual_ok:
        reason_code, comment = reasons.check(reasons.RECEPTION, reason_code, comment)
        block_reason = f"{reasons.RECEPTION_PREFIX} : {reasons.text(reasons.RECEPTION, reason_code, comment)}"
    occurred_at, late_reason_code, late_comment = check_entry_time(occurred_at, late_reason_code, late_comment)
    site = default_site(site, user)
    if not expiry_date and article.shelf_life_days and article.article_type != Article.Type.EMBALLAGE:
        # Fruit frais sans date sur l'etiquette : DDM calculee depuis la duree de vie de l'article.
        expiry_date = timezone.localtime(occurred_at).date() + datetime.timedelta(days=article.shelf_life_days)
        date_type = Lot.DateType.DDM
    base_quantity = to_base_quantity(article=article, quantity=quantity, unit=unit or article.base_unit)
    lot = create_lot(
        tenant_id=tenant_id, user=user, article=article, quantity=base_quantity, entry_type=Movement.Type.RECEPTION,
        supplier=supplier, supplier_lot_code=supplier_lot_code, date_type=date_type or "", expiry_date=expiry_date,
        temperature_c=temperature_c, visual_ok=visual_ok,
        # Reception non conforme : le lot nait bloque (cycle de vie du PRD).
        block_reason=block_reason, block_code=reason_code if block_reason else "", occurred_at=occurred_at,
        organic_status=organic_status, parcel=parcel, site=site, late_reason_code=late_reason_code,
        late_comment=late_comment, **extra,
    )
    for number, p in enumerate(pallets, start=1):
        pallet = ReceptionPallet.objects.create(
            tenant_id=tenant_id, lot=lot, number=number, crate_count=p["crate_count"],
            pallet_tare_kg=p["pallet_tare_kg"], fruit_weight_kg=p["fruit_weight_kg"], waste_kg=p.get("waste_kg", 0),
            ripeness=p.get("ripeness") or "", rotten_kg=p.get("rotten_kg") or 0, damaged_kg=p.get("damaged_kg") or 0,
        )
        record_audit(tenant_id=tenant_id, user=user, action="create", entity=pallet, new_values={
            "lot_id": str(lot.id), "number": number, "crate_count": pallet.crate_count,
            "pallet_tare_kg": str(pallet.pallet_tare_kg), "fruit_weight_kg": str(pallet.fruit_weight_kg),
            "waste_kg": str(pallet.waste_kg), "ripeness": pallet.ripeness, "rotten_kg": str(pallet.rotten_kg),
            "damaged_kg": str(pallet.damaged_kg),
        })
    if pallets:
        publish_event(tenant_id=tenant_id, event_type="lot.pallets_weighed", payload={
            "lot_id": str(lot.id), "pallets": len(pallets), "crates": sum(p["crate_count"] for p in pallets),
            "waste_kg": str(sum((p.get("waste_kg", 0) for p in pallets), Decimal("0"))),
        })
    if pallets and pallets[0].get("ripeness"):
        _sort_pallets(tenant_id=tenant_id, user=user, lot=lot, pallets=pallets, occurred_at=occurred_at,
                      late_reason_code=late_reason_code, late_comment=late_comment)
    return lot


def _sort_pallets(*, tenant_id, user, lot, pallets, occurred_at, late_reason_code, late_comment):
    """Tri avant la pesee (reponse du proprietaire, 08/12/2026) : chaque palette pesee est deja triee. Les
    palettes mures forment le lot « murs », les pas mures le lot « pas murs », tous deux enfants du lot recu."""
    def net(kind):
        return sum((p["fruit_weight_kg"] - (p.get("waste_kg") or 0) for p in pallets if p["ripeness"] == kind),
                   Decimal("0"))

    values = {
        "ripe_quantity": net(ReceptionPallet.Ripeness.MUR), "unripe_quantity": net(ReceptionPallet.Ripeness.PAS_MUR),
        "rotten_quantity": sum((p.get("rotten_kg") or Decimal("0") for p in pallets), Decimal("0")),
        "damaged_quantity": sum((p.get("damaged_kg") or Decimal("0") for p in pallets), Decimal("0")),
    }
    _apply_sort(tenant_id=tenant_id, user=user, lot=lot, values=values, occurred_at=occurred_at,
                late_reason_code=late_reason_code, late_comment=late_comment, at_reception=True)


PLATE_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 -")
MAX_PALLETS = 60


def normalize_plate(plate):
    """Plaque en majuscules, espaces simples. Lettres, chiffres, espace et tiret seulement."""
    return " ".join((plate or "").upper().split())


def _check_reception_details(*, article, supplier, parcel, variety, harvest_date, truck_plate, carrier, pallets,
                             occurred_at, errors):
    """Options de reception (fiche papier du pilote, 05/12/2026). Chacune s'active par client (ecran Pipeline).

    Renvoie les champs a poser sur le lot. Les erreurs s'ajoutent a `errors` (tout est signale d'un coup).
    """
    is_packaging = article.article_type == Article.Type.EMBALLAGE
    # Code parcelle : facultatif par defaut. Option « obligatoire » : exige des qu'un producteur a des parcelles.
    if (parcel is None and not is_packaging and module_active("parcelle_obligatoire")
            and supplier.parcels.filter(is_active=True).exists()):
        errors["parcel"] = ["Choisissez la parcelle d'origine (obligatoire pour votre entreprise)."]

    varieties_on = module_active("variete_recolte")
    if (variety is not None or harvest_date is not None) and not varieties_on:
        errors["variety"] = ["« Variété et date de récolte » est désactivé pour votre entreprise (écran Pipeline)."]
    elif varieties_on and not is_packaging:
        has_varieties = ListValue.objects.filter(list_code=ListValue.List.VARIETE, article=article,
                                                 is_active=True).exists()
        if variety is not None and (variety.list_code != ListValue.List.VARIETE or variety.article_id != article.id):
            errors["variety"] = ["Cette variété n'est pas une variété de cet article."]
        elif variety is not None and not variety.is_active:
            errors["variety"] = ["Cette variété est désactivée."]
        elif variety is None and has_varieties:
            errors["variety"] = ["Choisissez la variété."]
        if harvest_date is None and has_varieties:
            errors["harvest_date"] = ["Date de récolte obligatoire pour un fruit."]
    elif variety is not None:
        errors["variety"] = ["Pas de variété pour un emballage."]
    if harvest_date is not None:
        received = timezone.localtime(occurred_at).date() if occurred_at else timezone.localdate()
        if harvest_date > received:
            errors["harvest_date"] = ["La récolte ne peut pas être après la réception."]

    truck_plate = normalize_plate(truck_plate)
    if (truck_plate or carrier is not None) and not module_active("camion_transporteur"):
        errors["truck_plate"] = ["« Camion et transporteur » est désactivé pour votre entreprise (écran Pipeline)."]
    else:
        if truck_plate and (len(truck_plate) < 2 or not set(truck_plate) <= PLATE_CHARS):
            errors["truck_plate"] = ["Plaque : lettres, chiffres, espaces et tirets seulement."]
        if carrier is not None and (carrier.list_code != ListValue.List.TRANSPORTEUR or not carrier.is_active):
            errors["carrier"] = ["Choisissez un transporteur actif de la liste."]

    if pallets:
        if not module_active("pesee_tare"):
            errors["pallets"] = ["« Pesée par palette » est désactivée pour votre entreprise (écran Pipeline)."]
        elif article.base_unit != Article.Unit.KG:
            errors["pallets"] = ["La pesée par palette se fait pour un article suivi en kg."]
        elif len(pallets) > MAX_PALLETS:
            errors["pallets"] = [f"{MAX_PALLETS} palettes au plus par livraison."]
        else:
            problems = []
            sorting = [p for p in pallets if p.get("ripeness")]
            split = [p for p in pallets if p.get("rotten_kg") or p.get("damaged_kg")]
            if (sorting or split) and not module_active("tri_entree"):
                problems.append("le tri à la réception est désactivé pour votre entreprise (écran Pipeline)")
            elif sorting and len(sorting) != len(pallets):
                problems.append("tri avant la pesée : indiquez la maturité de chaque palette")
            for n, p in enumerate(pallets, start=1):
                rotten, damaged = p.get("rotten_kg") or Decimal("0"), p.get("damaged_kg") or Decimal("0")
                if rotten or damaged:
                    if p.get("waste_kg") and p["waste_kg"] != rotten + damaged:
                        problems.append(f"palette {n} : déchets différents de pourris plus abîmés")
                    p["waste_kg"] = rotten + damaged
                waste = p.get("waste_kg") or Decimal("0")
                if p["crate_count"] <= 0:
                    problems.append(f"palette {n} : nombre de caisses à saisir")
                if p["pallet_tare_kg"] < 0:
                    problems.append(f"palette {n} : poids de la palette vide négatif")
                if p["fruit_weight_kg"] <= 0:
                    problems.append(f"palette {n} : poids des fruits à saisir")
                elif waste < 0 or waste > p["fruit_weight_kg"]:
                    problems.append(f"palette {n} : déchets entre 0 et le poids des fruits")
            if problems:
                errors["pallets"] = [", ".join(problems).capitalize() + "."]
    return {"variety": variety, "harvest_date": harvest_date, "truck_plate": truck_plate, "carrier": carrier}


# Sorties, blocage, annulation --------------------------------------------


@transaction.atomic
def record_exit(*, tenant_id, user, lot_id, movement_type, quantity, partner=None, reason="", occurred_at=None,
                late_reason_code="", late_comment="", fefo_exclude=()):
    """Brique commune des sorties (consommation, expedition, rebut...). Appelee par les futures US-07 et US-09."""
    if movement_type not in Movement.EXIT_TYPES:
        raise ValidationError({"movement_type": ["Type de sortie invalide."]})
    if quantity <= 0:
        raise ValidationError({"quantity": ["La quantité doit être strictement positive."]})
    lot = _lock(lot_id)
    if lot.status == Lot.Status.DETRUIT:
        raise ValidationError({"lot": [f"Le lot {lot.code} est détruit."]})
    # Un lot bloque ne part ni en production ni chez un client. Rebut et destruction restent possibles.
    if lot.status == Lot.Status.BLOQUE and movement_type not in (Movement.Type.REBUT, Movement.Type.DESTRUCTION):
        raise ValidationError({"lot": [f"Le lot {lot.code} est bloqué."]})
    if is_expired(lot) and movement_type in (Movement.Type.CONSOMMATION, Movement.Type.EXPEDITION):
        raise ValidationError({"lot": [f"Le lot {lot.code} est périmé (DLC dépassée)."]})
    balance = selectors.lot_balance(lot.id)
    if quantity > balance:
        raise ValidationError({"quantity": [_over_stock_message(lot, balance)]})
    if occurred_at is not None:
        entry = lot.movements.filter(movement_type__in=list(Movement.ENTRY_TYPES)).order_by("occurred_at").first()
        if entry is not None and occurred_at < entry.occurred_at:
            # Controle de coherence : on ne consomme ni n'expedie un lot avant qu'il existe.
            raise ValidationError({"occurred_at": [
                f"Le lot {lot.code} est entré le {timezone.localtime(entry.occurred_at):%d/%m/%Y à %H:%M} : "
                "il ne peut pas sortir avant."
            ]})
    movement = _movement(
        tenant_id=tenant_id, user=user, lot=lot, movement_type=movement_type, quantity=-quantity, partner=partner,
        reason=reason, occurred_at=occurred_at, late_reason_code=late_reason_code, late_comment=late_comment,
    )
    if movement_type in (Movement.Type.CONSOMMATION, Movement.Type.EXPEDITION):
        _check_fefo(tenant_id=tenant_id, lot=lot, movement=movement, exclude=fefo_exclude)
    if balance - quantity == 0:
        publish_event(tenant_id=tenant_id, event_type="lot.depleted", payload={"lot_id": str(lot.id)})
    return movement


def _check_fefo(*, tenant_id, lot, movement, exclude):
    """Trace l'ecart quand un lot plus tot perime restait utilisable (premier perime, premier sorti). Ne bloque pas
    : le lot plus ancien peut etre inaccessible ou promis a un client. Verifie au moment de la saisie."""
    older = selectors.fefo_older_lot(lot, exclude=exclude, shipping=movement.movement_type == Movement.Type.EXPEDITION)
    if older is None:
        return
    deviation = FefoDeviation.objects.create(
        tenant_id=tenant_id, movement=movement, lot=lot, older_lot=older,
        days_earlier=(lot.expiry_date - older.expiry_date).days,
    )
    publish_event(tenant_id=tenant_id, event_type="lot.fefo_bypassed", payload={
        "movement_id": str(movement.id), "lot_id": str(lot.id), "older_lot_id": str(older.id),
        "days_earlier": deviation.days_earlier})


@transaction.atomic
def block_lot(*, tenant_id, user, lot_id, reason_code, comment=""):
    """Blocage immediat, motif choisi dans une liste fermee (commentaire seulement pour « Autre »)."""
    reason_code, comment = reasons.check(reasons.BLOCK, reason_code, comment)
    lot = _lock(lot_id)
    if lot.status != Lot.Status.DISPONIBLE:
        raise ValidationError({"lot": [f"Le lot {lot.code} est déjà {lot.get_status_display().lower()}."]})
    old = _lot_values(lot)
    lot.status, lot.block_code = Lot.Status.BLOQUE, reason_code
    lot.block_reason = reasons.text(reasons.BLOCK, reason_code, comment)
    lot.save(update_fields=["status", "block_code", "block_reason", "updated_at"])
    record_audit(tenant_id=tenant_id, user=user, action="block", entity=lot, old_values=old, new_values=_lot_values(lot))
    publish_event(tenant_id=tenant_id, event_type="lot.blocked",
                  payload={"lot_id": str(lot.id), "reason_code": reason_code})
    return lot


@transaction.atomic
def reverse_movement(*, tenant_id, user, movement_id, reason_code, comment=""):
    """Annule un mouvement par un contre-mouvement lie, avec motif code. Jamais de modification ni de suppression."""
    reason_code, comment = reasons.check(reasons.REVERSAL, reason_code, comment)
    movement = Movement.objects.filter(pk=movement_id).first()
    if movement is None:
        raise ValidationError({"movement": ["Mouvement introuvable."]})
    lot = _lock(movement.lot_id)
    if movement.movement_type in DOUBLE_VALIDATED_TYPES:
        # Sinon une seule personne pourrait defaire ce que deux ont valide (US-20).
        raise ValidationError({"movement": [
            "Un rebut, un ajustement ou une destruction ne s'annule pas seul : faites une demande d'ajustement."
        ]})
    if lot.status == Lot.Status.DETRUIT:
        raise ValidationError({"movement": [f"Le lot {lot.code} est détruit."]})
    if movement.movement_type == Movement.Type.ANNULATION:
        raise ValidationError({"movement": ["Une annulation ne s'annule pas. Saisissez un nouveau mouvement."]})
    if movement.movement_type == Movement.Type.TRANSFERT:
        raise ValidationError({"movement": ["Un transfert ne s'annule pas : faites un transfert dans l'autre sens."]})
    if Movement.objects.filter(reverses=movement).exists():
        raise ValidationError({"movement": ["Ce mouvement est déjà annulé."]})
    if movement.movement_type in Movement.ENTRY_TYPES:
        # Une entree ne s'annule que si le lot n'a servi a rien depuis (cycle de vie du PRD).
        used = Movement.objects.filter(lot=lot).exclude(pk=movement.pk).exists()
        if used or LotLink.objects.filter(parent_lot=lot).exists():
            raise ValidationError({"movement": ["Le lot a déjà été utilisé : annulez d'abord les mouvements suivants."]})
    if selectors.lot_balance(lot.id) - movement.quantity < 0:
        raise ValidationError({"movement": ["Cette annulation rendrait le stock négatif."]})
    reversal = _movement(
        tenant_id=tenant_id, user=user, lot=lot, movement_type=Movement.Type.ANNULATION, quantity=-movement.quantity,
        partner=movement.partner, reason=reasons.text(reasons.REVERSAL, reason_code, comment), reason_code=reason_code,
        reverses=movement,
    )
    record_audit(
        tenant_id=tenant_id, user=user, action="cancel", entity=movement,
        old_values={"type": movement.movement_type, "quantity": str(movement.quantity)},
        new_values={"reversal_id": str(reversal.id), "reason_code": reason_code, "reason": reversal.reason},
    )
    publish_event(
        tenant_id=tenant_id, event_type="movement.reversed",
        payload={"movement_id": str(movement.id), "reversal_id": str(reversal.id)},
    )
    return reversal


# Transfert entre sites -----------------------------------------------------


def _transfer_values(t):
    return {
        "source_lot_id": str(t.source_lot_id), "lot_id": str(t.lot_id),
        "from_site_id": str(t.from_site_id) if t.from_site_id else None, "to_site_id": str(t.to_site_id),
        "quantity": str(t.quantity), "occurred_at": t.occurred_at.isoformat(), "late_reason_code": t.late_reason_code,
    }


@transaction.atomic
def transfer_lot(*, tenant_id, user, lot_id, to_site, quantity=None, unit=None, occurred_at=None,
                 late_reason_code="", late_comment=""):
    """Transfere tout ou partie d'un lot vers une autre usine. `quantity` vide = tout le stock.

    Le statut (bloque ou non), le statut bio, la parcelle et la date limite suivent le lot.
    """
    require_module("transfert")
    occurred_at, late_reason_code, late_comment = check_entry_time(occurred_at, late_reason_code, late_comment)
    lot = _lock(lot_id)
    if lot.status == Lot.Status.DETRUIT:
        raise ValidationError({"lot": [f"Le lot {lot.code} est détruit."]})
    if user.site_id and lot.site_id != user.site_id:
        raise ValidationError({"lot": [f"Le lot {lot.code} n'est pas sur votre site : son site l'envoie."]})
    if to_site is None:
        raise ValidationError({"to_site": ["Choisissez l'usine d'arrivée."]})
    if lot.site_id == to_site.id:
        raise ValidationError({"to_site": [f"Le lot {lot.code} est déjà à {to_site.name}."]})
    balance = selectors.lot_balance(lot.id)
    if balance <= 0:
        raise ValidationError({"lot": [f"Le lot {lot.code} n'a plus de stock."]})
    if quantity is None:
        base = balance
    else:
        base = to_base_quantity(article=lot.article, quantity=quantity, unit=unit or lot.article.base_unit)
        if base <= 0:
            raise ValidationError({"quantity": ["La quantité doit être strictement positive."]})
        if base > balance:
            raise ValidationError({"quantity": [_over_stock_message(lot, balance)]})
    entry = lot.movements.filter(movement_type__in=list(Movement.ENTRY_TYPES)).order_by("occurred_at").first()
    if entry is not None and occurred_at < entry.occurred_at:
        raise ValidationError({"occurred_at": [f"Le lot {lot.code} n'existait pas encore à cette date."]})
    from_site = lot.site
    if base == balance:
        old = _lot_values(lot)
        lot.site = to_site
        lot.save(update_fields=["site", "updated_at"])
        record_audit(tenant_id=tenant_id, user=user, action="update", entity=lot, old_values=old,
                     new_values=_lot_values(lot))
        arrived = lot
    else:
        day = timezone.localtime(occurred_at).date()
        arrived = Lot.objects.create(
            tenant_id=tenant_id, article=lot.article, code=_next_lot_code(lot.article, day), supplier=lot.supplier,
            supplier_lot_code=lot.supplier_lot_code, date_type=lot.date_type, expiry_date=lot.expiry_date,
            production_date=lot.production_date, reception_temperature_c=lot.reception_temperature_c,
            reception_visual_ok=lot.reception_visual_ok, status=lot.status, block_code=lot.block_code,
            block_reason=lot.block_reason, organic_status=lot.organic_status, parcel=lot.parcel, site=to_site,
            variety=lot.variety, harvest_date=lot.harvest_date, truck_plate=lot.truck_plate, carrier=lot.carrier,
        )
        record_audit(tenant_id=tenant_id, user=user, action="create", entity=arrived, new_values=_lot_values(arrived))
        late = {"late_reason_code": late_reason_code, "late_comment": late_comment}
        _movement(tenant_id=tenant_id, user=user, lot=lot, movement_type=Movement.Type.TRANSFERT, quantity=-base,
                  occurred_at=occurred_at, reason=f"Vers {to_site.name} (lot {arrived.code})", **late)
        _movement(tenant_id=tenant_id, user=user, lot=arrived, movement_type=Movement.Type.TRANSFERT, quantity=base,
                  occurred_at=occurred_at, reason=f"Depuis {from_site.name if from_site else 'sans site'} "
                  f"(lot {lot.code})", **late)
        link_lots(tenant_id=tenant_id, user=user, parent=lot, child=arrived)
    transfer = LotTransfer.objects.create(
        tenant_id=tenant_id, source_lot=lot, lot=arrived, from_site=from_site, to_site=to_site, quantity=base,
        occurred_at=occurred_at, user=user, late_reason_code=late_reason_code, late_comment=late_comment,
    )
    record_audit(tenant_id=tenant_id, user=user, action="create", entity=transfer, new_values=_transfer_values(transfer))
    publish_event(tenant_id=tenant_id, event_type="lot.transferred", payload={
        "transfer_id": str(transfer.id), "source_lot_id": str(lot.id), "lot_id": str(arrived.id),
        "to_site_id": str(to_site.id), "quantity": str(base),
    })
    return transfer


# Declassement ---------------------------------------------------------------


@transaction.atomic
def downgrade_lot(*, tenant_id, user, lot_id, target_article, quantity, reason_code, comment="", occurred_at=None,
                  late_reason_code="", late_comment=""):
    """Une partie d'un lot devient un autre produit (ex. mangue sechee en brisures). Le nouveau lot garde le statut
    bio, le site et la date limite du lot d'origine, et en est l'enfant dans la genealogie."""
    require_module("declassement")
    reason_code, comment = reasons.check(reasons.DOWNGRADE, reason_code, comment)
    occurred_at, late_reason_code, late_comment = check_entry_time(occurred_at, late_reason_code, late_comment)
    lot = _lock(lot_id)
    errors = {}
    if lot.article.article_type == Article.Type.EMBALLAGE:
        errors["lot"] = ["Un emballage ne se déclasse pas."]
    if user.site_id and lot.site_id != user.site_id:
        errors["lot"] = [f"Le lot {lot.code} n'est pas sur votre site."]
    if target_article.id == lot.article_id:
        errors["target_article"] = ["Choisissez un autre produit que celui du lot."]
    elif not target_article.is_active:
        errors["target_article"] = ["Ce produit est désactivé."]
    elif target_article.article_type in (Article.Type.EMBALLAGE, Article.Type.MATIERE):
        errors["target_article"] = ["Le produit déclassé est un semi-fini ou un produit fini."]
    elif target_article.base_unit != lot.article.base_unit:
        errors["target_article"] = [
            f"Le produit déclassé doit être suivi dans la même unité que le lot ({lot.article.get_base_unit_display()})."
        ]
    if quantity is None or quantity <= 0:
        errors["quantity"] = ["La quantité doit être strictement positive."]
    if errors:
        raise ValidationError(errors)
    quantity = to_base_quantity(article=lot.article, quantity=quantity, unit=lot.article.base_unit)
    label = reasons.text(reasons.DOWNGRADE, reason_code, comment)
    record_exit(tenant_id=tenant_id, user=user, lot_id=lot.id, movement_type=Movement.Type.CONSOMMATION,
                quantity=quantity, occurred_at=occurred_at, reason=f"Déclassement : {label}",
                late_reason_code=late_reason_code, late_comment=late_comment)
    new_lot = create_lot(
        tenant_id=tenant_id, user=user, article=target_article, quantity=quantity, entry_type=Movement.Type.PRODUCTION,
        date_type=lot.date_type, expiry_date=lot.expiry_date, occurred_at=occurred_at,
        organic_status=lot.organic_status, site=lot.site, late_reason_code=late_reason_code, late_comment=late_comment,
        variety=lot.variety, harvest_date=lot.harvest_date,
    )
    link_lots(tenant_id=tenant_id, user=user, parent=lot, child=new_lot)
    downgrade = Downgrade.objects.create(
        tenant_id=tenant_id, source_lot=lot, lot=new_lot, quantity=quantity, reason_code=reason_code, comment=comment,
        occurred_at=occurred_at, user=user, late_reason_code=late_reason_code, late_comment=late_comment,
    )
    record_audit(tenant_id=tenant_id, user=user, action="create", entity=downgrade, new_values={
        "source_lot_id": str(lot.id), "lot_id": str(new_lot.id), "quantity": str(quantity),
        "reason_code": reason_code, "reason": label, "occurred_at": occurred_at.isoformat(),
    })
    publish_event(tenant_id=tenant_id, event_type="lot.downgraded", payload={
        "downgrade_id": str(downgrade.id), "source_lot_id": str(lot.id), "lot_id": str(new_lot.id),
        "quantity": str(quantity), "reason_code": reason_code,
    })
    return downgrade


# Controle qualite ---------------------------------------------------------


@transaction.atomic
def record_quality_check(*, tenant_id, user, lot_id, checks, moisture_pct=None, comment="", checked_at=None,
                         late_reason_code="", late_comment="", aw=None, ph=None):
    """Controle qualite d'un lot. Resultat deduit des criteres : un seul « nok » rend le lot non conforme,
    et un lot disponible non conforme est bloque dans la meme transaction.

    aw et pH (option activable) : mesures. Si l'article a une specification (aw ou pH maximum), le critere est
    deduit de la mesure, pas coche a la main."""
    checks = dict(checks)
    if (aw is not None or ph is not None or set(checks) & set(reasons.QUALITY_OPTION_CRITERIA)):
        require_module("aw_ph_durete", field="checks")
    if aw is not None and not (0 <= aw <= 1):
        raise ValidationError({"aw": ["aw entre 0 et 1."]})
    if ph is not None and not (0 <= ph <= 14):
        raise ValidationError({"ph": ["pH entre 0 et 14."]})
    spec = Lot.objects.select_related("article").filter(pk=lot_id).first()
    if spec is not None:
        if aw is not None and spec.article.aw_max is not None:
            checks["aw"] = "nok" if aw > spec.article.aw_max else "ok"
        if ph is not None and spec.article.ph_max is not None:
            checks["ph"] = "nok" if ph > spec.article.ph_max else "ok"
    unknown = sorted(set(checks) - set(reasons.QUALITY_CRITERIA))
    if unknown or not checks:
        raise ValidationError({"checks": ["Cochez au moins un critère de la liste."]})
    if any(v not in ("ok", "nok") for v in checks.values()):
        raise ValidationError({"checks": ["Chaque critère est « ok » (conforme) ou « nok » (non conforme)."]})
    if moisture_pct is not None and not (0 <= moisture_pct <= 100):
        raise ValidationError({"moisture_pct": ["Humidité entre 0 et 100 %."]})
    checked_at, late_reason_code, late_comment = check_entry_time(checked_at, late_reason_code, late_comment,
                                                                  field="checked_at")
    lot = _lock(lot_id)
    if lot.status == Lot.Status.DETRUIT:
        raise ValidationError({"lot": [f"Le lot {lot.code} est détruit."]})
    failed = [c for c, v in checks.items() if v == "nok"]
    result = QualityCheck.Result.NON_CONFORME if failed else QualityCheck.Result.CONFORME
    comment = (comment or "").strip()
    check = QualityCheck.objects.create(
        tenant_id=tenant_id, lot=lot, checks=checks, moisture_pct=moisture_pct, result=result, comment=comment,
        checked_at=checked_at, user=user, aw=aw, ph=ph,
    )
    record_audit(tenant_id=tenant_id, user=user, action="create", entity=check, new_values={
        "lot_id": str(lot.id), "result": result, "checks": checks,
        "moisture_pct": str(moisture_pct) if moisture_pct is not None else None, "comment": comment,
        "late_reason_code": late_reason_code, "aw": str(aw) if aw is not None else None,
        "ph": str(ph) if ph is not None else None,
    })
    publish_event(tenant_id=tenant_id, event_type="quality_check.recorded",
                  payload={"check_id": str(check.id), "lot_id": str(lot.id), "result": result})
    if failed and lot.status == Lot.Status.DISPONIBLE:
        old = _lot_values(lot)
        labels = ", ".join(reasons.QUALITY_CRITERIA[c].lower() for c in failed)
        lot.status, lot.block_code = Lot.Status.BLOQUE, reasons.QUALITY_BLOCK
        lot.block_reason = f"Contrôle qualité non conforme : {labels}"
        lot.save(update_fields=["status", "block_code", "block_reason", "updated_at"])
        record_audit(tenant_id=tenant_id, user=user, action="block", entity=lot, old_values=old,
                     new_values=_lot_values(lot))
        publish_event(tenant_id=tenant_id, event_type="lot.blocked",
                      payload={"lot_id": str(lot.id), "reason_code": reasons.QUALITY_BLOCK})
    return check


# Genealogie --------------------------------------------------------------


@transaction.atomic
def link_lots(*, tenant_id, user, parent, child):
    """Enregistre que `parent` entre dans la composition de `child`. Appele par la declaration de production."""
    if parent.pk == child.pk:
        raise ValidationError({"lot": ["Un lot ne peut pas entrer dans sa propre composition."]})
    link = LotLink.objects.create(tenant_id=tenant_id, parent_lot=parent, child_lot=child, user=user)
    record_audit(
        tenant_id=tenant_id, user=user, action="create", entity=link,
        new_values={"parent_lot_id": str(parent.id), "child_lot_id": str(child.id)},
    )
    publish_event(
        tenant_id=tenant_id, event_type="lot.linked",
        payload={"parent_lot_id": str(parent.id), "child_lot_id": str(child.id)},
    )
    return link


# Double validation (US-20) ---------------------------------------------------
# Matrice des droits du PRD : qui peut DEMANDER chaque action, qui peut VALIDER.
# Deblocage et destruction : la Qualite demande (cycle de vie du lot).

A = ApprovalRequest.Action
R = User.Role
# L'Admin (le patron) peut faire toute demande, mais elle repasse en double validation comme les autres.
# Il ne revient jamais sur une decision prise : on corrige par une nouvelle action tracee (decision du 26/11).
CAN_REQUEST = {
    A.RELEASE: {R.QUALITE, R.ADMIN},
    A.DESTROY: {R.QUALITE, R.ADMIN},
    A.SCRAP: {R.QUALITE, R.PRODUCTION, R.OPERATEUR, R.ADMIN},
    A.ADJUST: {R.QUALITE, R.PRODUCTION, R.ADMIN},
}
CAN_VALIDATE = {R.ADMIN, R.QUALITE, R.PRODUCTION}


def _approval_values(req):
    return {
        "action": req.action, "lot_id": str(req.lot_id), "quantity": str(req.quantity) if req.quantity is not None else None,
        "reason_code": req.reason_code, "comment": req.comment, "status": req.status,
        "decided_by": req.decided_by.username if req.decided_by_id else None,
        "decision_code": req.decision_code, "decision_comment": req.decision_comment,
    }


def _check_action_possible(*, lot, action, quantity):
    """Verifie que l'action a un sens sur le lot. Appelee a la demande ET a la validation (le stock a pu changer)."""
    if lot.status == Lot.Status.DETRUIT:
        raise ValidationError({"lot": [f"Le lot {lot.code} est détruit."]})
    if action in (A.RELEASE, A.DESTROY) and lot.status != Lot.Status.BLOQUE:
        raise ValidationError({"lot": [f"Le lot {lot.code} n'est pas bloqué : bloquez-le d'abord."]})
    if action == A.SCRAP:
        if quantity is None or quantity <= 0:
            raise ValidationError({"quantity": ["Quantité de rebut obligatoire et strictement positive."]})
    if action == A.ADJUST and (quantity is None or quantity == 0):
        raise ValidationError({"quantity": ["Quantité d'ajustement obligatoire, positive ou négative, non nulle."]})
    if quantity is not None and quantity != quantity.quantize(THOUSANDTH):
        raise ValidationError({"quantity": ["3 décimales au maximum."]})
    balance = selectors.lot_balance(lot.id)
    removed = quantity if action == A.SCRAP else (-quantity if action == A.ADJUST and quantity < 0 else 0)
    if removed > balance:
        raise ValidationError({"quantity": [_over_stock_message(lot, balance)]})


@transaction.atomic
def request_approval(*, tenant_id, user, lot_id, action, reason_code, comment="", quantity=None):
    if user.role not in CAN_REQUEST.get(action, set()):
        raise PermissionDenied("Votre rôle ne permet pas de demander cette action.")
    reason_code, comment = reasons.check(reasons.APPROVAL[action], reason_code, comment)
    lot = _lock(lot_id)
    if action in (A.RELEASE, A.DESTROY):
        quantity = None
    _check_action_possible(lot=lot, action=action, quantity=quantity)
    pending = ApprovalRequest.objects.filter(lot=lot, action=action, status=ApprovalRequest.Status.PENDING)
    if action in (A.RELEASE, A.DESTROY) and pending.exists():
        raise ValidationError({"lot": ["Une demande identique est déjà en attente pour ce lot."]})
    req = ApprovalRequest.objects.create(
        tenant_id=tenant_id, action=action, lot=lot, quantity=quantity, reason_code=reason_code, comment=comment,
        requested_by=user, requested_role=user.role,
    )
    record_audit(tenant_id=tenant_id, user=user, action="request", entity=req, new_values=_approval_values(req))
    publish_event(tenant_id=tenant_id, event_type="approval.requested",
                  payload={"approval_id": str(req.id), "action": action, "lot_id": str(lot.id)})
    return req


def _lock_pending(request_id):
    req = ApprovalRequest.objects.select_for_update().filter(pk=request_id).first()
    if req is None:
        raise ValidationError({"request": ["Demande introuvable."]})
    if req.status != ApprovalRequest.Status.PENDING:
        raise ValidationError({"request": [f"Cette demande est déjà {req.get_status_display().lower()}."]})
    return req


def _check_validator(req, user):
    if user.role not in CAN_VALIDATE:
        raise PermissionDenied("Votre rôle ne permet pas de valider une demande.")
    if req.requested_by_id == user.id:
        raise ValidationError({"request": ["Vous ne pouvez pas valider votre propre demande."]})
    if req.requested_role == user.role:
        raise ValidationError({"request": ["La validation doit venir d'un utilisateur d'un autre rôle que le demandeur."]})
    # Un lot ne se debloque jamais sans l'accord de la Qualite, qu'elle demande ou qu'elle valide.
    if req.action == A.RELEASE and R.QUALITE not in (req.requested_role, user.role):
        raise ValidationError({"request": ["Un déblocage demandé hors Qualité doit être validé par la Qualité."]})


def _decide(req, user, status, code="", comment=""):
    old = _approval_values(req)
    req.status, req.decided_by, req.decided_role = status, user, user.role
    req.decided_at, req.decision_code, req.decision_comment = timezone.now(), code, comment
    req.save(update_fields=["status", "decided_by", "decided_role", "decided_at", "decision_code",
                            "decision_comment", "movement", "updated_at"])
    return old


def approval_reason_text(req):
    return reasons.text(reasons.APPROVAL[req.action], req.reason_code, req.comment)


@transaction.atomic
def approve_request(*, tenant_id, user, request_id):
    """Valide la demande ET execute l'action, dans la meme transaction."""
    req = _lock_pending(request_id)
    _check_validator(req, user)
    lot = _lock(req.lot_id)
    _check_action_possible(lot=lot, action=req.action, quantity=req.quantity)
    # Le mouvement est enregistre au moment de la validation, donc au nom du validateur. Le demandeur
    # reste visible dans le motif et dans la demande liee.
    who, reason = user, f"{approval_reason_text(req)} (demandé par {req.requested_by.username})"
    if req.action == A.RELEASE:
        old = _lot_values(lot)
        lot.status, lot.block_code, lot.block_reason = Lot.Status.DISPONIBLE, "", ""
        lot.save(update_fields=["status", "block_code", "block_reason", "updated_at"])
        record_audit(tenant_id=tenant_id, user=user, action="release", entity=lot, old_values=old,
                     new_values=_lot_values(lot))
        publish_event(tenant_id=tenant_id, event_type="lot.released", payload={"lot_id": str(lot.id)})
    elif req.action == A.DESTROY:
        balance = selectors.lot_balance(lot.id)
        if balance > 0:
            req.movement = _movement(tenant_id=tenant_id, user=who, lot=lot, movement_type=Movement.Type.DESTRUCTION,
                                     quantity=-balance, reason=reason, reason_code=req.reason_code)
        old = _lot_values(lot)
        lot.status = Lot.Status.DETRUIT
        lot.save(update_fields=["status", "updated_at"])
        record_audit(tenant_id=tenant_id, user=user, action="destroy", entity=lot, old_values=old,
                     new_values=_lot_values(lot))
        publish_event(tenant_id=tenant_id, event_type="lot.destroyed", payload={"lot_id": str(lot.id)})
    elif req.action == A.SCRAP:
        req.movement = _movement(tenant_id=tenant_id, user=who, lot=lot, movement_type=Movement.Type.REBUT,
                                 quantity=-req.quantity, reason=reason, reason_code=req.reason_code)
    else:
        req.movement = _movement(tenant_id=tenant_id, user=who, lot=lot, movement_type=Movement.Type.AJUSTEMENT,
                                 quantity=req.quantity, reason=reason, reason_code=req.reason_code)
    if req.action in (A.SCRAP, A.ADJUST, A.DESTROY) and selectors.lot_balance(lot.id) == 0:
        publish_event(tenant_id=tenant_id, event_type="lot.depleted", payload={"lot_id": str(lot.id)})
    old = _decide(req, user, ApprovalRequest.Status.APPROVED)
    record_audit(tenant_id=tenant_id, user=user, action="approve", entity=req, old_values=old,
                 new_values=_approval_values(req))
    publish_event(tenant_id=tenant_id, event_type="approval.approved", payload={"approval_id": str(req.id)})
    return req


@transaction.atomic
def reject_request(*, tenant_id, user, request_id, reason_code, comment=""):
    reason_code, comment = reasons.check(reasons.REJECT, reason_code, comment)
    req = _lock_pending(request_id)
    _check_validator(req, user)
    old = _decide(req, user, ApprovalRequest.Status.REJECTED, reason_code, comment)
    record_audit(tenant_id=tenant_id, user=user, action="reject", entity=req, old_values=old,
                 new_values=_approval_values(req))
    publish_event(tenant_id=tenant_id, event_type="approval.rejected", payload={"approval_id": str(req.id)})
    return req


@transaction.atomic
def cancel_request(*, tenant_id, user, request_id):
    req = _lock_pending(request_id)
    if req.requested_by_id != user.id:
        raise PermissionDenied("Seul le demandeur peut annuler sa demande.")
    old = _approval_values(req)
    req.status = ApprovalRequest.Status.CANCELLED
    req.save(update_fields=["status", "updated_at"])
    record_audit(tenant_id=tenant_id, user=user, action="cancel", entity=req, old_values=old,
                 new_values=_approval_values(req))
    publish_event(tenant_id=tenant_id, event_type="approval.cancelled", payload={"approval_id": str(req.id)})
    return req


# Tri a la reception -----------------------------------------------------------------------------------------------

SORT_FIELDS = ("ripe_quantity", "unripe_quantity", "rotten_quantity", "damaged_quantity")


def _sort_values(s):
    return {
        "source_lot_id": str(s.source_lot_id),
        "ripe_lot_id": str(s.ripe_lot_id) if s.ripe_lot_id else None,
        "unripe_lot_id": str(s.unripe_lot_id) if s.unripe_lot_id else None,
        **{f: str(getattr(s, f)) for f in SORT_FIELDS},
        "occurred_at": s.occurred_at.isoformat(), "late_reason_code": s.late_reason_code,
        "at_reception": s.at_reception,
    }


@transaction.atomic
def sort_reception(*, tenant_id, user, lot_id, ripe_quantity=None, unripe_quantity=None, rotten_quantity=None,
                   damaged_quantity=None, occurred_at=None, late_reason_code="", late_comment=""):
    """Tri d'entree d'un lot recu (matiere premiere) : pourris et abimes ecartes, murs vers le lavage, pas murs
    vers le murissement. Les murs et les pas murs deviennent chacun un lot enfant du lot recu, meme article, meme
    statut bio, meme variete et date de recolte. Le reste non trie reste dans le lot recu (tri en plusieurs fois)."""
    require_module("tri_entree", field="lot")
    values = {f: v or Decimal("0") for f, v in zip(SORT_FIELDS, (ripe_quantity, unripe_quantity, rotten_quantity,
                                                                  damaged_quantity))}
    if any(v < 0 or v != v.quantize(THOUSANDTH) for v in values.values()):
        raise ValidationError({"ripe_quantity": ["Quantités positives, 3 décimales au maximum."]})
    total = sum(values.values(), Decimal("0"))
    if total == 0:
        raise ValidationError({"ripe_quantity": ["Saisissez au moins une quantité triée."]})
    occurred_at, late_reason_code, late_comment = check_entry_time(occurred_at, late_reason_code, late_comment)
    lot = _lock(lot_id)
    errors = {}
    if lot.article.article_type != Article.Type.MATIERE:
        errors["lot"] = ["Le tri à la réception porte sur un lot de matière première."]
    elif LotLink.objects.filter(child_lot=lot).exists():
        errors["lot"] = [f"Le lot {lot.code} vient déjà d'un tri ou d'une étape : triez le lot reçu."]
    if user.site_id and lot.site_id != user.site_id:
        errors["lot"] = [f"Le lot {lot.code} n'est pas sur votre site."]
    if errors:
        raise ValidationError(errors)
    return _apply_sort(tenant_id=tenant_id, user=user, lot=lot, values=values, occurred_at=occurred_at,
                       late_reason_code=late_reason_code, late_comment=late_comment)


def _apply_sort(*, tenant_id, user, lot, values, occurred_at, late_reason_code="", late_comment="",
                at_reception=False):
    """Brique commune du tri. Ecran Tri : tout ce qui est trie sort du lot recu. Tri saisi a la reception
    (tri avant la pesee) : pourris et abimes ne sont jamais entres dans le lot, seuls murs et pas murs en sortent."""
    total = sum(values.values(), Decimal("0"))
    kept = values["ripe_quantity"] + values["unripe_quantity"]
    unit = lot.article.get_base_unit_display()
    label = (f"Tri à la réception : {values['ripe_quantity']} {unit} mûrs, {values['unripe_quantity']} {unit} pas "
             f"mûrs, {values['rotten_quantity']} {unit} pourris, {values['damaged_quantity']} {unit} abîmés")
    if at_reception:
        label += " (pourris et abîmés écartés avant la pesée)"
    record_exit(tenant_id=tenant_id, user=user, lot_id=lot.id, movement_type=Movement.Type.CONSOMMATION,
                quantity=kept if at_reception else total, occurred_at=occurred_at, reason=label,
                late_reason_code=late_reason_code, late_comment=late_comment)
    children = {}
    for field in ("ripe_quantity", "unripe_quantity"):
        if values[field]:
            child = create_lot(
                tenant_id=tenant_id, user=user, article=lot.article, quantity=values[field],
                entry_type=Movement.Type.PRODUCTION, supplier=lot.supplier, supplier_lot_code=lot.supplier_lot_code,
                date_type=lot.date_type, expiry_date=lot.expiry_date, occurred_at=occurred_at,
                organic_status=lot.organic_status, parcel=lot.parcel, site=lot.site, late_reason_code=late_reason_code,
                late_comment=late_comment, variety=lot.variety, harvest_date=lot.harvest_date,
            )
            link_lots(tenant_id=tenant_id, user=user, parent=lot, child=child)
            children[field] = child
    row = ReceptionSort.objects.create(
        tenant_id=tenant_id, source_lot=lot, ripe_lot=children.get("ripe_quantity"),
        unripe_lot=children.get("unripe_quantity"), occurred_at=occurred_at, user=user, at_reception=at_reception,
        late_reason_code=late_reason_code, late_comment=late_comment, **values,
    )
    record_audit(tenant_id=tenant_id, user=user, action="create", entity=row, new_values=_sort_values(row))
    publish_event(tenant_id=tenant_id, event_type="lot.sorted", payload={
        "sort_id": str(row.id), "lot_id": str(lot.id), "at_reception": at_reception,
        **{f: str(v) for f, v in values.items()},
    })
    return row
