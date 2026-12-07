from rest_framework import serializers

from dashboard.selectors import PERIODS


class FilterFieldsMixin(serializers.Serializer):
    product = serializers.UUIDField(required=False, allow_null=True, help_text="Produit (parcours)")
    equipment = serializers.UUIDField(required=False, allow_null=True, help_text="Équipement")
    shift = serializers.CharField(required=False, allow_blank=True, allow_null=True, help_text="Poste (code)")


class DashboardQuerySerializer(FilterFieldsMixin):
    days = serializers.ChoiceField(choices=PERIODS, required=False)
    site = serializers.UUIDField(required=False, allow_null=True,
                                 help_text="Site (usine). Vide : toute l'entreprise. Imposé pour un utilisateur rattaché.")


class ThresholdSerializer(serializers.Serializer):
    code = serializers.CharField()
    label = serializers.CharField()
    unit = serializers.CharField()
    direction = serializers.CharField()
    help = serializers.CharField()
    green = serializers.DecimalField(max_digits=12, decimal_places=2)
    red = serializers.DecimalField(max_digits=12, decimal_places=2)
    default_green = serializers.DecimalField(max_digits=12, decimal_places=2)
    default_red = serializers.DecimalField(max_digits=12, decimal_places=2)
    is_default = serializers.BooleanField()


class ThresholdWriteSerializer(serializers.Serializer):
    green = serializers.DecimalField(max_digits=12, decimal_places=2)
    red = serializers.DecimalField(max_digits=12, decimal_places=2)


class TargetWriteSerializer(serializers.Serializer):
    article = serializers.UUIDField()
    year = serializers.IntegerField(min_value=2000, max_value=2100)
    months = serializers.ListField(child=serializers.CharField(allow_null=True, allow_blank=True), min_length=12,
                                   max_length=12, help_text="12 cibles en unité de base, vide ou null : pas de cible")
    reason_code = serializers.CharField(required=False, allow_blank=True, default="",
                                        help_text="Motif obligatoire quand une cible déjà saisie change")
    reason_comment = serializers.CharField(required=False, allow_blank=True, default="")
    site = serializers.UUIDField(required=False, allow_null=True,
                                 help_text="Site (usine). Vide : toute l'entreprise. Imposé pour un utilisateur rattaché.")


class TargetQuerySerializer(serializers.Serializer):
    year = serializers.IntegerField(min_value=2000, max_value=2100, required=False)
    site = serializers.UUIDField(required=False, allow_null=True,
                                 help_text="Site (usine). Vide : toute l'entreprise. Imposé pour un utilisateur rattaché.")


class GapQuerySerializer(serializers.Serializer):
    period = serializers.ChoiceField(choices=["jour", "semaine", "mois"], required=False, default="mois")
    site = serializers.UUIDField(required=False, allow_null=True,
                                 help_text="Site (usine). Vide : toute l'entreprise. Imposé pour un utilisateur rattaché.")


class ReportQuerySerializer(serializers.Serializer):
    month = serializers.CharField(required=False, allow_blank=True, help_text="AAAA-MM, défaut : le mois en cours")
    site = serializers.UUIDField(required=False, allow_null=True,
                                 help_text="Site (usine). Vide : toute l'entreprise. Imposé pour un utilisateur rattaché.")


class AuditDossierSerializer(serializers.Serializer):
    date_from = serializers.DateField(required=False, allow_null=True, help_text="Début inclus. Défaut : 1er janvier.")
    date_to = serializers.DateField(required=False, allow_null=True, help_text="Fin incluse. Défaut : aujourd'hui.")
    site = serializers.UUIDField(required=False, allow_null=True,
                                 help_text="Site (usine). Vide : toute l'entreprise. Imposé pour un utilisateur rattaché.")
    product = serializers.UUIDField(required=False, allow_null=True, help_text="Produit (parcours). Vide : tous.")
    lot = serializers.UUIDField(required=False, allow_null=True,
                                help_text="Lot du test de traçabilité. Vide : dernier lot bio expédié de la période.")
    lot_code = serializers.CharField(required=False, allow_blank=True, max_length=100,
                                     help_text="Ou code interne ou n° de lot fournisseur du lot à tester.")
    producers = serializers.BooleanField(required=False, default=False,
                                         help_text="Afficher le nom des producteurs (sinon un numéro).")


class ExportSerializer(FilterFieldsMixin):
    kind = serializers.ChoiceField(choices=["report", "tile"])
    month = serializers.CharField(required=False, allow_blank=True)
    tile = serializers.CharField(required=False)
    days = serializers.IntegerField(required=False, default=30)
    site = serializers.UUIDField(required=False, allow_null=True,
                                 help_text="Site (usine). Vide : toute l'entreprise. Imposé pour un utilisateur rattaché.")


class OptionsSerializer(serializers.Serializer):
    fictive = serializers.BooleanField(help_text="Montrer les indicateurs du groupe C avec des chiffres fictifs")


class SavedViewWriteSerializer(FilterFieldsMixin):
    days = serializers.ChoiceField(choices=PERIODS)
    site = serializers.UUIDField(required=False, allow_null=True)


class SavedViewSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    label = serializers.CharField()
    days = serializers.IntegerField()
    site = serializers.UUIDField(source="site_id", allow_null=True)
    product = serializers.UUIDField(source="product_id", allow_null=True)
    equipment = serializers.UUIDField(source="equipment_id", allow_null=True)
    shift = serializers.CharField(source="shift_code")
    is_default = serializers.BooleanField()


class StockLevelQuerySerializer(serializers.Serializer):
    site = serializers.UUIDField(required=False, allow_null=True,
                                 help_text="Site (usine). Vide : toute l'entreprise. Imposé pour un utilisateur rattaché.")


class StockLevelWriteSerializer(serializers.Serializer):
    article = serializers.UUIDField()
    site = serializers.UUIDField(required=False, allow_null=True,
                                 help_text="Site (usine). Vide : seuils de l'entreprise.")
    minimum = serializers.DecimalField(max_digits=18, decimal_places=3, required=False, allow_null=True, default=None)
    safety = serializers.DecimalField(max_digits=18, decimal_places=3, required=False, allow_null=True, default=None)
    maximum = serializers.DecimalField(max_digits=18, decimal_places=3, required=False, allow_null=True, default=None)

    def to_internal_value(self, data):
        # Une case videe dans l'ecran arrive en texte vide : pas de seuil.
        if hasattr(data, "copy"):
            data = data.copy()
            for field in ("minimum", "safety", "maximum"):
                if data.get(field) == "":
                    data[field] = None
        return super().to_internal_value(data)


class StockLevelRowSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    code = serializers.CharField()
    name = serializers.CharField()
    article_type = serializers.CharField()
    unit = serializers.CharField()
    stock = serializers.DecimalField(max_digits=18, decimal_places=3)
    daily_exits = serializers.DecimalField(max_digits=18, decimal_places=3, allow_null=True)
    cover_days = serializers.DecimalField(max_digits=12, decimal_places=1, allow_null=True)
    minimum = serializers.DecimalField(max_digits=18, decimal_places=3, allow_null=True)
    safety = serializers.DecimalField(max_digits=18, decimal_places=3, allow_null=True)
    maximum = serializers.DecimalField(max_digits=18, decimal_places=3, allow_null=True)
    status = serializers.CharField(allow_null=True)
    status_label = serializers.CharField()
