"""Dossier de preuves d'audit (certification bio) : les enregistrements de Tracalys rassembles pour l'auditeur.

Ce n'est PAS un rapport d'audit. Les constats, la conclusion et la notation appartiennent a l'organisme
certificateur. Le dossier montre des faits saisis et des verifications calculees (ex. « 0 declaration melant bio et
non bio »), jamais un jugement. Ce que Tracalys ne gere pas encore est ecrit tel quel, jamais invente.

Six sections, sur une periode, un produit (parcours) et un site :
1. bilan matiere par article et statut bio, rendements par etape.
2. test de traçabilite chronometre sur un lot (amont jusqu'aux parcelles, aval jusqu'aux clients).
3. producteurs et parcelles.
4. separation bio : declarations, fiche four, nettoyages.
5. controles qualite (humidite, aw, pH) et analyses de laboratoire.
6. non-conformites, declassements, rebuts et actions correctives.

Les noms des producteurs sont remplaces par un numero, sauf demande expresse (comme la fiche client).
Multi-site : un compte rattache a un site ne voit que son site, sauf le test de traçabilite (comme le rappel).
"""

import datetime
import time
from collections import OrderedDict, defaultdict
from decimal import Decimal

from django.db.models import Q, Sum
from django.http import Http404
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from actions import reasons as action_reasons
from actions.models import Action
from catalog.models import Article, OrganicStatus, Parcel, Partner
from dashboard import charts as business_charts
from lots import reasons as lot_reasons
from lots import selectors as lot_selectors
from labo import selectors as lab_selectors
from labo.models import LabSample
from lots.models import ApprovalRequest, Downgrade, Lot, Movement, QualityCheck
from production import reasons as production_reasons
from production import selectors as production_selectors
from production.models import DryerTrolley, LineStop, ProductionInput, ProductionRun, ProductRoute, RouteArticle
from shipping.models import ShipmentLine
from tenants.models import Tenant

MAX_DAYS = 400
ORGANIC = dict(OrganicStatus.choices)
UNITS = dict(Article.Unit.choices)
NOT_A_REPORT = (
    "Ce dossier rassemble les enregistrements saisis dans Tracalys pour préparer une inspection. Ce n'est pas un "
    "rapport d'audit : les constats, la conclusion et la notation appartiennent à l'organisme certificateur."
)
# Ce que l'auditeur bio demande et que Tracalys ne gere pas encore. Ecrit dans le dossier, jamais invente.
MISSING = [
    {"code": "certificats", "section": "parcelles",
     "label": "Certificats des producteurs et dates de validité (certification de groupe, ICS)"},
    {"code": "detecteur_metaux", "section": "controles", "label": "Tests du détecteur de métaux"},
    {"code": "fiche_nettoyage", "section": "separation",
     "label": "Fiche de nettoyage dédiée (produit utilisé, vérification, visa). Seuls les arrêts « nettoyage » sont "
              "enregistrés"},
    {"code": "achats_ventes", "section": "bilan",
     "label": "Factures d'achat et de vente (hors périmètre d'un MES). Le bilan se fait en kilos, pas en montants"},
]


# Formats ---------------------------------------------------------------------------------------------------------

def num(value, decimals=1):
    """Nombre au format francais (espace pour les milliers, virgule decimale). Vide pour None."""
    if value is None:
        return ""
    q = Decimal(value).quantize(Decimal(1).scaleb(-decimals)) if decimals else Decimal(value).quantize(Decimal(1))
    text = f"{q:,.{decimals}f}".replace(",", " ").replace(".", ",")
    return text


def qty(value, unit):
    return f"{num(value)} {UNITS.get(unit, unit)}"


def day(value):
    if value is None:
        return ""
    if isinstance(value, datetime.datetime):
        value = timezone.localtime(value).date()
    return value.strftime("%d/%m/%Y")


def moment(value):
    return timezone.localtime(value).strftime("%d/%m/%Y %H:%M") if value else ""


def table(title, columns, rows, note=""):
    return {"title": title, "columns": columns, "rows": rows, "note": note}


def organic(code):
    return ORGANIC.get(code, "Non renseigné")


# Periode et perimetre ----------------------------------------------------------------------------------------------

def parse_period(date_from, date_to):
    """Dates incluses. Fin par defaut : aujourd'hui. Debut par defaut : 1er janvier de l'annee de fin."""
    today = timezone.localdate()
    end_day = date_to or today
    start_day = date_from or end_day.replace(month=1, day=1)
    if end_day > today:
        raise ValidationError({"date_to": ["La période ne peut pas finir après aujourd'hui."]})
    if start_day > end_day:
        raise ValidationError({"date_from": ["Le début de la période doit précéder la fin."]})
    if (end_day - start_day).days + 1 > MAX_DAYS:
        raise ValidationError({"date_from": [f"Période trop longue : {MAX_DAYS} jours au plus."]})
    tz = timezone.get_current_timezone()
    start = datetime.datetime.combine(start_day, datetime.time.min, tzinfo=tz)
    end = min(datetime.datetime.combine(end_day, datetime.time.max, tzinfo=tz), timezone.now())
    return start_day, end_day, start, end


class Scope:
    """Perimetre du dossier : periode, site (None = toute l'entreprise), produit (None = tous)."""

    def __init__(self, *, start_day, end_day, start, end, site=None, product=None, with_producers=False):
        self.start_day, self.end_day, self.start, self.end = start_day, end_day, start, end
        self.site, self.product, self.with_producers = site, product, with_producers
        self.articles = (set(RouteArticle.objects.filter(route=product).values_list("article_id", flat=True))
                         if product is not None else None)
        self._producers = None

    def lot_q(self, prefix=""):
        q = Q()
        if self.articles is not None:
            q &= Q(**{f"{prefix}article_id__in": self.articles})
        if self.site is not None:
            q &= Q(**{f"{prefix}site_id": self.site.id})
        return q

    def in_period(self, field):
        return Q(**{f"{field}__gte": self.start, f"{field}__lte": self.end})

    def producer(self, partner):
        """Nom du producteur seulement sur demande. Sinon un numero stable (ordre de creation)."""
        if partner is None:
            return ""
        if self.with_producers:
            return partner.name
        if self._producers is None:
            ids = Partner.objects.filter(is_supplier=True).order_by("created_at", "id").values_list("id", flat=True)
            self._producers = {pid: f"Producteur {i:02d}" for i, pid in enumerate(ids, start=1)}
        return self._producers.get(partner.id, "Producteur")


def resolve_product(product_id):
    if not product_id:
        return None
    product = ProductRoute.objects.filter(pk=product_id).first()
    if product is None:
        raise Http404
    return product


def lot_id_from_code(code):
    """Lot du test de traçabilite tape par l'auditeur : code interne ou n° de lot fournisseur exact."""
    code = (code or "").strip()
    if not code:
        return None
    found = lot_selectors.find_origin_lots(search=code)
    if not found:
        raise ValidationError({"lot_code": [f"Aucun lot ne porte le code {code}."]})
    return found[0].id


def _buckets(scope):
    """Mois si la periode depasse 62 jours, sinon semaines (lundi). Retourne [(debut, libelle)]."""
    MONTHS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]
    out = []
    if (scope.end_day - scope.start_day).days > 62:
        d = scope.start_day.replace(day=1)
        while d <= scope.end_day:
            out.append((d, f"{MONTHS[d.month - 1]} {d.year % 100:02d}"))
            d = (d.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
        return out, "mois"
    d = scope.start_day - datetime.timedelta(days=scope.start_day.weekday())
    while d <= scope.end_day:
        out.append((d, f"sem. du {d.strftime('%d/%m')}"))
        d += datetime.timedelta(days=7)
    return out, "semaine"


def _bucket_index(buckets, value):
    when = timezone.localtime(value).date() if isinstance(value, datetime.datetime) else value
    idx = 0
    for i, (startd, _) in enumerate(buckets):
        if startd <= when:
            idx = i
    return idx


# 1. Bilan matiere -----------------------------------------------------------------------------------------------------

FLOW_COLUMNS = OrderedDict([
    ("recu", "Reçu (et retours)"), ("produit", "Produit"), ("transfert", "Transferts (net)"),
    ("consomme", "Consommé"), ("expedie", "Expédié"), ("pertes", "Pertes, rebuts, destructions"),
    ("ajuste", "Ajustements"),
])
FLOW_OF = {
    Movement.Type.RECEPTION: "recu", Movement.Type.RETOUR: "recu", Movement.Type.PRODUCTION: "produit",
    Movement.Type.TRANSFERT: "transfert", Movement.Type.CONSOMMATION: "consomme", Movement.Type.EXPEDITION: "expedie",
    Movement.Type.REBUT: "pertes", Movement.Type.DESTRUCTION: "pertes", Movement.Type.AJUSTEMENT: "ajuste",
}


def _balance_section(scope):
    base = Movement.objects.filter(scope.lot_q("lot__")).exclude(lot__article__article_type=Article.Type.EMBALLAGE)
    keys = ("lot__article_id", "lot__article__code", "lot__article__name", "lot__article__base_unit",
            "lot__article__article_type", "lot__organic_status")
    rows = {}

    def row(r):
        key = (r["lot__article__code"], r["lot__organic_status"])
        if key not in rows:
            rows[key] = {"code": r["lot__article__code"], "name": r["lot__article__name"],
                         "unit": r["lot__article__base_unit"], "type": r["lot__article__article_type"],
                         "organic": r["lot__organic_status"], "before": Decimal("0"),
                         **{c: Decimal("0") for c in FLOW_COLUMNS}}
        return rows[key]

    for r in base.filter(occurred_at__lt=scope.start).values(*keys).annotate(total=Sum("quantity")):
        row(r)["before"] += r["total"]
    period = base.filter(scope.in_period("occurred_at"))
    for r in period.values(*keys, "movement_type", "reverses__movement_type").annotate(total=Sum("quantity")):
        kind = r["reverses__movement_type"] if r["movement_type"] == Movement.Type.ANNULATION else r["movement_type"]
        row(r)[FLOW_OF.get(kind, "ajuste")] += r["total"]

    table_rows, totals = [], defaultdict(Decimal)
    for (code, status), r in sorted(rows.items()):
        flows = [r[c] for c in FLOW_COLUMNS]
        end = r["before"] + sum(flows, Decimal("0"))
        if not any(flows) and not r["before"] and not end:
            continue
        # Sorties en positif dans le tableau : plus lisible pour un auditeur.
        shown = [(-v if c in ("consomme", "expedie", "pertes") else v) for c, v in zip(FLOW_COLUMNS, flows)]
        table_rows.append([f"{r['code']} {r['name']}", organic(r["organic"]), UNITS.get(r["unit"], r["unit"]),
                           num(r["before"]), *[num(v) for v in shown], num(end)])
        if r["organic"] == OrganicStatus.BIO and r["unit"] == Article.Unit.KG:
            if r["type"] == Article.Type.MATIERE:
                totals["bio_recu"] += r["recu"]
            if r["type"] == Article.Type.FINI:
                totals["bio_expedie"] += -r["expedie"]
            totals["bio_pertes"] += -r["pertes"]

    # Rendements par etape et statut bio (declarations non annulees de la periode).
    found = [production_selectors.decorate(run) for run in production_selectors.runs(
        date_from=scope.start_day, date_to=scope.end_day, site_id=scope.site.id if scope.site else None,
        include_cancelled=False)]
    if scope.articles is not None:
        found = [run for run in found if run.output_lot.article_id in scope.articles]
    steps = OrderedDict()
    order = {code: i for i, (code, _) in enumerate(ProductionRun.Step.choices)}
    for run in sorted(found, key=lambda x: (order.get(x.step, 99), x.output_lot.organic_status)):
        k = (run.step, run.output_lot.organic_status, run.output_lot.article.base_unit)
        s = steps.setdefault(k, {"label": run.get_step_display(), "runs": 0, "in": Decimal("0"), "out": Decimal("0"),
                                 "waste": Decimal("0"), "low": 0, "high": 0, "ranges": set()})
        s["runs"] += 1
        s["in"] += run.input_quantity
        s["out"] += run.output_quantity
        s["waste"] += run.waste_quantity
        s["low"] += run.yield_status == "bas"
        s["high"] += run.yield_status == "haut"
        if run.yield_min_pct is not None:
            s["ranges"].add(f"{num(run.yield_min_pct)} à {num(run.yield_max_pct)} %")
    yield_rows = [[s["label"], organic(status), str(s["runs"]), qty(s["in"], unit), qty(s["out"], unit),
                   qty(s["waste"], unit), f"{num(s['out'] * 100 / s['in'])} %" if s["in"] else "",
                   ", ".join(sorted(s["ranges"])) or "Sans référence", str(s["low"] + s["high"])]
                  for (step, status, unit), s in steps.items()]

    from dashboard.selectors import material_flow_sankey

    # Courbe : matiere bio recue, sechee, expediee, par mois ou par semaine.
    buckets, grain = _buckets(scope)
    received, dried, shipped = ([0.0] * len(buckets) for _ in range(3))
    bio = period.filter(lot__organic_status=OrganicStatus.BIO, lot__article__base_unit=Article.Unit.KG)
    for m in bio.filter(movement_type=Movement.Type.RECEPTION, lot__article__article_type=Article.Type.MATIERE):
        received[_bucket_index(buckets, m.occurred_at)] += float(m.quantity)
    bio_shipped = list(bio.filter(movement_type=Movement.Type.EXPEDITION, lot__article__article_type=Article.Type.FINI)
                       .select_related("lot__article"))
    for m in bio_shipped:
        shipped[_bucket_index(buckets, m.occurred_at)] -= float(m.quantity)
    for run in found:
        if run.step == ProductionRun.Step.SECHAGE and run.output_lot.organic_status == OrganicStatus.BIO:
            dried[_bucket_index(buckets, run.ended_at)] += float(run.output_quantity)
    labels = [label for _, label in buckets]

    def series(name, values):
        return {"name": name, "points": [{"x": x, "y": round(v, 1)} for x, v in zip(labels, values)]}

    return {
        "code": "bilan",
        "title": "Bilan matière bio",
        "purpose": ("Ce que l'inspection bio vérifie en premier : les quantités entrées, transformées, sorties et "
                    "perdues, par produit et par statut bio, et les rendements de chaque étape."),
        "source": ("Mouvements de stock (insertion seule) et déclarations d'étape non annulées. Une annulation est "
                   "comptée dans la colonne du mouvement qu'elle défait. Stock au début et à la fin : somme des "
                   "mouvements à ces dates."),
        "facts": [
            {"label": "Matière première bio reçue", "value": qty(totals["bio_recu"], "kg")},
            {"label": "Produit fini bio expédié", "value": qty(totals["bio_expedie"], "kg")},
            {"label": "Pertes, rebuts et destructions bio", "value": qty(totals["bio_pertes"], "kg")},
            {"label": "Déclarations d'étape sur la période", "value": str(len(found))},
        ],
        "charts": [c for c in [
            material_flow_sankey([r for r in found if r.output_lot.organic_status == OrganicStatus.BIO],
                                 [(m.lot, -m.quantity) for m in bio_shipped],
                                 "Flux de la matière bio sur la période (kg) : étapes, pertes et expéditions"),
            {"kind": "line", "title": f"Flux bio par {grain} (kg)", "unit": "kg", "series": [
                series("Matière bio reçue", received), series("Bio séché", dried),
                series("Produit fini bio expédié", shipped)]}] if c],
        "tables": [
            table("Bilan par article et statut bio", ["Article", "Statut bio", "Unité", "Stock au début",
                                                       *FLOW_COLUMNS.values(), "Stock à la fin"], table_rows,
                  note="Sorties en positif. Stock à la fin = stock au début + entrées - sorties."),
            table("Rendements par étape", ["Étape", "Statut bio", "Déclarations", "Matière consommée", "Produit",
                                           "Déchets déclarés", "Rendement", "Fourchette attendue",
                                           "Hors fourchette"], yield_rows,
                  note="Au séchage, l'écart entre matière et produit est surtout de l'eau évaporée."),
        ],
    }


# 2. Test de traçabilite -----------------------------------------------------------------------------------------------

def _default_trace_lot(scope):
    """Dernier lot bio expedie de la periode (produit et site du dossier), sinon dernier lot expedie."""
    shipped = (Movement.objects.filter(scope.lot_q("lot__"), scope.in_period("occurred_at"),
                                       movement_type=Movement.Type.EXPEDITION, reversed_by__isnull=True)
               .select_related("lot").order_by("-occurred_at"))
    first = shipped.filter(lot__organic_status=OrganicStatus.BIO).first() or shipped.first()
    return first.lot if first else None


def _trace_section(scope, lot_id):
    if lot_id:
        lot = lot_selectors.lot_or_404(lot_id=lot_id)
        chosen = "Lot choisi pour le test."
    else:
        lot = _default_trace_lot(scope)
        chosen = "Lot choisi par défaut : le dernier lot bio expédié de la période. L'auditeur peut en choisir un autre."
    section = {
        "code": "tracabilite",
        "title": "Test de traçabilité",
        "purpose": ("L'auditeur choisit un lot. Il faut retrouver d'où vient la matière (réceptions, parcelles, "
                    "producteurs) et où le produit est parti (clients, conteneurs), dans les deux sens."),
        "source": ("Généalogie des lots (liens parent enfant en insertion seule), mouvements de réception et "
                   "d'expédition, expéditions. Même calcul que l'écran Rappel. La traçabilité n'est pas limitée au "
                   "site du compte."),
        "facts": [], "charts": [], "tables": [], "lot": None,
    }
    if lot is None:
        section["empty"] = "Aucune expédition sur la période. Choisissez un lot pour faire le test."
        return section

    started = time.perf_counter()
    report = lot_selectors.recall_report(origins=[lot])
    derived, shipments = lot_selectors.downstream(origins=[lot])
    elapsed_ms = (time.perf_counter() - started) * 1000

    lot = next((x for x in [*report["affected"], *report["contents"], *report["origins"]] if x.id == lot.id), lot)
    parcels = Parcel.objects.in_bulk([r.parcel_id for r in report["roots"] if r.parcel_id])
    suppliers = Partner.objects.in_bulk([r.supplier_id for r in report["roots"] if r.supplier_id])
    upstream_rows = []
    for r in report["roots"]:
        if r.article.article_type == Article.Type.EMBALLAGE:
            continue
        reception = report["receptions"].get(r.id)
        parcel = parcels.get(r.parcel_id)
        upstream_rows.append([r.code, f"{r.article.code} {r.article.name}", organic(r.organic_status),
                              day(reception.occurred_at if reception else r.production_date),
                              qty(reception.quantity, r.article.base_unit) if reception else "",
                              parcel.code if parcel else "Sans parcelle",
                              (parcel.locality if parcel else "") or "",
                              scope.producer(suppliers.get(r.supplier_id)),
                              r.supplier_lot_code or ""])
    chain_ids = [lot.id, *[c.id for c in report["contents"]]]
    step_rows = [[day(run.ended_at), run.get_step_display(), run.equipment.code if run.equipment else "",
                  qty(run.input_quantity, run.output_lot.article.base_unit),
                  qty(run.output_quantity, run.output_lot.article.base_unit),
                  f"{num(run.yield_pct)} %" if run.yield_pct is not None else "", run.output_lot.code,
                  organic(run.output_lot.organic_status)]
                 for run in report["runs"] if run.output_lot_id in chain_ids and not run.cancelled]
    lines = {line.movement_id: line.shipment for line in
             ShipmentLine.objects.filter(movement__in=shipments).select_related("shipment")}
    down_rows = []
    for m in shipments:
        sh = lines.get(m.id)
        down_rows.append([day(m.occurred_at), m.lot.code, f"{m.lot.article.code} {m.lot.article.name}",
                          organic(m.lot.organic_status), m.partner.name if m.partner else "",
                          qty(-m.quantity, m.lot.article.base_unit),
                          (sh.container_number if sh else "") or "", (sh.export_document_ref if sh else "") or ""])
    movements = lot_selectors.movements_of(lot=lot)
    flows = defaultdict(Decimal)
    for m in movements:
        flows[m.movement_type] += m.quantity
    entered = sum((flows[t] for t in Movement.ENTRY_TYPES), Decimal("0"))
    section["lot"] = {"id": str(lot.id), "code": lot.code}
    section["chosen"] = chosen
    section["facts"] = [
        {"label": "Lot testé", "value": f"{lot.code}, {lot.article.name}, {organic(lot.organic_status)}"},
        {"label": "Quantité entrée dans le lot", "value": qty(entered, lot.article.base_unit)},
        {"label": "Expédiée depuis ce lot", "value": qty(-flows[Movement.Type.EXPEDITION], lot.article.base_unit)},
        {"label": "En stock aujourd'hui", "value": qty(lot_selectors.lot_balance(lot.id), lot.article.base_unit)},
        {"label": "Réceptions d'origine retrouvées", "value": str(len(upstream_rows))},
        {"label": "Expéditions retrouvées (lot et lots dérivés)", "value": str(len(down_rows))},
        {"label": "Temps de calcul de Tracalys", "value": f"{num(elapsed_ms / 1000, 2)} s"},
    ]
    section["timing_note"] = ("Le temps affiché est celui du calcul par Tracalys. Il ne remplace pas l'exercice "
                              "chronométré fait le jour de l'inspection.")
    section["tables"] = [
        table("Amont : réceptions d'origine", ["Lot reçu", "Article", "Statut bio", "Réception", "Quantité reçue",
                                               "Parcelle", "Localité", "Producteur", "Lot fournisseur"],
              upstream_rows),
        table("Étapes de fabrication", ["Date", "Étape", "Équipement", "Matière", "Produit", "Rendement",
                                        "Lot obtenu", "Statut bio"], step_rows),
        table("Aval : expéditions", ["Date", "Lot", "Article", "Statut bio", "Client", "Quantité", "Conteneur",
                                     "Certificat d'inspection (COI)"], down_rows),
    ]
    return section


# 3. Producteurs et parcelles ------------------------------------------------------------------------------------------

def _parcels_section(scope):
    receptions = (Movement.objects.filter(scope.lot_q("lot__"), scope.in_period("occurred_at"),
                                          movement_type=Movement.Type.RECEPTION,
                                          lot__article__article_type=Article.Type.MATIERE))
    by_parcel = defaultdict(lambda: [0, Decimal("0")])
    by_status = defaultdict(Decimal)
    without_parcel = [0, Decimal("0")]
    for m in receptions.select_related("lot"):
        kg = m.quantity if m.lot.article.base_unit == Article.Unit.KG else Decimal("0")
        by_status[m.lot.organic_status] += kg
        if m.lot.parcel_id:
            by_parcel[m.lot.parcel_id][0] += 1
            by_parcel[m.lot.parcel_id][1] += kg
        else:
            without_parcel[0] += 1
            without_parcel[1] += kg
    parcels = Parcel.objects.select_related("producer").order_by("producer__created_at", "code")
    rows = []
    for p in parcels:
        lots, kg = by_parcel.get(p.id, (0, Decimal("0")))
        rows.append([scope.producer(p.producer), p.code, p.locality or "", num(p.area_ha, 2) if p.area_ha else "",
                     organic(p.organic_status), "Oui" if p.is_active else "Non", str(lots), qty(kg, "kg")])
    producers = {p.producer_id for p in parcels}
    bars = [{"label": organic(code), "value": float(by_status.get(code, 0))} for code in
            (OrganicStatus.BIO, OrganicStatus.CONVERSION, OrganicStatus.CONVENTIONNEL) if by_status.get(code)]
    if by_status.get(""):
        bars.append({"label": "Non renseigné", "value": float(by_status[""])})
    return {
        "code": "parcelles",
        "title": "Producteurs et parcelles",
        "purpose": "Liste des producteurs et des parcelles avec leur statut bio, et la matière reçue de chacune.",
        "source": ("Référentiel des parcelles. Le statut bio d'un lot est celui de sa parcelle le jour de la "
                   "réception (un changement de parcelle ne réécrit pas l'historique)."),
        "facts": [
            {"label": "Producteurs avec parcelle", "value": str(len(producers))},
            {"label": "Parcelles", "value": str(len(rows))},
            {"label": "Parcelles bio", "value": str(sum(1 for p in parcels if p.organic_status == OrganicStatus.BIO))},
            {"label": "Réceptions de matière sans parcelle",
             "value": f"{without_parcel[0]} ({qty(without_parcel[1], 'kg')})"},
        ],
        "charts": [{"kind": "bars", "title": "Matière première reçue par statut bio (kg)", "unit": "kg",
                    "bars": bars}],
        "tables": [table("Parcelles", ["Producteur", "Parcelle", "Localité", "Surface (ha)", "Statut bio",
                                       "Active", "Réceptions", "Reçu sur la période"], rows,
                         note=("Nom des producteurs remplacé par un numéro." if not scope.with_producers else ""))],
        "missing": [m["label"] for m in MISSING if m["section"] == "parcelles"],
    }


# 4. Separation bio ----------------------------------------------------------------------------------------------------

def _separation_section(scope):
    run_q = scope.in_period("ended_at") & Q(cancellation__isnull=True)
    if scope.site is not None:
        run_q &= Q(site_id=scope.site.id)
    if scope.articles is not None:
        run_q &= Q(output_lot__article_id__in=scope.articles)
    runs = ProductionRun.objects.filter(run_q).select_related("output_lot")
    inputs = defaultdict(set)
    for i in (ProductionInput.objects.filter(run__in=runs)
              .exclude(lot__article__article_type=Article.Type.EMBALLAGE).values("run_id", "lot__organic_status")):
        inputs[i["run_id"]].add(i["lot__organic_status"])
    mixed = []
    checked = 0
    for run in runs:
        checked += 1
        statuses = inputs.get(run.id, set())
        if len(statuses) > 1 or (statuses and run.output_lot.organic_status not in statuses):
            mixed.append([day(run.ended_at), run.get_step_display(), run.output_lot.code,
                          organic(run.output_lot.organic_status), ", ".join(sorted(organic(s) for s in statuses))])

    trolley_q = scope.in_period("loaded_at") & Q(cancelled_at__isnull=True)
    if scope.site is not None:
        trolley_q &= Q(site_id=scope.site.id)
    if scope.articles is not None:
        trolley_q &= Q(lot__article_id__in=scope.articles)
    trolleys = list(DryerTrolley.objects.filter(trolley_q).select_related("equipment", "lot__article")
                    .order_by("equipment__code", "loaded_at"))
    stop_q = scope.in_period("started_at") & Q(cancelled_at__isnull=True, cause_code="nettoyage_changement")
    if scope.site is not None:
        stop_q &= Q(site_id=scope.site.id)
    cleanings = list(LineStop.objects.filter(stop_q).select_related("equipment").order_by("started_at"))
    cleaned_at = defaultdict(list)
    for c in cleanings:
        cleaned_at[c.equipment_id].append(c.started_at)

    per_dryer = OrderedDict()
    overlaps, changes = [], []
    now = timezone.now()
    for t in trolleys:
        per_dryer.setdefault(t.equipment, []).append(t)
    for dryer, loads in per_dryer.items():
        for i, a in enumerate(loads):
            a_end = a.unloaded_at or now
            for b in loads[i + 1:]:
                if b.loaded_at >= a_end:
                    break
                if b.lot.organic_status != a.lot.organic_status:
                    overlaps.append([dryer.code, moment(b.loaded_at), f"{a.trolley_code} ({a.lot.code}, "
                                     f"{organic(a.lot.organic_status)})", f"{b.trolley_code} ({b.lot.code}, "
                                     f"{organic(b.lot.organic_status)})"])
        for prev, nxt in zip(loads, loads[1:]):
            if (prev.lot.organic_status, prev.lot.article_id) == (nxt.lot.organic_status, nxt.lot.article_id):
                continue
            if prev.unloaded_at is None or nxt.loaded_at < prev.unloaded_at:
                continue  # meme charge en cours : vu plus haut si les statuts different
            cleaned = any(prev.unloaded_at <= c <= nxt.loaded_at for c in cleaned_at[dryer.id])
            what = ("Changement de statut bio" if prev.lot.organic_status != nxt.lot.organic_status
                    else "Changement de fruit")
            changes.append([dryer.code, what, f"{prev.lot.article.name} ({organic(prev.lot.organic_status)}), "
                            f"sorti le {moment(prev.unloaded_at)}", f"{nxt.lot.article.name} "
                            f"({organic(nxt.lot.organic_status)}), entré le {moment(nxt.loaded_at)}",
                            "Oui" if cleaned else "Aucun nettoyage enregistré"])
    dryer_rows = [[d.code, d.name, str(len(loads)), str(sum(t.tray_count for t in loads)),
                   ", ".join(sorted({t.lot.article.name for t in loads})),
                   ", ".join(sorted({organic(t.lot.organic_status) for t in loads})),
                   str(len(cleaned_at.get(d.id, [])))] for d, loads in per_dryer.items()]
    cleaning_rows = [[c.equipment.code, moment(c.started_at), moment(c.ended_at) if c.ended_at else "En cours",
                      num(((c.ended_at or now) - c.started_at).total_seconds() / 3600) + " h", c.shift_code or ""]
                     for c in cleanings]
    uncleaned = sum(1 for c in changes if c[-1] != "Oui")
    return {
        "code": "separation",
        "title": "Séparation bio et non bio",
        "purpose": ("Le bio ne doit jamais être mélangé au non bio, ni contaminé : déclarations d'étape, charges "
                    "des fours, et nettoyage entre deux productions différentes."),
        "source": ("Déclarations d'étape (Tracalys refuse de mélanger des lots de statut bio différent depuis la "
                   "première version), fiche four (chariots non annulés) et arrêts de ligne de cause « Nettoyage ou "
                   "changement de fruit »."),
        "facts": [
            {"label": "Déclarations vérifiées", "value": str(checked)},
            {"label": "Déclarations mêlant des statuts bio différents", "value": str(len(mixed))},
            {"label": "Chariots de la fiche four", "value": str(len(trolleys))},
            {"label": "Charges simultanées bio et non bio dans un même four", "value": str(len(overlaps))},
            {"label": "Changements de fruit ou de statut bio dans un four", "value": str(len(changes))},
            {"label": "Dont sans nettoyage enregistré entre les deux", "value": str(uncleaned)},
            {"label": "Nettoyages enregistrés", "value": str(len(cleanings))},
        ],
        "charts": [],
        "tables": [
            table("Déclarations mêlant des statuts bio différents", ["Date", "Étape", "Lot obtenu", "Statut du lot",
                                                                    "Statuts des lots consommés"], mixed),
            table("Charges des fours (fiche four)", ["Four", "Nom", "Chariots", "Claies", "Fruits", "Statuts bio",
                                                     "Nettoyages"], dryer_rows),
            table("Charges simultanées bio et non bio", ["Four", "Entrée", "Chariot déjà dans le four",
                                                         "Chariot entré"], overlaps),
            table("Changements dans un four et nettoyage", ["Four", "Changement", "Avant", "Après",
                                                           "Nettoyage enregistré entre les deux"], changes),
            table("Nettoyages enregistrés", ["Équipement", "Début", "Fin", "Durée", "Poste"], cleaning_rows),
        ],
        "missing": [m["label"] for m in MISSING if m["section"] == "separation"],
    }


# 5. Controles -------------------------------------------------------------------------------------------------------

def _controls_section(scope):
    checks = list(QualityCheck.objects.filter(scope.lot_q("lot__"), scope.in_period("checked_at"))
                  .select_related("lot__article").order_by("checked_at"))
    labels = lot_reasons.QUALITY_CRITERIA
    rows = []
    for c in checks:
        a = c.lot.article
        nok = [labels.get(code, code) for code, v in (c.checks or {}).items() if v == "nok"]
        rows.append([day(c.checked_at), c.lot.code, a.name, organic(c.lot.organic_status),
                     f"{num(c.moisture_pct)} %" if c.moisture_pct is not None else "",
                     (num(c.aw, 3) + (f" (max {num(a.aw_max, 3)})" if a.aw_max else "")) if c.aw is not None else "",
                     (num(c.ph, 2) + (f" (max {num(a.ph_max, 2)})" if a.ph_max else "")) if c.ph is not None else "",
                     c.get_result_display(), ", ".join(nok)])
    conform = sum(1 for c in checks if c.result == QualityCheck.Result.CONFORME)
    charts = []
    for field, title, decimals, spec in (("aw", "Activité de l'eau (aw) mesurée", 3, "aw_max"),
                                         ("moisture_pct", "Humidité mesurée (%)", 1, None)):
        measured = [c for c in checks if getattr(c, field) is not None]
        if not measured:
            continue
        xs = sorted({day(c.checked_at) for c in measured}, key=lambda d: d[6:] + d[3:5] + d[:2])
        series = []
        for article in sorted({c.lot.article for c in measured}, key=lambda a: a.code):
            values = defaultdict(list)
            for c in measured:
                if c.lot.article_id == article.id:
                    values[day(c.checked_at)].append(float(getattr(c, field)))
            s = {"name": article.name, "points": [{"x": x, "y": round(max(values[x]), decimals) if values[x] else None}
                                                  for x in xs]}
            limit = getattr(article, spec) if spec else None
            if limit is not None:
                s["band"] = {"min": 0, "max": float(limit)}
            series.append(s)
        groups = []
        for article in sorted({c.lot.article for c in measured}, key=lambda a: a.code):
            values = [getattr(c, field) for c in measured if c.lot.article_id == article.id]
            groups.append({"label": article.name, "values": values,
                           "high": getattr(article, spec) if spec else None})
        charts.append(business_charts.boxplot(f"{title} : dispersion par produit (trait rouge : limite de la "
                                              "spécification)" if spec else f"{title} : dispersion par produit",
                                              "" if field == "aw" else "%", groups, shared_scale=False))
        charts.append({"kind": "line", "title": title, "unit": "" if field == "aw" else "%", "series": series,
                       "aggregate": "max"})
    samples = list(LabSample.objects.filter(scope.lot_q("lot__"), scope.in_period("sampled_at"))
                   .select_related("lot__article", "laboratory", "result").order_by("sampled_at"))
    lab_rows = []
    for sm in samples:
        res = getattr(sm, "result", None)
        lab_rows.append([day(sm.sampled_at), sm.lot.code, sm.lot.article.name, organic(sm.lot.organic_status),
                         lab_selectors.analysis_label(sm), sm.laboratory.label if sm.laboratory_id else "",
                         sm.sample_ref, day(res.received_at) if res else "",
                         res.get_result_display() if res else "Résultat attendu", res.report_ref if res else "",
                         res.comment if res else ""])
    lab_ok = sum(1 for sm in samples if getattr(sm, "result", None) and sm.result.result == "conforme")
    lab_waiting = sum(1 for sm in samples if getattr(sm, "result", None) is None)
    return {
        "code": "controles",
        "title": "Contrôles qualité",
        "purpose": ("Contrôles faits sur les lots : humidité, aw, pH et critères visuels, avec la spécification, et "
                    "analyses de laboratoire (envoi, résultat)."),
        "source": ("Contrôles qualité (insertion seule). Un contrôle non conforme bloque le lot dans la même "
                   "transaction. Valeur la plus haute du jour sur les courbes."),
        "facts": [
            {"label": "Contrôles", "value": str(len(checks))},
            {"label": "Conformes", "value": str(conform)},
            {"label": "Non conformes", "value": str(len(checks) - conform)},
            {"label": "Contrôles avec aw mesurée", "value": str(sum(1 for c in checks if c.aw is not None))},
            {"label": "Analyses de laboratoire", "value": str(len(samples))},
            {"label": "Analyses conformes", "value": str(lab_ok)},
            {"label": "Résultats attendus", "value": str(lab_waiting)},
        ],
        "charts": charts,
        "tables": [table("Contrôles de la période", ["Date", "Lot", "Article", "Statut bio", "Humidité", "aw",
                                                     "pH", "Résultat", "Critères non conformes"], rows),
                   table("Analyses de laboratoire de la période",
                         ["Envoi", "Lot", "Article", "Statut bio", "Analyse", "Laboratoire", "N° d'échantillon",
                          "Résultat reçu le", "Résultat", "N° du rapport", "Précision"], lab_rows)],
        "missing": [m["label"] for m in MISSING if m["section"] == "controles"],
    }


# 6. Non-conformites ---------------------------------------------------------------------------------------------------

def _nonconformities_section(scope):
    nok = (QualityCheck.objects.filter(scope.lot_q("lot__"), scope.in_period("checked_at"),
                                       result=QualityCheck.Result.NON_CONFORME)
           .select_related("lot__article").order_by("checked_at"))
    labels = lot_reasons.QUALITY_CRITERIA
    nok_rows = [[day(c.checked_at), c.lot.code, c.lot.article.name, organic(c.lot.organic_status),
                 ", ".join(labels.get(k, k) for k, v in (c.checks or {}).items() if v == "nok"),
                 c.lot.get_status_display()] for c in nok]
    blocked = (Lot.objects.filter(scope.lot_q(), status=Lot.Status.BLOQUE, production_date__lte=scope.end_day)
               .select_related("article").order_by("code"))
    blocked_rows = [[b.code, b.article.name, organic(b.organic_status), day(b.production_date),
                     lot_reasons.text(lot_reasons.BLOCK, b.block_code, "") if b.block_code else (b.block_reason or "")]
                    for b in blocked]
    downgrades = (Downgrade.objects.filter(scope.lot_q("source_lot__"), scope.in_period("occurred_at"))
                  .select_related("source_lot__article", "lot__article").order_by("occurred_at"))
    down_rows = [[day(d.occurred_at), d.source_lot.code, d.lot.code, d.lot.article.name,
                  qty(d.quantity, d.lot.article.base_unit), lot_reasons.DOWNGRADE.get(d.reason_code, d.reason_code)]
                 for d in downgrades]
    approvals = (ApprovalRequest.objects.filter(scope.lot_q("lot__"), scope.in_period("created_at"),
                                                action__in=[ApprovalRequest.Action.SCRAP,
                                                            ApprovalRequest.Action.DESTROY])
                 .select_related("lot__article").order_by("created_at"))
    approval_rows = [[day(a.created_at), a.lot.code, a.lot.article.name, a.get_action_display(),
                      qty(a.quantity, a.lot.article.base_unit) if a.quantity is not None else "Tout le lot",
                      lot_reasons.text(lot_reasons.APPROVAL.get(a.action, {}), a.reason_code, ""),
                      a.get_status_display(), day(a.decided_at) if a.decided_at else ""] for a in approvals]
    action_q = scope.in_period("created_at") & (Q(action_type="qualite") | Q(lot__isnull=False))
    if scope.articles is not None:
        action_q &= Q(lot__article_id__in=scope.articles) | Q(article_id__in=scope.articles)
    if scope.site is not None:
        action_q &= Q(lot__site_id=scope.site.id) | Q(equipment__site_id=scope.site.id) | (
            Q(lot__isnull=True) & Q(equipment__isnull=True))
    actions = Action.objects.filter(action_q).select_related("lot", "responsible").order_by("created_at")
    action_rows = [[day(a.created_at), action_reasons.TYPES.get(a.action_type, a.action_type),
                    action_reasons.subject_label(a.subject_code, ""), a.lot.code if a.lot else "",
                    (a.responsible.get_full_name() or a.responsible.username) if a.responsible else "",
                    day(a.due_date), a.get_status_display(), action_reasons.RESULTS.get(a.result_code, "")]
                   for a in actions]
    return {
        "code": "non_conformites",
        "title": "Non-conformités, déclassements et actions correctives",
        "purpose": "Ce qui n'allait pas, ce qui a été décidé pour les lots concernés, et les actions menées.",
        "source": ("Contrôles non conformes, lots bloqués, déclassements, demandes de rebut et de destruction "
                   "(double validation) et actions de l'écran Actions. Tout est en insertion seule ou garde son "
                   "historique au journal d'audit."),
        "facts": [
            {"label": "Contrôles non conformes", "value": str(len(nok_rows))},
            {"label": "Lots bloqués aujourd'hui", "value": str(len(blocked_rows))},
            {"label": "Déclassements", "value": str(len(down_rows))},
            {"label": "Rebuts et destructions demandés", "value": str(len(approval_rows))},
            {"label": "Actions correctives", "value": str(len(action_rows))},
        ],
        "charts": [],
        "tables": [
            table("Contrôles non conformes", ["Date", "Lot", "Article", "Statut bio", "Critères non conformes",
                                              "État du lot aujourd'hui"], nok_rows),
            table("Lots bloqués aujourd'hui", ["Lot", "Article", "Statut bio", "Date d'entrée", "Motif"],
                  blocked_rows),
            table("Déclassements", ["Date", "Lot d'origine", "Nouveau lot", "Nouveau produit", "Quantité", "Motif"],
                  down_rows),
            table("Rebuts et destructions (double validation)", ["Demande", "Lot", "Article", "Action", "Quantité",
                                                                 "Motif", "Statut", "Décision"], approval_rows),
            table("Actions correctives", ["Créée le", "Type", "Objet", "Lot", "Responsable", "Échéance", "Statut",
                                          "Résultat"], action_rows),
        ],
    }


# Dossier ------------------------------------------------------------------------------------------------------------

SECTION_CODES = ["bilan", "tracabilite", "parcelles", "separation", "controles", "non_conformites"]


def audit_dossier(*, user, scope, lot_id=None):
    sections = [_balance_section(scope), _trace_section(scope, lot_id), _parcels_section(scope),
                _separation_section(scope), _controls_section(scope), _nonconformities_section(scope)]
    tenant = Tenant.objects.filter(pk=user.tenant_id).values_list("name", flat=True).first() or ""
    return {
        "title": "Dossier de preuves d'audit",
        "standard": "Agriculture biologique, règlement (UE) 2018/848",
        "not_a_report": NOT_A_REPORT,
        "company": tenant,
        "site": {"id": str(scope.site.id), "name": scope.site.name} if scope.site else None,
        "product": {"id": str(scope.product.id), "name": scope.product.name} if scope.product else None,
        "from": scope.start_day.isoformat(),
        "to": scope.end_day.isoformat(),
        "with_producers": scope.with_producers,
        "generated_at": timezone.now(),
        "generated_by": user.get_full_name() or user.username,
        "sections": sections,
        "missing": [m["label"] for m in MISSING],
    }


def row_count(dossier):
    return sum(len(t["rows"]) for s in dossier["sections"] for t in s["tables"])


def dossier_options(user):
    """Choix de l'ecran : produits (parcours) et sites visibles par le compte."""
    from core.sites import site_options

    products = [{"id": str(p.id), "name": p.name} for p in ProductRoute.objects.filter(is_active=True)
                .order_by("name")]
    return {"products": products, "sites": site_options(user), "site_locked": bool(user.site_id),
            "max_days": MAX_DAYS}
