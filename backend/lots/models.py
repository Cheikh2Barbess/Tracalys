from django.conf import settings
from django.db import models
from django.db.models import F, Q

from catalog.models import OrganicStatus
from core.models import TenantModel


class Lot(TenantModel):
    """Lot de matiere, d'emballage ou de produit. Jamais supprime.

    Le stock d'un lot n'est PAS stocke ici : c'est la somme de ses mouvements (voir selectors.py).
    L'etat « epuise » (solde = 0) et « perime » (DLC depassee) sont calcules, pas stockes.
    """

    class Status(models.TextChoices):
        DISPONIBLE = "disponible", "Disponible"
        BLOQUE = "bloque", "Bloqué"
        DETRUIT = "detruit", "Détruit"

    class DateType(models.TextChoices):
        DLC = "dlc", "DLC (à consommer jusqu'au)"
        DDM = "ddm", "DDM (à consommer de préférence avant)"

    article = models.ForeignKey("catalog.Article", on_delete=models.PROTECT, related_name="lots")
    code = models.CharField("code interne", max_length=80)
    supplier = models.ForeignKey(
        "catalog.Partner", on_delete=models.PROTECT, null=True, blank=True, related_name="supplied_lots"
    )
    supplier_lot_code = models.CharField("n° de lot fournisseur", max_length=100, blank=True)
    date_type = models.CharField("type de date", max_length=3, choices=DateType.choices, blank=True)
    expiry_date = models.DateField("DLC ou DDM", null=True, blank=True)
    production_date = models.DateField("date d'entrée ou de fabrication")
    status = models.CharField("statut", max_length=20, choices=Status.choices, default=Status.DISPONIBLE)
    block_code = models.CharField("code du motif de blocage", max_length=40, blank=True)
    block_reason = models.TextField("motif de blocage (libellé et précision)", blank=True)
    reception_temperature_c = models.DecimalField(
        "température à réception (°C)", max_digits=5, decimal_places=1, null=True, blank=True
    )
    reception_visual_ok = models.BooleanField("conformité visuelle", null=True, blank=True)
    # Vide pour un emballage (sans objet) et pour les lots crees avant le suivi bio.
    organic_status = models.CharField(
        "statut bio", max_length=20, choices=OrganicStatus.choices, blank=True, default=""
    )
    parcel = models.ForeignKey(
        "catalog.Parcel", on_delete=models.PROTECT, null=True, blank=True, related_name="lots"
    )
    # Site (usine) ou se trouve le lot. Vide quand l'entreprise n'a declare aucun site.
    site = models.ForeignKey("tenants.Site", on_delete=models.PROTECT, null=True, blank=True, related_name="lots")
    # Reception (fiche papier du pilote, 05/12/2026). Recopies sur un lot cree par transfert partiel.
    variety = models.ForeignKey("catalog.ListValue", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    harvest_date = models.DateField("date de récolte", null=True, blank=True)
    truck_plate = models.CharField("plaque du camion", max_length=20, blank=True)
    carrier = models.ForeignKey("catalog.ListValue", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    # Fruits frais export (reponse du pilote, 08/12/2026) : calibre choisi a l'etape de calibrage, herite ensuite.
    caliber = models.ForeignKey("catalog.ListValue", on_delete=models.PROTECT, null=True, blank=True,
                                related_name="+", verbose_name="calibre")

    class Meta:
        verbose_name = "lot"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="lot_unique_code_per_tenant"),
            models.CheckConstraint(
                condition=Q(expiry_date__isnull=True) | ~Q(date_type=""), name="lot_expiry_has_date_type"
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "article", "status"]),
            models.Index(fields=["tenant", "supplier_lot_code"]),
        ]

    def __str__(self):
        return self.code


class ReceptionPallet(TenantModel):
    """Pesee d'une palette a la reception (fiche papier du pilote). INSERTION SEULE.

    La quantite du lot = somme des poids de fruits moins somme des dechets, en kg.
    """

    lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="pallets")
    number = models.PositiveSmallIntegerField("n° de palette")
    crate_count = models.PositiveIntegerField("nombre de caisses")
    pallet_tare_kg = models.DecimalField("poids de la palette vide (kg)", max_digits=10, decimal_places=3)
    fruit_weight_kg = models.DecimalField("poids des fruits (kg)", max_digits=12, decimal_places=3)
    waste_kg = models.DecimalField("déchets (kg)", max_digits=12, decimal_places=3, default=0)

    # Tri avant la pesee (reponse du proprietaire, 08/12/2026) : chaque palette pesee porte des fruits deja tries,
    # murs ou pas murs. Les dechets du tri sont separes en pourris et abimes (leur somme = waste_kg).
    class Ripeness(models.TextChoices):
        MUR = "mur", "Mûrs (vers le lavage)"
        PAS_MUR = "pas_mur", "Pas mûrs (vers le mûrissement)"

    ripeness = models.CharField("maturité", max_length=10, choices=Ripeness.choices, blank=True)
    rotten_kg = models.DecimalField("pourris (kg)", max_digits=12, decimal_places=3, default=0)
    damaged_kg = models.DecimalField("abîmés (kg)", max_digits=12, decimal_places=3, default=0)

    class Meta:
        verbose_name = "palette pesée à la réception"
        ordering = ["number"]
        constraints = [
            models.UniqueConstraint(fields=["lot", "number"], name="pallet_unique_number_per_lot"),
            models.CheckConstraint(condition=Q(crate_count__gt=0), name="pallet_crates_positive"),
            models.CheckConstraint(condition=Q(pallet_tare_kg__gte=0), name="pallet_tare_not_negative"),
            models.CheckConstraint(condition=Q(fruit_weight_kg__gt=0), name="pallet_fruit_positive"),
            models.CheckConstraint(condition=Q(waste_kg__gte=0) & Q(waste_kg__lte=F("fruit_weight_kg")),
                                   name="pallet_waste_within_fruit"),
            models.CheckConstraint(condition=Q(rotten_kg__gte=0) & Q(damaged_kg__gte=0),
                                   name="pallet_sort_waste_not_negative"),
        ]


class Movement(TenantModel):
    """Mouvement de stock. INSERTION SEULE (trigger + REVOKE) : une correction est un contre-mouvement.

    `quantity` est signee, dans l'unite de base de l'article : positive en entree, negative en sortie.
    """

    class Type(models.TextChoices):
        RECEPTION = "reception", "Réception"
        PRODUCTION = "production", "Production"
        CONSOMMATION = "consommation", "Consommation"
        EXPEDITION = "expedition", "Expédition"
        AJUSTEMENT = "ajustement", "Ajustement d'inventaire"
        REBUT = "rebut", "Rebut ou perte"
        DESTRUCTION = "destruction", "Destruction"
        RETOUR = "retour", "Retour client"
        ANNULATION = "annulation", "Annulation"
        TRANSFERT = "transfert", "Transfert entre sites"

    # Un transfert partiel cree un lot a l'usine d'arrivee : son premier mouvement est un transfert (positif).
    ENTRY_TYPES = {Type.RECEPTION, Type.PRODUCTION, Type.RETOUR, Type.TRANSFERT}
    EXIT_TYPES = {Type.CONSOMMATION, Type.EXPEDITION, Type.REBUT, Type.DESTRUCTION}

    lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="movements")
    movement_type = models.CharField("type", max_length=20, choices=Type.choices)
    quantity = models.DecimalField("quantité (unité de base, signée)", max_digits=18, decimal_places=3)
    partner = models.ForeignKey("catalog.Partner", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    reverses = models.OneToOneField(
        "self", on_delete=models.PROTECT, null=True, blank=True, related_name="reversed_by"
    )
    reason = models.TextField("motif", blank=True)
    # Code du motif quand il vient d'une liste fermee (annulation, double validation). Vide pour les anciennes lignes.
    reason_code = models.CharField("motif (code)", max_length=40, blank=True)
    occurred_at = models.DateTimeField("date réelle déclarée")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+")
    # Saisie faite apres coup (date reelle bien avant l'heure du serveur) : motif code obligatoire.
    late_reason_code = models.CharField("motif de saisie tardive (code)", max_length=40, blank=True)
    late_comment = models.TextField("précision sur la saisie tardive", blank=True)

    class Meta:
        verbose_name = "mouvement"
        constraints = [
            models.CheckConstraint(condition=~Q(quantity=0), name="movement_quantity_not_zero"),
            models.CheckConstraint(
                condition=~Q(movement_type="annulation") | Q(reverses__isnull=False),
                name="movement_reversal_has_origin",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "lot", "occurred_at"]),
            models.Index(fields=["tenant", "movement_type"]),
        ]


class LotLink(TenantModel):
    """Genealogie : le lot parent entre dans la composition du lot enfant. INSERTION SEULE.

    Ecrite par la declaration de production (US-08). Base des recherches amont et aval.
    """

    parent_lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="child_links")
    child_lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="parent_links")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+")

    class Meta:
        verbose_name = "lien de généalogie"
        constraints = [
            models.CheckConstraint(condition=~Q(parent_lot=F("child_lot")), name="lotlink_not_self"),
        ]
        indexes = [
            models.Index(fields=["tenant", "parent_lot"]),
            models.Index(fields=["tenant", "child_lot"]),
        ]


class ApprovalRequest(TenantModel):
    """US-20 Double validation : demande d'une action sensible, executee seulement apres la validation
    d'un 2e utilisateur d'un autre role. Jamais supprimee : son statut evolue, chaque etape est auditee."""

    class Action(models.TextChoices):
        RELEASE = "release", "Débloquer le lot"
        DESTROY = "destroy", "Détruire le lot"
        SCRAP = "scrap", "Rebut ou perte"
        ADJUST = "adjust", "Ajustement de stock"

    class Status(models.TextChoices):
        PENDING = "pending", "En attente"
        APPROVED = "approved", "Validée"
        REJECTED = "rejected", "Refusée"
        CANCELLED = "cancelled", "Annulée"

    action = models.CharField("action", max_length=20, choices=Action.choices)
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="approval_requests")
    quantity = models.DecimalField(
        "quantité (unité de base, signée pour un ajustement)", max_digits=18, decimal_places=3, null=True, blank=True
    )
    reason_code = models.CharField("motif (code)", max_length=40)
    comment = models.TextField("précision", blank=True)
    status = models.CharField("statut", max_length=20, choices=Status.choices, default=Status.PENDING)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    requested_role = models.CharField("rôle du demandeur", max_length=20)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    decided_role = models.CharField("rôle du validateur", max_length=20, blank=True)
    decided_at = models.DateTimeField("date de décision", null=True, blank=True)
    decision_code = models.CharField("motif du refus (code)", max_length=40, blank=True)
    decision_comment = models.TextField("précision du refus", blank=True)
    movement = models.OneToOneField(
        Movement, on_delete=models.PROTECT, null=True, blank=True, related_name="approval",
        help_text="Mouvement cree par la validation (rebut, ajustement, destruction).",
    )

    class Meta:
        verbose_name = "demande de double validation"
        constraints = [
            # Garde-fou en base : le validateur n'est jamais le demandeur.
            models.CheckConstraint(
                condition=Q(decided_by__isnull=True) | ~Q(decided_by=F("requested_by")) | Q(status="cancelled"),
                name="approval_not_self_decided",
            ),
            models.CheckConstraint(
                condition=Q(action__in=["release", "destroy"]) | Q(quantity__isnull=False),
                name="approval_quantity_required",
            ),
        ]
        indexes = [models.Index(fields=["tenant", "status", "created_at"])]


class QualityCheck(TenantModel):
    """Controle qualite d'un lot (produit fini ou vrac seche avant expedition). INSERTION SEULE.

    Chaque critere est coche conforme ou non conforme (liste fermee, pas de texte libre). Un controle non
    conforme bloque le lot dans la meme transaction.
    """

    class Result(models.TextChoices):
        CONFORME = "conforme", "Conforme"
        NON_CONFORME = "non_conforme", "Non conforme"

    lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="quality_checks")
    checks = models.JSONField("critères", help_text="{code_critère: \"ok\" | \"nok\"}")
    moisture_pct = models.DecimalField("humidité mesurée (%)", max_digits=5, decimal_places=2, null=True, blank=True)
    # Mesures du pilote (reponses du 05/12/2026). Hors specification de l'article : critere non conforme.
    aw = models.DecimalField("activité de l'eau (aw)", max_digits=4, decimal_places=3, null=True, blank=True)
    ph = models.DecimalField("pH", max_digits=4, decimal_places=2, null=True, blank=True)
    result = models.CharField("résultat", max_length=20, choices=Result.choices)
    comment = models.TextField("précision", blank=True)
    checked_at = models.DateTimeField("date du contrôle")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+")

    class Meta:
        verbose_name = "contrôle qualité"
        indexes = [models.Index(fields=["tenant", "lot", "checked_at"])]


class LotTransfer(TenantModel):
    """Transfert d'un lot d'une usine a une autre. INSERTION SEULE.

    Tout le stock : le lot change de site et garde son code (les etiquettes restent valables).
    Une partie : un nouveau lot nait a l'usine d'arrivee, enfant du lot d'origine (genealogie et rappel suivis),
    avec un mouvement de transfert negatif sur l'origine et positif sur le nouveau lot.
    """

    source_lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="transfers_out")
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="transfers_in",
                            help_text="Lot a l'arrivee : le meme lot (tout le stock) ou le nouveau lot (une partie).")
    from_site = models.ForeignKey("tenants.Site", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    to_site = models.ForeignKey("tenants.Site", on_delete=models.PROTECT, related_name="+")
    quantity = models.DecimalField("quantité (unité de base)", max_digits=18, decimal_places=3)
    occurred_at = models.DateTimeField("date réelle du transfert")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+")
    late_reason_code = models.CharField("motif de saisie tardive (code)", max_length=40, blank=True)
    late_comment = models.TextField("précision sur la saisie tardive", blank=True)

    class Meta:
        verbose_name = "transfert entre sites"
        constraints = [models.CheckConstraint(condition=Q(quantity__gt=0), name="transfer_quantity_positive")]
        indexes = [models.Index(fields=["tenant", "occurred_at"])]


class FefoDeviation(TenantModel):
    """Sortie qui n'a pas respecte le FEFO (premier perime, premier sorti). INSERTION SEULE.

    Ecrite au moment de la consommation ou de l'expedition : un autre lot du meme article, au meme site,
    disponible, non perime et avec du stock, expirait plus tot. La saisie n'est pas bloquee (le lot plus ancien
    peut etre inaccessible ou reserve a un client) : l'ecart est trace et compte au tableau de bord.
    """

    movement = models.OneToOneField(Movement, on_delete=models.PROTECT, related_name="fefo_deviation")
    lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="+")
    older_lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="+",
                                  help_text="Lot du meme article qui expirait le plus tot, au moment de la sortie.")
    days_earlier = models.PositiveIntegerField("jours d'avance du lot plus ancien")

    class Meta:
        verbose_name = "écart au FEFO"


class Downgrade(TenantModel):
    """Declassement : une partie d'un lot (morceaux non conformes) devient un autre produit. INSERTION SEULE.

    Reponse du pilote (05/12/2026) : les morceaux declasses deviennent un autre produit. Le nouveau lot est enfant
    du lot d'origine (genealogie et rappel suivis), avec une consommation sur l'origine et une production sur le
    nouveau lot.
    """

    source_lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="downgrades_out")
    lot = models.OneToOneField(Lot, on_delete=models.PROTECT, related_name="downgrade_origin")
    quantity = models.DecimalField("quantité déclassée (unité de base)", max_digits=18, decimal_places=3)
    reason_code = models.CharField("motif (code)", max_length=40)
    comment = models.TextField("précision", blank=True)
    occurred_at = models.DateTimeField("date réelle")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+")
    late_reason_code = models.CharField("motif de saisie tardive (code)", max_length=40, blank=True)
    late_comment = models.TextField("précision sur la saisie tardive", blank=True)

    class Meta:
        verbose_name = "déclassement"
        constraints = [models.CheckConstraint(condition=Q(quantity__gt=0), name="downgrade_quantity_positive")]
        indexes = [models.Index(fields=["tenant", "occurred_at"])]


class ReceptionSort(TenantModel):
    """Tri d'entree apres la reception. INSERTION SEULE.

    Rappel du proprietaire (08/12/2026) : a la reception, les mangues sont triees. Les pourries et les abimees sont
    ecartees. Les pas mures partent au murissement, les mures vont au lavage. Chaque classe gardee devient un lot
    enfant du lot recu (genealogie et rappel suivis). Les ecarts restent comptes par classe, pour le rendement.
    """

    source_lot = models.ForeignKey(Lot, on_delete=models.PROTECT, related_name="sorts")
    ripe_lot = models.OneToOneField(Lot, on_delete=models.PROTECT, null=True, blank=True,
                                    related_name="sorted_as_ripe")
    unripe_lot = models.OneToOneField(Lot, on_delete=models.PROTECT, null=True, blank=True,
                                      related_name="sorted_as_unripe")
    ripe_quantity = models.DecimalField("mûrs, vers le lavage", max_digits=18, decimal_places=3, default=0)
    unripe_quantity = models.DecimalField("pas mûrs, vers le mûrissement", max_digits=18, decimal_places=3,
                                          default=0)
    rotten_quantity = models.DecimalField("pourris, écartés", max_digits=18, decimal_places=3, default=0)
    damaged_quantity = models.DecimalField("abîmés, écartés", max_digits=18, decimal_places=3, default=0)
    # Vrai quand le tri est saisi palette par palette a la reception (tri avant la pesee) : pourris et abimes ne
    # sont jamais entres dans le lot, ils sont comptes ici pour le rendement mais ne sortent pas du stock.
    at_reception = models.BooleanField("saisi à la réception, palette par palette", default=False)
    occurred_at = models.DateTimeField("date réelle du tri")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+")
    late_reason_code = models.CharField("motif de saisie tardive (code)", max_length=40, blank=True)
    late_comment = models.TextField("précision sur la saisie tardive", blank=True)

    class Meta:
        verbose_name = "tri à la réception"
        constraints = [
            models.CheckConstraint(
                condition=Q(ripe_quantity__gte=0, unripe_quantity__gte=0, rotten_quantity__gte=0,
                            damaged_quantity__gte=0),
                name="reception_sort_quantities_positive"),
        ]
        indexes = [models.Index(fields=["tenant", "occurred_at"])]
