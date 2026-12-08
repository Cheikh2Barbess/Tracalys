from rest_framework import serializers

from labo import reasons
from labo.models import LabResult
from lots import reasons as lot_reasons


class SampleCreateSerializer(serializers.Serializer):
    lot = serializers.UUIDField()
    analysis_code = serializers.ChoiceField(choices=list(reasons.ANALYSES))
    comment = serializers.CharField(required=False, allow_blank=True, default="")
    laboratory = serializers.UUIDField(required=False, allow_null=True)
    sample_ref = serializers.CharField(max_length=60, required=False, allow_blank=True, default="")
    sampled_at = serializers.DateTimeField(required=False, allow_null=True)
    late_reason_code = serializers.ChoiceField(choices=list(lot_reasons.LATE_ENTRY), required=False, allow_blank=True,
                                               default="")
    late_comment = serializers.CharField(required=False, allow_blank=True, default="")


class ResultCreateSerializer(serializers.Serializer):
    result = serializers.ChoiceField(choices=LabResult.Result.choices)
    report_ref = serializers.CharField(max_length=60, required=False, allow_blank=True, default="")
    comment = serializers.CharField(required=False, allow_blank=True, default="")
    received_at = serializers.DateTimeField(required=False, allow_null=True)
    late_reason_code = serializers.ChoiceField(choices=list(lot_reasons.LATE_ENTRY), required=False, allow_blank=True,
                                               default="")
    late_comment = serializers.CharField(required=False, allow_blank=True, default="")


class SampleSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    lot_id = serializers.UUIDField(source="lot.id")
    lot_code = serializers.CharField(source="lot.code")
    lot_status = serializers.CharField(source="lot.status")
    article_code = serializers.CharField(source="lot.article.code")
    article_name = serializers.CharField(source="lot.article.name")
    site_name = serializers.CharField(source="lot.site.name", default=None)
    analysis_code = serializers.CharField()
    analysis_label = serializers.SerializerMethodField()
    laboratory = serializers.CharField(source="laboratory.label", default=None)
    sample_ref = serializers.CharField()
    sampled_at = serializers.DateTimeField()
    username = serializers.CharField(source="user.username", default=None)
    result = serializers.SerializerMethodField()

    def get_analysis_label(self, s):
        return lot_reasons.text(reasons.ANALYSES, s.analysis_code, s.comment)

    def get_result(self, s):
        r = getattr(s, "result", None)
        if r is None:
            return None
        return {"result": r.result, "label": r.get_result_display(), "report_ref": r.report_ref,
                "comment": r.comment, "received_at": r.received_at,
                "username": r.user.username if r.user_id else None}
