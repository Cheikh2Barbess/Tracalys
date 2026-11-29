"""Filtres du tableau de bord : produit (parcours), equipement, poste. Le site et la periode ont leurs propres regles
(selectors.site_scope, PERIODS).

Un filtre ne s'applique qu'aux tuiles qui savent le suivre (FILTERABLE). Les autres sont masquees tant que le filtre
est actif, et l'ecran dit lesquelles : jamais un chiffre de toute l'entreprise qui aurait l'air filtre.
"""

from django.http import Http404
from rest_framework.exceptions import ValidationError

from production import selectors as production_selectors
from production.models import Equipment, ProductRoute, RouteArticle

# Tuiles qui suivent chaque filtre. Produit : tout ce qui se lit sur des lots (receptions, declarations, controles,
# stock, expeditions). Equipement et poste : les declarations d'etape et les arrets de ligne.
_RUNS_AND_STOPS = {"produced", "yields", "runs", "line_stops", "mttr"}
FILTERABLE = {
    "product": {"received", "produced", "shipped", "yields", "qc", "moisture", "blocked", "stock", "expiry", "runs",
                "bottleneck", "wip", "organic", "reception_conformity", "ready_without_qc", "products", "targets", "stock_levels",
                "fefo"},
    "equipment": _RUNS_AND_STOPS,
    "shift": _RUNS_AND_STOPS,
}

# Titre de chaque tuile, pour dire lesquelles un filtre masque (sans les calculer).
TITLES = {
    "sites": "Sites", "alerts": "Alertes", "actions": "Actions", "targets": "Réel contre cible",
    "products": "Suivi par produit", "produced": "Produit séché", "received": "Matière reçue", "shipped": "Expédié",
    "yields": "Rendements", "qc": "Contrôles qualité conformes", "moisture": "Humidité mesurée",
    "line_stops": "Arrêts de ligne", "mttr": "Pannes : temps de réparation", "bottleneck": "Goulot d'étranglement",
    "coverage": "Couverture matière", "stock": "Produits finis en stock", "blocked": "Lots bloqués",
    "approvals": "Validations en attente", "expiry": "Dates limites", "suppliers": "Producteurs",
    "organic": "Part bio reçue", "reception_conformity": "Réceptions conformes", "data_quality": "Qualité des données",
    "shifts": "Postes", "handover": "Passation de poste", "wip": "Stock en attente entre étapes",
    "my_entries": "Mes saisies", "late_entries": "Saisies tardives", "runs": "Déclarations d'étape",
    "ready_without_qc": "À contrôler avant expédition", "stock_levels": "Niveaux de stock",
    "fefo": "Respect du FEFO",
    "fx_oee": "TRS des séchoirs", "fx_micro_stops": "Micro-arrêts", "fx_process": "Température des séchoirs",
    "fx_energy": "Énergie et eau", "fx_orders": "Ordres de fabrication",
    "fx_otif": "Livraisons à l'heure et complètes", "fx_maintenance": "Maintenance préventive",
    "fx_costs": "Coût de revient", "fx_forecast": "Prévision de fin de saison",
}


class Filters:
    def __init__(self, product=None, equipment=None, shift=None):
        self.product, self.equipment, self.shift = product, equipment, shift
        self.product_articles = (set(RouteArticle.objects.filter(route=product).values_list("article_id", flat=True))
                                 if product is not None else None)

    @property
    def active(self):
        return bool(self.names())

    def names(self):
        return [n for n, v in (("product", self.product), ("equipment", self.equipment), ("shift", self.shift))
                if v is not None]

    def as_dict(self):
        labels = production_selectors.shift_labels()
        return {
            "product": {"id": str(self.product.id), "name": self.product.name} if self.product else None,
            "equipment": ({"id": str(self.equipment.id), "code": self.equipment.code, "name": self.equipment.name}
                          if self.equipment else None),
            "shift": {"code": self.shift, "label": labels.get(self.shift, self.shift)} if self.shift else None,
        }


def resolve(*, product_id=None, equipment_id=None, shift=None):
    """Filtres demandes vers objets. Produit ou equipement inconnu (ou d'une autre entreprise, cache par la RLS) :
    404, comme un site. Poste hors des postes actifs : 400."""
    product = equipment = None
    if product_id:
        product = ProductRoute.objects.filter(pk=product_id).first()
        if product is None:
            raise Http404
    if equipment_id:
        equipment = Equipment.objects.filter(pk=equipment_id).first()
        if equipment is None:
            raise Http404
    if shift:
        if shift not in {s["code"] for s in production_selectors.active_shifts()}:
            raise ValidationError({"shift": ["Poste inconnu ou inactif."]})
    return Filters(product=product, equipment=equipment, shift=shift or None)


def options(site=None):
    """Choix des filtres : produits (parcours actifs), equipements actifs (ceux du site s'il y en a un), postes
    actifs."""
    equipment = Equipment.objects.filter(is_active=True).order_by("code")
    if site is not None:
        equipment = equipment.filter(site_id=site.id)
    return {
        "products": [{"id": str(r.id), "name": r.name}
                     for r in ProductRoute.objects.filter(is_active=True).order_by("name")],
        "equipment": [{"id": str(e.id), "code": e.code, "name": e.name} for e in equipment],
        "shifts": [{"code": s["code"], "label": s["label"]} for s in production_selectors.active_shifts()],
    }
