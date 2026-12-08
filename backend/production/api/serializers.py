"""Validation des entrees et mise en forme des sorties. Aucune regle metier ici (voir services.py)."""

from rest_framework import serializers

from lots import reasons as lot_reasons
from lots.models import Lot
from production import reasons
from production.models import Equipment, ProductionRun


class EquipmentSerializer(serializers.ModelSerializer):
    site = serializers.UUIDField(source="site_id", required=False, allow_null=True)
    site_name = serializers.CharField(source="site.name", default=None, read_only=True)

    class Meta:
        model = Equipment
        fields = ["id", "code", "name", "equipment_type", "site", "site_name", "is_active", "created_at", "updated_at"]
        read_only_fields = ["id", "created_at", "updated_at"]
        validators = []


class ShiftLabelMixin(serializers.Serializer):
    """Poste d'une declaration ou d'un arret, avec ses heures (libelles lus une fois par reponse)."""

    shift = serializers.CharField(source="shift_code")
    shift_label = serializers.SerializerMethodField()

    def get_shift_label(self, obj):
        from production.selectors import shift_labels

        root = self.root
        if not hasattr(root, "_shift_labels"):
            root._shift_labels = shift_labels()
        return root._shift_labels.get(obj.shift_code, "") if obj.shift_code else ""


class RunInputWriteSerializer(serializers.Serializer):
    lot = serializers.UUIDField()
    quantity = serializers.DecimalField(max_digits=15, decimal_places=3, help_text="Unité de base du lot (kg...)")
    returned_quantity = serializers.DecimalField(
        max_digits=15, decimal_places=3, required=False, allow_null=True, min_value=0,
        help_text="Sorti avec le reste puis remis en stock de mûrissement (pas assez mûr). Reste dans le lot.",
    )


class RunCreateSerializer(serializers.Serializer):
    step = serializers.ChoiceField(choices=ProductionRun.Step.choices)
    equipment = serializers.UUIDField(required=False, allow_null=True)
    site = serializers.UUIDField(required=False, allow_null=True)
    inputs = RunInputWriteSerializer(many=True)
    output_article = serializers.UUIDField()
    output_quantity = serializers.DecimalField(max_digits=15, decimal_places=3)
    output_unit = serializers.CharField(max_length=30, required=False, allow_blank=True, default="",
                                        help_text="Unité de base ou conditionnement (carton...)")
    waste_quantity = serializers.DecimalField(max_digits=15, decimal_places=3, required=False, allow_null=True)
    waste_code = serializers.ChoiceField(choices=list(reasons.WASTE), required=False, allow_blank=True, default="")
    waste_comment = serializers.CharField(required=False, allow_blank=True, default="")
    started_at = serializers.DateTimeField(required=False, allow_null=True)
    ended_at = serializers.DateTimeField(required=False, allow_null=True,
                                         help_text="Vide : l'heure du serveur (saisie au moment du geste).")
    date_type = serializers.ChoiceField(choices=Lot.DateType.choices, required=False, allow_blank=True, default="")
    expiry_date = serializers.DateField(required=False, allow_null=True)
    late_reason_code = serializers.ChoiceField(choices=list(lot_reasons.LATE_ENTRY), required=False, allow_blank=True,
                                               default="")
    late_comment = serializers.CharField(required=False, allow_blank=True, default="")
    shift = serializers.CharField(max_length=20, required=False, allow_blank=True, default="",
                                  help_text="Code du poste. Vide : le poste actif qui contient le début.")
    caliber = serializers.UUIDField(required=False, allow_null=True, help_text="Calibre (étape de calibrage).")
    package_count = serializers.IntegerField(required=False, allow_null=True, min_value=1,
                                             help_text="Nombre de colis (conditionnement).")
    bag_count = serializers.IntegerField(required=False, allow_null=True, min_value=1,
                                         help_text="Nombre de sachets (conditionnement).")


class RunInputSerializer(serializers.Serializer):
    lot_id = serializers.UUIDField(source="lot.id")
    lot_code = serializers.CharField(source="lot.code")
    article_code = serializers.CharField(source="lot.article.code")
    article_name = serializers.CharField(source="lot.article.name")
    base_unit = serializers.CharField(source="lot.article.base_unit")
    organic_status = serializers.CharField(source="lot.organic_status")
    parcel_code = serializers.CharField(source="lot.parcel.code", default=None)
    quantity = serializers.DecimalField(max_digits=18, decimal_places=3)
    returned_quantity = serializers.DecimalField(max_digits=18, decimal_places=3)


class RunSerializer(ShiftLabelMixin):
    id = serializers.UUIDField()
    step = serializers.CharField()
    step_label = serializers.CharField(source="get_step_display")
    equipment_code = serializers.CharField(source="equipment.code", default=None)
    equipment_name = serializers.CharField(source="equipment.name", default=None)
    site_name = serializers.CharField(source="site.name", default=None)
    output_lot_id = serializers.UUIDField(source="output_lot.id")
    output_lot_code = serializers.CharField(source="output_lot.code")
    output_article_code = serializers.CharField(source="output_lot.article.code")
    output_article_name = serializers.CharField(source="output_lot.article.name")
    organic_status = serializers.CharField(source="output_lot.organic_status")
    base_unit = serializers.CharField(source="output_lot.article.base_unit")
    inputs = RunInputSerializer(many=True, source="inputs.all")
    input_quantity = serializers.DecimalField(max_digits=18, decimal_places=3)
    output_quantity = serializers.DecimalField(max_digits=18, decimal_places=3)
    waste_quantity = serializers.DecimalField(max_digits=18, decimal_places=3)
    waste_code = serializers.CharField()
    waste_label = serializers.SerializerMethodField()
    unexplained_quantity = serializers.DecimalField(max_digits=18, decimal_places=3, allow_null=True)
    yield_pct = serializers.DecimalField(max_digits=7, decimal_places=2, allow_null=True)
    yield_min_pct = serializers.DecimalField(max_digits=5, decimal_places=2, allow_null=True)
    yield_max_pct = serializers.DecimalField(max_digits=5, decimal_places=2, allow_null=True)
    yield_status = serializers.CharField()
    started_at = serializers.DateTimeField()
    ended_at = serializers.DateTimeField()
    created_at = serializers.DateTimeField()
    late = serializers.BooleanField()
    late_reason_code = serializers.CharField()
    late_reason_label = serializers.SerializerMethodField()
    username = serializers.CharField(source="user.username", default=None)
    cancelled = serializers.SerializerMethodField()
    cancellable = serializers.SerializerMethodField()
    caliber_label = serializers.CharField(source="output_lot.caliber.label", default=None)
    package_count = serializers.IntegerField(allow_null=True)
    bag_count = serializers.IntegerField(allow_null=True)

    def get_cancellable(self, run):
        return getattr(run, "cancellable", None)

    def get_cancelled(self, run):
        c = getattr(run, "cancelled", None)
        if c is None:
            return None
        return {"at": c.created_at, "by": c.user.username if c.user else None, "reason_code": c.reason_code,
                "reason": lot_reasons.text(reasons.RUN_CANCEL, c.reason_code, c.comment)}

    def get_waste_label(self, run):
        return lot_reasons.text(reasons.WASTE, run.waste_code, run.waste_comment) if run.waste_code else ""

    def get_late_reason_label(self, run):
        if not run.late_reason_code:
            return ""
        return lot_reasons.text(lot_reasons.LATE_ENTRY, run.late_reason_code, run.late_comment)


class BalanceFilterSerializer(serializers.Serializer):
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)
    step = serializers.ChoiceField(choices=ProductionRun.Step.choices, required=False)
    site = serializers.UUIDField(required=False)


class StepTotalSerializer(serializers.Serializer):
    step = serializers.CharField()
    step_label = serializers.CharField()
    unit = serializers.CharField()
    runs = serializers.IntegerField()
    input_quantity = serializers.DecimalField(max_digits=18, decimal_places=3)
    output_quantity = serializers.DecimalField(max_digits=18, decimal_places=3)
    waste_quantity = serializers.DecimalField(max_digits=18, decimal_places=3)
    yield_pct = serializers.DecimalField(max_digits=7, decimal_places=2, allow_null=True)
    deviations = serializers.IntegerField()
    late_entries = serializers.IntegerField()


class AvailableLotSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    code = serializers.CharField()
    article_code = serializers.CharField(source="article.code")
    article_name = serializers.CharField(source="article.name")
    article_type = serializers.CharField(source="article.article_type")
    base_unit = serializers.CharField(source="article.base_unit")
    organic_status = serializers.CharField()
    parcel_code = serializers.CharField(source="parcel.code", default=None)
    site = serializers.UUIDField(source="site_id", allow_null=True)
    site_name = serializers.CharField(source="site.name", default=None)
    balance = serializers.DecimalField(max_digits=18, decimal_places=3)
    expiry_date = serializers.DateField(allow_null=True)


class RunCancelSerializer(serializers.Serializer):
    reason_code = serializers.ChoiceField(choices=list(reasons.RUN_CANCEL))
    comment = serializers.CharField(required=False, allow_blank=True, default="")


class StepSettingSerializer(serializers.Serializer):
    code = serializers.CharField(read_only=True)
    label = serializers.CharField(read_only=True)
    is_active = serializers.BooleanField(read_only=True)
    position = serializers.IntegerField(read_only=True)


class StepChoiceSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=40)
    is_active = serializers.BooleanField()


class StepConfigureSerializer(serializers.Serializer):
    """Liste ordonnee des etapes voulues. Les etapes non citees sont desactivees."""

    steps = StepChoiceSerializer(many=True, allow_empty=True)


class RouteSerializer(serializers.Serializer):
    id = serializers.UUIDField(read_only=True)
    name = serializers.CharField(read_only=True)
    is_active = serializers.BooleanField(read_only=True)
    steps = serializers.ListField(source="step_rows", child=serializers.DictField(), read_only=True)
    articles = serializers.SerializerMethodField()

    def get_articles(self, route):
        return [{"id": str(a["id"]), "code": a["code"], "name": a["name"]} for a in route.article_rows]


class RouteWriteSerializer(serializers.Serializer):
    """Parcours complet : nom, etat, etapes permises (codes) et articles rattaches (identifiants)."""

    name = serializers.CharField(max_length=100, allow_blank=True, trim_whitespace=True)
    is_active = serializers.BooleanField(default=True)
    steps = serializers.ListField(child=serializers.CharField(max_length=20), allow_empty=True)
    articles = serializers.ListField(child=serializers.UUIDField(), allow_empty=True)


# Arrets de ligne -------------------------------------------------------------------


class StopCreateSerializer(serializers.Serializer):
    equipment = serializers.UUIDField()
    cause_code = serializers.CharField(max_length=40)
    comment = serializers.CharField(required=False, allow_blank=True, default="")
    started_at = serializers.DateTimeField(required=False, allow_null=True,
                                           help_text="Vide : maintenant (l'arret commence au moment de la saisie).")
    ended_at = serializers.DateTimeField(required=False, allow_null=True, help_text="Vide : arret en cours.")
    shift = serializers.CharField(max_length=20, required=False, allow_blank=True, default="",
                                  help_text="Code du poste. Vide : le poste actif qui contient le début.")


class StopEndSerializer(serializers.Serializer):
    ended_at = serializers.DateTimeField(required=False, allow_null=True, help_text="Vide : maintenant.")


class StopCancelSerializer(serializers.Serializer):
    reason_code = serializers.CharField(max_length=40)
    comment = serializers.CharField(required=False, allow_blank=True, default="")


class StopSerializer(ShiftLabelMixin):
    id = serializers.UUIDField()
    equipment_id = serializers.UUIDField()
    equipment_code = serializers.CharField(source="equipment.code")
    equipment_name = serializers.CharField(source="equipment.name")
    site_name = serializers.CharField(source="site.name", default=None)
    started_at = serializers.DateTimeField()
    ended_at = serializers.DateTimeField(allow_null=True)
    ongoing = serializers.BooleanField()
    duration_hours = serializers.FloatField()
    cause_code = serializers.CharField()
    cause_label = serializers.CharField()
    planned = serializers.BooleanField()
    username = serializers.CharField(source="user.username", default=None)
    ended_by = serializers.CharField(source="ended_by.username", default=None)
    cancelled = serializers.SerializerMethodField()

    def get_cancelled(self, stop):
        if not stop.cancelled_at:
            return None
        return {"at": stop.cancelled_at, "by": stop.cancelled_by.username if stop.cancelled_by else None,
                "reason_code": stop.cancel_reason_code, "reason": stop.cancel_reason}


# Fiche four ---------------------------------------------------------------------------------------------------


class TrolleyLoadSerializer(serializers.Serializer):
    equipment = serializers.UUIDField()
    lot = serializers.UUIDField()
    trolley_code = serializers.CharField(max_length=20)
    tray_count = serializers.IntegerField(min_value=1, max_value=500)
    temp_in_c = serializers.DecimalField(max_digits=5, decimal_places=1)
    rh_in_pct = serializers.DecimalField(max_digits=4, decimal_places=1)
    loaded_at = serializers.DateTimeField(required=False, allow_null=True, help_text="Vide : maintenant.")
    late_reason_code = serializers.ChoiceField(choices=list(lot_reasons.LATE_ENTRY), required=False, allow_blank=True,
                                               default="")
    late_comment = serializers.CharField(required=False, allow_blank=True, default="")


class TrolleyUnloadSerializer(serializers.Serializer):
    temp_out_c = serializers.DecimalField(max_digits=5, decimal_places=1)
    rh_out_pct = serializers.DecimalField(max_digits=4, decimal_places=1)
    unloaded_at = serializers.DateTimeField(required=False, allow_null=True, help_text="Vide : maintenant.")


class TrolleySerializer(serializers.Serializer):
    id = serializers.UUIDField()
    equipment_id = serializers.UUIDField()
    equipment_code = serializers.CharField(source="equipment.code")
    equipment_name = serializers.CharField(source="equipment.name")
    site_name = serializers.CharField(source="site.name", default=None)
    lot_id = serializers.UUIDField()
    lot_code = serializers.CharField(source="lot.code")
    article_name = serializers.CharField(source="lot.article.name")
    trolley_code = serializers.CharField()
    tray_count = serializers.IntegerField()
    loaded_at = serializers.DateTimeField()
    temp_in_c = serializers.DecimalField(max_digits=5, decimal_places=1)
    rh_in_pct = serializers.DecimalField(max_digits=4, decimal_places=1)
    unloaded_at = serializers.DateTimeField(allow_null=True)
    temp_out_c = serializers.DecimalField(max_digits=5, decimal_places=1, allow_null=True)
    rh_out_pct = serializers.DecimalField(max_digits=4, decimal_places=1, allow_null=True)
    duration_hours = serializers.SerializerMethodField()
    username = serializers.CharField(source="user.username", default=None)
    unloaded_by = serializers.CharField(source="unloaded_by.username", default=None)
    late = serializers.SerializerMethodField()
    cancelled = serializers.SerializerMethodField()

    def get_duration_hours(self, t):
        if t.unloaded_at is None:
            return None
        return round((t.unloaded_at - t.loaded_at).total_seconds() / 3600, 2)

    def get_late(self, t):
        return bool(t.late_reason_code)

    def get_cancelled(self, t):
        if not t.cancelled_at:
            return None
        from production import reasons as production_reasons

        return {"at": t.cancelled_at, "by": t.cancelled_by.username if t.cancelled_by else None,
                "reason": lot_reasons.text(production_reasons.TROLLEY_CANCEL, t.cancel_reason_code, t.cancel_comment)}


# Postes et passation ------------------------------------------------------------------------------------------

class ShiftRowSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=20)
    is_active = serializers.BooleanField()
    start = serializers.TimeField(required=False, allow_null=True)
    end = serializers.TimeField(required=False, allow_null=True)


class ShiftConfigureSerializer(serializers.Serializer):
    shifts = ShiftRowSerializer(many=True)


class HandoverPointWriteSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=40)
    lot = serializers.UUIDField(required=False, allow_null=True)
    equipment = serializers.UUIDField(required=False, allow_null=True)
    comment = serializers.CharField(required=False, allow_blank=True, default="", max_length=500)


class HandoverCreateSerializer(serializers.Serializer):
    shift = serializers.CharField(max_length=20)
    shift_date = serializers.DateField(required=False, allow_null=True,
                                       help_text="Jour où le poste a commencé. Vide : le dernier poste commencé.")
    site = serializers.UUIDField(required=False, allow_null=True)
    points = HandoverPointWriteSerializer(many=True)


class HandoverSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    shift = serializers.CharField(source="shift_code")
    shift_label = serializers.CharField()
    shift_start = serializers.DateTimeField()
    shift_end = serializers.DateTimeField()
    site = serializers.SerializerMethodField()
    author = serializers.CharField(source="user.username", default=None)
    author_name = serializers.SerializerMethodField()
    created_at = serializers.DateTimeField()
    points = serializers.JSONField()
    summary = serializers.JSONField()
    acknowledged = serializers.SerializerMethodField()

    def get_site(self, h):
        return {"id": str(h.site_id), "name": h.site.name} if h.site_id else None

    def get_author_name(self, h):
        return (h.user.get_full_name() or h.user.username) if h.user else None

    def get_acknowledged(self, h):
        ack = getattr(h, "ack", None)
        if ack is None:
            return None
        return {"by": ack.user.username if ack.user else None,
                "name": (ack.user.get_full_name() or ack.user.username) if ack.user else None, "at": ack.created_at}


class RegisterFilterSerializer(serializers.Serializer):
    date_from = serializers.DateField(required=False, allow_null=True)
    date_to = serializers.DateField(required=False, allow_null=True)
    site = serializers.UUIDField(required=False, allow_null=True)

    def validate(self, data):
        if data.get("date_from") and data.get("date_to") and data["date_from"] > data["date_to"]:
            raise serializers.ValidationError({"date_from": ["Le début doit précéder la fin."]})
        return data
