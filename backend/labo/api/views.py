from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from catalog.models import ListValue
from core.api import TenantAPIView
from labo import reasons, selectors, services
from labo.api.serializers import ResultCreateSerializer, SampleCreateSerializer, SampleSerializer
from lots import reasons as lot_reasons
from lots import selectors as lot_selectors
from production.pipeline import module_active, require_module
from tenants.permissions import QualityCheckPermission


class SampleListView(TenantAPIView):
    """Analyses de laboratoire : lecture pour tous les roles, envoi et resultat par la Qualite (ou l'Admin)."""

    permission_classes = [IsAuthenticated, QualityCheckPermission]

    @extend_schema(parameters=[OpenApiParameter("lot", str), OpenApiParameter("pending", bool)],
                   responses={200: SampleSerializer(many=True)})
    def get(self, request):
        pending = request.query_params.get("pending") in ("1", "true")
        found = selectors.samples(user=request.user, lot_id=request.query_params.get("lot") or None,
                                  pending=True if pending else None)
        return Response(SampleSerializer(found, many=True).data)

    @extend_schema(request=SampleCreateSerializer, responses={201: SampleSerializer})
    def post(self, request):
        require_module("analyses_labo", field="analysis_code")
        serializer = SampleCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        lot = lot_selectors.lot_to_act_on_or_404(user=request.user, lot_id=data.pop("lot"))
        laboratory_id = data.pop("laboratory", None)
        laboratory = ListValue.objects.filter(pk=laboratory_id).first() if laboratory_id else None
        if laboratory_id and laboratory is None:
            raise ValidationError({"laboratory": ["Introuvable."]})
        sample = services.send_sample(tenant_id=request.user.tenant_id, user=request.user, lot_id=lot.id,
                                      laboratory=laboratory, **data)
        return Response(SampleSerializer(_reload(request.user, sample.id)).data, status=status.HTTP_201_CREATED)


def _reload(user, sample_id):
    return selectors.sample_or_404(user=user, sample_id=sample_id, full=True)


class ResultView(TenantAPIView):
    permission_classes = [IsAuthenticated, QualityCheckPermission]

    @extend_schema(request=ResultCreateSerializer, responses={201: SampleSerializer})
    def post(self, request, pk):
        sample = selectors.sample_or_404(user=request.user, sample_id=pk)
        serializer = ResultCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.record_result(tenant_id=request.user.tenant_id, user=request.user, sample_id=sample.id,
                               **serializer.validated_data)
        return Response(SampleSerializer(_reload(request.user, sample.id)).data, status=status.HTTP_201_CREATED)


class LabOptionsView(TenantAPIView):
    permission_classes = [IsAuthenticated, QualityCheckPermission]

    @extend_schema(responses={200: dict})
    def get(self, request):
        return Response({
            "active": module_active("analyses_labo"),
            "required_before_shipping": module_active("labo_avant_expedition"),
            "analyses": lot_reasons.as_options(reasons.ANALYSES),
            "laboratories": [{"id": str(v.id), "label": v.label} for v in ListValue.objects.filter(
                list_code=ListValue.List.LABORATOIRE, is_active=True).order_by("label")],
            "lots": [{"id": str(l.id), "code": l.code, "article_code": l.article.code, "article_name": l.article.name,
                      "status": l.status, "site_name": l.site.name if l.site_id else None}
                     for l in selectors.lab_lots(user=request.user)],
            "late_reasons": lot_reasons.as_options(lot_reasons.LATE_ENTRY),
        })
