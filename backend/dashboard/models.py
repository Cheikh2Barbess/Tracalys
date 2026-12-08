from django.conf import settings
from django.db import models
from django.db.models import Q

from core.models import TenantModel
from dashboard.indicators import THRESHOLDS


class DashboardThreshold(TenantModel):
    """Seuil d'un indicateur choisi par l'entreprise. Sans ligne : la valeur par defaut s'applique."""

    code = models.CharField("indicateur", max_length=40, choices=[(c, v["label"]) for c, v in THRESHOLDS.items()])
    green = models.DecimalField("seuil vert", max_digits=12, decimal_places=2)
    red = models.DecimalField("seuil rouge", max_digits=12, decimal_places=2)

    class Meta:
        verbose_name = "seuil du tableau de bord"
        constraints = [models.UniqueConstraint(fields=["tenant", "code"], name="dashboardthreshold_unique_code")]

    def __str__(self):
        return self.code


class ProductionTarget(TenantModel):
    """Cible de production d'un article pour un mois (Sollwert), en unite de base. Saisie par l'Admin.

    Le reel (Istwert) vient des declarations d'etape qui produisent cet article, hors declarations annulees.
    """

    article = models.ForeignKey("catalog.Article", on_delete=models.PROTECT, related_name="+")
    month = models.DateField("mois (premier jour)")
    # Site de la cible : vide = cible de l'entreprise (sans site). Une cible par article, mois et site.
    site = models.ForeignKey("tenants.Site", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    quantity = models.DecimalField("cible", max_digits=18, decimal_places=3)

    class Meta:
        verbose_name = "cible de production"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "article", "month", "site"], nulls_distinct=False,
                                    name="productiontarget_unique_month_site"),
            models.CheckConstraint(condition=Q(quantity__gt=0), name="productiontarget_positive"),
        ]


class DataExport(TenantModel):
    """Export fait depuis le tableau de bord (CSV) ou dossier de preuves d'audit genere : qui, quoi, quelle periode, combien de lignes. INSERTION SEULE.

    Les donnees sortent de Tracalys : chaque sortie laisse une trace qui ne se modifie pas.
    """

    class Kind(models.TextChoices):
        REPORT = "report", "Rapport de période"
        TILE = "tile", "Indicateur du tableau de bord"
        DOSSIER = "dossier_audit", "Dossier de preuves d'audit"
        REGISTRE = "registre", "Registre de production"

    kind = models.CharField("type", max_length=20, choices=Kind.choices)
    params = models.JSONField("paramètres", default=dict)
    row_count = models.PositiveIntegerField("lignes exportées")
    user = models.ForeignKey("tenants.User", on_delete=models.PROTECT, related_name="+")

    class Meta:
        verbose_name = "export de données"

    def __str__(self):
        return f"{self.kind} {self.params}"


class DashboardOption(TenantModel):
    """Option d'affichage du tableau de bord reglee par l'Admin. Sans ligne : desactivee.

    « fictive » : montrer les indicateurs du groupe C (TRS, energie, OF...) avec des chiffres inventes, marques
    « Fictif » (decision du proprietaire, 28/11/2026). Jamais dans le rapport ni l'export.
    """

    class Code(models.TextChoices):
        FICTIVE = "fictive", "Indicateurs fictifs (groupe C)"

    code = models.CharField("option", max_length=20, choices=Code.choices)
    enabled = models.BooleanField("active", default=False)

    class Meta:
        verbose_name = "option du tableau de bord"
        constraints = [models.UniqueConstraint(fields=["tenant", "code"], name="dashboardoption_unique_code")]

    def __str__(self):
        return self.code


class SavedView(TenantModel):
    """Vue enregistree du tableau de bord : une combinaison de filtres d'un utilisateur, sous un nom construit a
    partir des filtres (pas de texte libre). Une seule vue par defaut par utilisateur : le tableau de bord s'ouvre
    dessus. Preference personnelle : son auteur la supprime quand il veut."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    label = models.CharField("nom", max_length=200)
    days = models.PositiveIntegerField("période (jours)")
    site = models.ForeignKey("tenants.Site", on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    product = models.ForeignKey("production.ProductRoute", on_delete=models.CASCADE, null=True, blank=True,
                                related_name="+")
    equipment = models.ForeignKey("production.Equipment", on_delete=models.CASCADE, null=True, blank=True,
                                  related_name="+")
    shift_code = models.CharField("poste", max_length=20, blank=True)
    is_default = models.BooleanField("par défaut", default=False)

    class Meta:
        verbose_name = "vue enregistrée du tableau de bord"
        constraints = [
            models.UniqueConstraint(fields=["user", "days", "site", "product", "equipment", "shift_code"],
                                    nulls_distinct=False, name="savedview_unique_combination"),
            models.UniqueConstraint(fields=["user"], condition=models.Q(is_default=True),
                                    name="savedview_one_default_per_user"),
        ]

    def __str__(self):
        return self.label


class StockLevel(TenantModel):
    """Seuils de stock d'un article, en unite de base : minimum (rupture proche), stock de securite, maximum
    (surstock). Saisis par l'Admin. Site vide = seuils de l'entreprise. Un seuil vide ne s'applique pas."""

    article = models.ForeignKey("catalog.Article", on_delete=models.PROTECT, related_name="+")
    site = models.ForeignKey("tenants.Site", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    minimum = models.DecimalField("stock minimum", max_digits=18, decimal_places=3, null=True, blank=True)
    safety = models.DecimalField("stock de sécurité", max_digits=18, decimal_places=3, null=True, blank=True)
    maximum = models.DecimalField("stock maximum", max_digits=18, decimal_places=3, null=True, blank=True)

    class Meta:
        verbose_name = "seuils de stock"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "article", "site"], nulls_distinct=False,
                                    name="stocklevel_unique_article_site"),
        ]
