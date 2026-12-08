import datetime
import uuid
from decimal import Decimal

from django.db.models import Prefetch
from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from catalog.models import Article, ListValue, UnitConversion
from core.sites import check_user_site, on_user_site, site_options
from core.api import TenantAPIView
from lots import reasons as lot_reasons
from lots import selectors as lot_selectors
from lots.models import Lot
from dashboard import services as dashboard_services
from dashboard.models import DataExport
from production.pipeline import module_active, require_module
from production import reasons, selectors, services
from production.api.serializers import (
    RegisterFilterSerializer,
    AvailableLotSerializer,
    HandoverCreateSerializer,
    HandoverSerializer,
    ShiftConfigureSerializer,
    BalanceFilterSerializer,
    EquipmentSerializer,
    RunCancelSerializer,
    RunCreateSerializer,
    RouteSerializer,
    RouteWriteSerializer,
    RunSerializer,
    StepConfigureSerializer,
    StepSettingSerializer,
    StepTotalSerializer,
    StopCancelSerializer,
    TrolleyLoadSerializer,
    TrolleySerializer,
    TrolleyUnloadSerializer,
    StopCreateSerializer,
    StopEndSerializer,
    StopSerializer,
)
from production.models import Equipment, ProductionRun
from tenants.models import Site
from tenants.permissions import (
    HandoverPermission,
    IsTenantAdmin,
    MaterialBalancePermission,
    ProductionPermission,
    ReferentialPermission,
    RunCancelPermission,
)


def _site(site_id):
    """Site designe par son identifiant : la RLS rend « introuvable » celui d'un autre client."""
    if not site_id:
        return None
    site = Site.objects.filter(pk=site_id).first()
    if site is None:
        raise ValidationError({"site": ["Introuvable."]})
    return site


def _shift_options():
    shifts, current = selectors.options_shifts()
    return {"shifts": shifts, "current_shift": current}


class EquipmentListView(TenantAPIView):
    permission_classes = [IsAuthenticated, ReferentialPermission]

    @extend_schema(responses={200: EquipmentSerializer(many=True)})
    def get(self, request):
        return Response(EquipmentSerializer(on_user_site(selectors.equipment_list(), request.user), many=True).data)

    @extend_schema(request=EquipmentSerializer, responses={201: EquipmentSerializer})
    def post(self, request):
        serializer = EquipmentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        data["site"] = _site(data.pop("site_id", None))
        equipment = services.create_equipment(tenant_id=request.user.tenant_id, user=request.user, **data)
        return Response(EquipmentSerializer(equipment).data, status=status.HTTP_201_CREATED)


class EquipmentDetailView(TenantAPIView):
    permission_classes = [IsAuthenticated, ReferentialPermission]

    @extend_schema(responses={200: EquipmentSerializer})
    def get(self, request, pk):
        equipment = selectors.equipment_or_404(equipment_id=pk)
        check_user_site(request.user, equipment.site_id)
        return Response(EquipmentSerializer(equipment).data)

    @extend_schema(request=EquipmentSerializer, responses={200: EquipmentSerializer})
    def patch(self, request, pk):
        equipment = selectors.equipment_or_404(equipment_id=pk)
        check_user_site(request.user, equipment.site_id)
        serializer = EquipmentSerializer(equipment, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        if "site_id" in data:
            data["site"] = _site(data.pop("site_id"))
        equipment = services.update_equipment(tenant_id=request.user.tenant_id, user=request.user,
                                              equipment=equipment, **data)
        return Response(EquipmentSerializer(equipment).data)


class RunListView(TenantAPIView):
    permission_classes = [IsAuthenticated, ProductionPermission]

    @extend_schema(responses={200: RunSerializer(many=True)})
    def get(self, request):
        """Dernieres declarations (100)."""
        found = selectors.mark_cancellable([selectors.decorate(r) for r in
                                            selectors.runs(site_id=request.user.site_id)[:100]])
        return Response(RunSerializer(found, many=True).data)

    @extend_schema(request=RunCreateSerializer, responses={201: RunSerializer})
    def post(self, request):
        serializer = RunCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        article = Article.objects.filter(pk=data.pop("output_article")).first()
        if article is None:
            raise ValidationError({"output_article": ["Introuvable."]})
        equipment_id = data.pop("equipment", None)
        equipment = Equipment.objects.filter(pk=equipment_id).first() if equipment_id else None
        if equipment_id and equipment is None:
            raise ValidationError({"equipment": ["Introuvable."]})
        caliber_id = data.pop("caliber", None)
        caliber = ListValue.objects.filter(pk=caliber_id).first() if caliber_id else None
        if caliber_id and caliber is None:
            raise ValidationError({"caliber": ["Introuvable."]})
        rows = data.pop("inputs")
        found = {lot.id: lot for lot in Lot.objects.select_related("article").filter(pk__in=[r["lot"] for r in rows])}
        if len(found) != len({r["lot"] for r in rows}):
            raise ValidationError({"inputs": ["Lot introuvable."]})
        run = services.declare_run(
            tenant_id=request.user.tenant_id, user=request.user, output_article=article, equipment=equipment,
            site=_site(data.pop("site", None)), inputs=[(found[r["lot"]], r["quantity"]) for r in rows],
            returns={r["lot"]: r["returned_quantity"] for r in rows if r.get("returned_quantity")},
            output_unit=data.pop("output_unit") or None, caliber=caliber, **data,
        )
        return Response(RunSerializer(selectors.decorate(selectors.run_or_404(run_id=run.id))).data,
                        status=status.HTTP_201_CREATED)


class RunDetailView(TenantAPIView):
    permission_classes = [IsAuthenticated, ProductionPermission]

    @extend_schema(responses={200: RunSerializer})
    def get(self, request, pk):
        run = selectors.run_or_404(run_id=pk)
        check_user_site(request.user, run.site_id)
        return Response(RunSerializer(selectors.decorate(run)).data)


class RunCancelView(TenantAPIView):
    """Annuler une declaration (motif code). Le lot produit ne doit avoir servi a rien."""

    permission_classes = [IsAuthenticated, RunCancelPermission]

    @extend_schema(request=RunCancelSerializer, responses={200: RunSerializer})
    def post(self, request, pk):
        run = selectors.run_or_404(run_id=pk)
        check_user_site(request.user, run.site_id)
        serializer = RunCancelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.cancel_run(tenant_id=request.user.tenant_id, user=request.user, run_id=run.id,
                            **serializer.validated_data)
        return Response(RunSerializer(selectors.decorate(selectors.run_or_404(run_id=pk))).data)


class ProductionOptionsView(TenantAPIView):
    """Listes de l'ecran « Déclarer une étape » : etapes, equipements, lots disponibles, articles produits."""

    permission_classes = [IsAuthenticated, ProductionPermission]

    @extend_schema(responses={200: dict})
    def get(self, request):
        articles = (
            Article.objects.filter(is_active=True).exclude(article_type=Article.Type.EMBALLAGE)
            .prefetch_related(Prefetch("conversions", queryset=UnitConversion.objects.order_by("unit_name")))
            .order_by("article_type", "code")
        )
        routes = selectors.route_steps_by_article()
        available = [lot for lot in selectors.production_options()
                     if not request.user.site_id or lot.site_id == request.user.site_id]
        lots = AvailableLotSerializer(available, many=True).data
        # Premier perime, premier sorti : le lot a prendre d'abord, par article et par site.
        first = lot_selectors.fefo_first_ids(available)
        for lot, row in zip(available, lots):
            row["fefo_first"] = lot.id in first
            row["route_steps"] = (routes.get(lot.article_id) or {}).get("steps")
            row["route_id"] = (routes.get(lot.article_id) or {}).get("route_id")
        return Response({
            "steps": [{"code": s["code"], "label": s["label"]} for s in selectors.active_steps()],
            "routes": selectors.active_routes(),
            "equipment": EquipmentSerializer(on_user_site(selectors.equipment_list(active=True), request.user),
                                             many=True).data,
            "sites": site_options(request.user),
            "lots": lots,
            "output_articles": [
                {"id": str(a.id), "code": a.code, "name": a.name, "article_type": a.article_type,
                 "base_unit": a.base_unit, "yield_min_pct": a.yield_min_pct, "yield_max_pct": a.yield_max_pct,
                 "conversions": [{"unit_name": c.unit_name, "factor": c.factor} for c in a.conversions.all()],
                 "route_steps": (routes.get(a.id) or {}).get("steps"),
                 "route_id": (routes.get(a.id) or {}).get("route_id")}
                for a in articles
            ],
            "waste_reasons": lot_reasons.as_options(reasons.WASTE),
            "late_reasons": lot_reasons.as_options(lot_reasons.LATE_ENTRY),
            "cancel_reasons": lot_reasons.as_options(reasons.RUN_CANCEL),
            # Option du client (ecran Pipeline) : saisie du retour en stock de murissement par lot consomme.
            "ripening_return": module_active("retour_murissement"),
            # Fruits frais export : calibres proposes au calibrage. Conditionnement : colis et sachets (option).
            "calibers": [{"id": str(v.id), "label": v.label} for v in
                         ListValue.objects.filter(list_code=ListValue.List.CALIBRE, is_active=True).order_by("label")],
            "package_counts": module_active("colis_sachets"),
            **_shift_options(),
        })


class MaterialBalanceView(TenantAPIView):
    """Bilan matiere : rendement de chaque declaration, ecarts signales, total par etape."""

    permission_classes = [IsAuthenticated, MaterialBalancePermission]

    @extend_schema(parameters=[BalanceFilterSerializer], responses={200: dict})
    def get(self, request):
        query = BalanceFilterSerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        f = query.validated_data
        site_id = f.get("site")
        if request.user.site_id:
            check_user_site(request.user, site_id or request.user.site_id)
            site_id = request.user.site_id
        found, totals = selectors.material_balance(
            date_from=f.get("date_from"), date_to=f.get("date_to"), step=f.get("step"), site_id=site_id,
        )
        return Response({
            "runs": RunSerializer(found, many=True).data,
            "totals": StepTotalSerializer(totals, many=True).data,
            "steps": [{"code": c, "label": label} for c, label in ProductionRun.Step.choices],
            "sites": site_options(request.user),
        })


class StepSettingsView(TenantAPIView):
    """Etapes de production de l'entreprise : lecture pour les roles des referentiels, reglage par l'Admin."""

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), ReferentialPermission()]
        return [IsAuthenticated(), IsTenantAdmin()]

    @extend_schema(responses={200: StepSettingSerializer(many=True)})
    def get(self, request):
        return Response(StepSettingSerializer(selectors.step_catalog(), many=True).data)

    @extend_schema(request=StepConfigureSerializer, responses={200: StepSettingSerializer(many=True)})
    def put(self, request):
        serializer = StepConfigureSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.configure_steps(tenant_id=request.user.tenant_id, user=request.user,
                                 steps=serializer.validated_data["steps"])
        return Response(StepSettingSerializer(selectors.step_catalog(), many=True).data)


def _route_articles(ids):
    """Articles designes par leurs identifiants : la RLS rend introuvables ceux d'un autre client."""
    found = list(Article.objects.filter(pk__in=ids))
    if len(found) != len(set(ids)):
        raise ValidationError({"articles": ["Article introuvable."]})
    return found


class RouteListView(TenantAPIView):
    """Parcours par produit : lecture pour les roles des referentiels, creation par l'Admin."""

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), ReferentialPermission()]
        return [IsAuthenticated(), IsTenantAdmin()]

    @extend_schema(responses={200: RouteSerializer(many=True)})
    def get(self, request):
        return Response(RouteSerializer(selectors.routes(), many=True).data)

    @extend_schema(request=RouteWriteSerializer, responses={201: RouteSerializer})
    def post(self, request):
        serializer = RouteWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        data["articles"] = _route_articles(data["articles"])
        route = services.create_route(tenant_id=request.user.tenant_id, user=request.user, **data)
        return Response(RouteSerializer(selectors.route_or_404(route_id=route.id)).data,
                        status=status.HTTP_201_CREATED)


class RouteDetailView(TenantAPIView):
    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), ReferentialPermission()]
        return [IsAuthenticated(), IsTenantAdmin()]

    @extend_schema(responses={200: RouteSerializer})
    def get(self, request, pk):
        return Response(RouteSerializer(selectors.route_or_404(route_id=pk)).data)

    @extend_schema(request=RouteWriteSerializer, responses={200: RouteSerializer})
    def put(self, request, pk):
        route = selectors.route_or_404(route_id=pk)
        serializer = RouteWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        data["articles"] = _route_articles(data["articles"])
        services.update_route(tenant_id=request.user.tenant_id, user=request.user, route=route, **data)
        return Response(RouteSerializer(selectors.route_or_404(route_id=pk)).data)


class PipelineView(TenantAPIView):
    """Pipeline en 8 blocs : lecture pour tous les roles (l'accueil masque les ecrans desactives), reglage Admin."""

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), ProductionPermission()]
        return [IsAuthenticated(), IsTenantAdmin()]

    @extend_schema(responses={200: dict})
    def get(self, request):
        return Response(selectors.pipeline())

    @extend_schema(request=StepConfigureSerializer, responses={200: dict})
    def put(self, request):
        serializer = StepConfigureSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.configure_pipeline(tenant_id=request.user.tenant_id, user=request.user,
                                    steps=serializer.validated_data["steps"])
        return Response(selectors.pipeline())


# Arrets de ligne -------------------------------------------------------------------


class StopListView(TenantAPIView):
    """Arrets de ligne : lecture pour tous les roles, declaration par Admin, Production et Operateur."""

    permission_classes = [IsAuthenticated, ProductionPermission]

    @extend_schema(responses={200: StopSerializer(many=True)},
                   parameters=[OpenApiParameter("days", int, description="Arrets des N derniers jours (defaut 30)"),
                               OpenApiParameter("ongoing", bool, description="Seulement les arrets en cours"),
                               OpenApiParameter("cause", str, description="Code de cause"),
                               OpenApiParameter("equipment", str, description="Identifiant de l'equipement")])
    def get(self, request):
        try:
            days = min(max(int(request.query_params.get("days", 30)), 1), 400)
        except ValueError:
            raise ValidationError({"days": ["Nombre de jours attendu."]})
        equipment_id = request.query_params.get("equipment") or None
        if equipment_id:
            try:
                uuid.UUID(equipment_id)
            except ValueError:
                raise ValidationError({"equipment": ["Identifiant attendu."]})
        found = selectors.line_stops(start=timezone.now() - datetime.timedelta(days=days), equipment_id=equipment_id,
                                     site_id=request.user.site_id)
        if request.query_params.get("cause"):
            found = found.filter(cause_code=request.query_params["cause"])
        if request.query_params.get("ongoing") in ("1", "true"):
            found = found.filter(ended_at__isnull=True, cancelled_at__isnull=True)
        return Response(StopSerializer([selectors.decorate_stop(s) for s in found[:500]], many=True).data)

    @extend_schema(request=StopCreateSerializer, responses={201: StopSerializer})
    def post(self, request):
        serializer = StopCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        equipment = Equipment.objects.filter(pk=data.pop("equipment")).first()
        if equipment is None:
            raise ValidationError({"equipment": ["Introuvable."]})
        stop = services.declare_stop(tenant_id=request.user.tenant_id, user=request.user, equipment=equipment,
                                     **data)
        return Response(StopSerializer(selectors.stop_or_404(stop_id=stop.id)).data, status=status.HTTP_201_CREATED)


class StopOptionsView(TenantAPIView):
    permission_classes = [IsAuthenticated, ProductionPermission]

    @extend_schema(responses={200: dict})
    def get(self, request):
        return Response({
            "causes": [{"code": c, "label": label, "planned": c in reasons.PLANNED_STOPS}
                       for c, label in reasons.STOP_CAUSES.items()],
            "cancel_reasons": lot_reasons.as_options(reasons.STOP_CANCEL),
            "equipment": EquipmentSerializer(on_user_site(selectors.equipment_list(active=True), request.user),
                                             many=True).data,
            **_shift_options(),
        })


class StopEndView(TenantAPIView):
    permission_classes = [IsAuthenticated, ProductionPermission]

    @extend_schema(request=StopEndSerializer, responses={200: StopSerializer})
    def post(self, request, pk):
        stop = selectors.stop_or_404(stop_id=pk)
        check_user_site(request.user, stop.site_id)
        serializer = StopEndSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.end_stop(tenant_id=request.user.tenant_id, user=request.user, stop_id=stop.id,
                          ended_at=serializer.validated_data.get("ended_at"))
        return Response(StopSerializer(selectors.stop_or_404(stop_id=pk)).data)


class StopCancelView(TenantAPIView):
    """Annuler un arret declare par erreur : un responsable (Admin, Production)."""

    permission_classes = [IsAuthenticated, RunCancelPermission]

    @extend_schema(request=StopCancelSerializer, responses={200: StopSerializer})
    def post(self, request, pk):
        stop = selectors.stop_or_404(stop_id=pk)
        check_user_site(request.user, stop.site_id)
        serializer = StopCancelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.cancel_stop(tenant_id=request.user.tenant_id, user=request.user, stop_id=stop.id,
                             **serializer.validated_data)
        return Response(StopSerializer(selectors.stop_or_404(stop_id=pk)).data)


# Fiche four ---------------------------------------------------------------------------------------------------


class TrolleyListView(TenantAPIView):
    """Fiche four du jour (chariots entres ce jour-la ou encore dedans). Saisie : Admin, Production, Operateur."""

    permission_classes = [IsAuthenticated, ProductionPermission]

    @extend_schema(responses={200: TrolleySerializer(many=True)},
                   parameters=[OpenApiParameter("day", str, description="Jour AAAA-MM-JJ (defaut aujourd'hui)"),
                               OpenApiParameter("equipment", str), OpenApiParameter("lot", str)])
    def get(self, request):
        p = request.query_params
        try:
            day = datetime.date.fromisoformat(p["day"]) if p.get("day") else timezone.localdate()
            for key in ("equipment", "lot"):
                if p.get(key):
                    uuid.UUID(p[key])
        except ValueError:
            raise ValidationError({"day": ["Date ou identifiant invalide."]})
        found = selectors.trolleys(user=request.user, day=None if p.get("lot") else day,
                                   equipment_id=p.get("equipment"), lot_id=p.get("lot"))
        return Response(TrolleySerializer(found[:500], many=True).data)

    @extend_schema(request=TrolleyLoadSerializer, responses={201: TrolleySerializer})
    def post(self, request):
        serializer = TrolleyLoadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        equipment = Equipment.objects.filter(pk=data.pop("equipment")).first()
        lot = Lot.objects.select_related("article").filter(pk=data.pop("lot")).first()
        if equipment is None or lot is None:
            raise ValidationError({"equipment" if equipment is None else "lot": ["Introuvable."]})
        trolley = services.load_trolley(tenant_id=request.user.tenant_id, user=request.user, equipment=equipment,
                                        lot=lot, **data)
        return Response(TrolleySerializer(selectors.trolley_or_404(trolley_id=trolley.id, user=request.user)).data,
                        status=status.HTTP_201_CREATED)


class TrolleyOptionsView(TenantAPIView):
    permission_classes = [IsAuthenticated, ProductionPermission]

    @extend_schema(responses={200: dict})
    def get(self, request):
        dryers = on_user_site(selectors.equipment_list(active=True), request.user).filter(
            equipment_type=Equipment.Type.SECHOIR)
        lots = on_user_site(Lot.objects.filter(status=Lot.Status.DISPONIBLE).exclude(
            article__article_type=Article.Type.EMBALLAGE).select_related("article").order_by("-created_at"),
            request.user)[:300]
        open_rows = selectors.trolleys(user=request.user, open_only=True)
        inside = {}
        for t in open_rows:
            inside.setdefault(str(t.equipment_id), t.lot.article.name)
        return Response({
            "dryers": [{**EquipmentSerializer(d).data, "inside_article": inside.get(str(d.id))} for d in dryers],
            "lots": [{"id": str(lot.id), "code": lot.code, "article_id": str(lot.article_id),
                      "article_name": lot.article.name, "organic_status": lot.organic_status} for lot in lots],
            "cancel_reasons": lot_reasons.as_options(reasons.TROLLEY_CANCEL),
            "late_reasons": lot_reasons.as_options(lot_reasons.LATE_ENTRY),
        })


class TrolleyUnloadView(TenantAPIView):
    permission_classes = [IsAuthenticated, ProductionPermission]

    @extend_schema(request=TrolleyUnloadSerializer, responses={200: TrolleySerializer})
    def post(self, request, pk):
        trolley = selectors.trolley_or_404(trolley_id=pk, user=request.user)
        serializer = TrolleyUnloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.unload_trolley(tenant_id=request.user.tenant_id, user=request.user, trolley_id=trolley.id,
                                **serializer.validated_data)
        return Response(TrolleySerializer(selectors.trolley_or_404(trolley_id=pk, user=request.user)).data)


class TrolleyCancelView(TenantAPIView):
    """Annuler un chariot saisi par erreur : un responsable (Admin, Production)."""

    permission_classes = [IsAuthenticated, RunCancelPermission]

    @extend_schema(request=StopCancelSerializer, responses={200: TrolleySerializer})
    def post(self, request, pk):
        trolley = selectors.trolley_or_404(trolley_id=pk, user=request.user)
        serializer = StopCancelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.cancel_trolley(tenant_id=request.user.tenant_id, user=request.user, trolley_id=trolley.id,
                                **serializer.validated_data)
        return Response(TrolleySerializer(selectors.trolley_or_404(trolley_id=pk, user=request.user)).data)


# Postes et passation ------------------------------------------------------------------------------------------


def _shift_rows():
    return {"shifts": [{k: v for k, v in r.items() if k not in ("start_time", "end_time")}
                       for r in selectors.shift_catalog()]}


class ShiftSettingsView(TenantAPIView):
    """Postes de l'entreprise : lecture pour tous les roles, reglage par l'Admin."""

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), ProductionPermission()]
        return [IsAuthenticated(), IsTenantAdmin()]

    @extend_schema(responses={200: dict})
    def get(self, request):
        return Response(_shift_rows())

    @extend_schema(request=ShiftConfigureSerializer, responses={200: dict})
    def put(self, request):
        serializer = ShiftConfigureSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.configure_shifts(tenant_id=request.user.tenant_id, user=request.user,
                                  shifts=serializer.validated_data["shifts"])
        return Response(_shift_rows())


def _point_objects(rows, user):
    """Lots et equipements des points de passation, trouves par la RLS (ceux d'un autre client : introuvables)."""
    points = []
    for row in rows:
        lot = equipment = None
        if row.get("lot"):
            lot = Lot.objects.filter(pk=row["lot"]).first()
            if lot is None:
                raise ValidationError({"points": ["Lot introuvable."]})
        if row.get("equipment"):
            equipment = Equipment.objects.filter(pk=row["equipment"]).first()
            if equipment is None:
                raise ValidationError({"points": ["Équipement introuvable."]})
        points.append({"code": row["code"], "lot": lot, "equipment": equipment, "comment": row.get("comment", "")})
    return points


class HandoverListView(TenantAPIView):
    permission_classes = [IsAuthenticated, HandoverPermission]

    @extend_schema(responses={200: HandoverSerializer(many=True)})
    def get(self, request):
        """Dernieres passations (50), celles du site de l'utilisateur rattache."""
        return Response(HandoverSerializer(selectors.handovers(site_id=request.user.site_id), many=True).data)

    @extend_schema(request=HandoverCreateSerializer, responses={201: HandoverSerializer})
    def post(self, request):
        serializer = HandoverCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        handover = services.create_handover(
            tenant_id=request.user.tenant_id, user=request.user, shift=data["shift"],
            shift_date=data.get("shift_date"), site=_site(data.get("site")),
            points=_point_objects(data["points"], request.user),
        )
        return Response(HandoverSerializer(selectors.handover_or_404(handover_id=handover.id)).data,
                        status=status.HTTP_201_CREATED)


class HandoverOptionsView(TenantAPIView):
    """Listes de l'ecran de passation : postes actifs (celui de maintenant pre-rempli), points, lots, equipements,
    sites, et l'apercu du resume du poste en cours."""

    permission_classes = [IsAuthenticated, HandoverPermission]

    @extend_schema(responses={200: dict})
    def get(self, request):
        from production import shifts as shift_catalog

        shifts, current = selectors.options_shifts()
        lots = on_user_site(Lot.objects.filter(status__in=[Lot.Status.DISPONIBLE, Lot.Status.BLOQUE])
                            .select_related("article").order_by("-created_at"), request.user)[:200]
        return Response({
            "shifts": shifts, "current_shift": current,
            "points": [{"code": c, "label": p["label"], "needs": p["needs"]} for c, p in shift_catalog.POINTS.items()],
            "lots": [{"id": str(lot.id), "code": lot.code, "article_name": lot.article.name,
                      "status": lot.status} for lot in lots],
            "equipment": EquipmentSerializer(on_user_site(selectors.equipment_list(active=True), request.user),
                                             many=True).data,
            "sites": site_options(request.user),
        })


class HandoverDetailView(TenantAPIView):
    permission_classes = [IsAuthenticated, HandoverPermission]

    @extend_schema(responses={200: HandoverSerializer})
    def get(self, request, pk):
        return Response(HandoverSerializer(selectors.handover_or_404(handover_id=pk, user=request.user)).data)


class HandoverAckView(TenantAPIView):
    """L'equipe entrante prend connaissance de la passation."""

    permission_classes = [IsAuthenticated, HandoverPermission]

    @extend_schema(request=None, responses={200: HandoverSerializer})
    def post(self, request, pk):
        handover = selectors.handover_or_404(handover_id=pk, user=request.user)
        services.acknowledge_handover(tenant_id=request.user.tenant_id, user=request.user, handover_id=handover.id)
        return Response(HandoverSerializer(selectors.handover_or_404(handover_id=pk)).data)


# Registre de production ------------------------------------------------------------------------------------------


def _plain(value):
    """Decimaux en texte (comme les serializers DRF), pour ne pas perdre la precision en JSON."""
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, Decimal):
        return str(value)
    return value


def _register(request, data):
    require_module("registre_production")
    query = RegisterFilterSerializer(data=data)
    query.is_valid(raise_exception=True)
    f = query.validated_data
    site_id = f.get("site")
    if request.user.site_id:
        check_user_site(request.user, site_id or request.user.site_id)
        site_id = request.user.site_id
    rows, totals = selectors.production_register(date_from=f.get("date_from"), date_to=f.get("date_to"),
                                                 site_id=site_id)
    params = {k: str(v) for k, v in f.items() if v}
    if site_id:
        params["site"] = str(site_id)
    return rows, totals, params


class RegisterView(TenantAPIView):
    """Registre de production : une ligne par lot fini (lot matiere, volumes, ecart, colis, sachets)."""

    permission_classes = [IsAuthenticated, MaterialBalancePermission]

    @extend_schema(parameters=[RegisterFilterSerializer], responses={200: dict})
    def get(self, request):
        rows, totals, _ = _register(request, request.query_params)
        return Response(_plain({"rows": rows, "totals": totals, "sites": site_options(request.user)}))


class RegisterExportView(TenantAPIView):
    """Export CSV du registre, enregistre et journalise comme les autres exports."""

    permission_classes = [IsAuthenticated, MaterialBalancePermission]

    @extend_schema(request=RegisterFilterSerializer, responses={200: str})
    def post(self, request):
        rows, totals, params = _register(request, request.data)
        text = selectors.register_csv(rows, totals)
        dashboard_services.record_export(tenant_id=request.user.tenant_id, user=request.user,
                                         kind=DataExport.Kind.REGISTRE, params=params, row_count=len(rows))
        response = HttpResponse(text, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="tracalys-registre-production.csv"'
        return response
