from django.http import Http404, HttpResponse
from drf_spectacular.utils import OpenApiParameter, extend_schema
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from core.api import TenantAPIView
from catalog.models import Article
from dashboard import reasons as target_reasons
from dashboard import filters as dashboard_filters
from dashboard import dossier_selectors
from dashboard import gap_selectors, product_selectors, report_selectors, selectors, services, stock_selectors
from dashboard.api.serializers import (
    AuditDossierSerializer,
    DashboardQuerySerializer,
    ExportSerializer,
    GapQuerySerializer,
    OptionsSerializer,
    ReportQuerySerializer,
    SavedViewSerializer,
    SavedViewWriteSerializer,
    StockLevelQuerySerializer,
    StockLevelRowSerializer,
    StockLevelWriteSerializer,
    TargetQuerySerializer,
    TargetWriteSerializer,
    ThresholdSerializer,
    ThresholdWriteSerializer,
)
from dashboard.indicators import THRESHOLDS, status_for
from production.pipeline import require_module
from tenants.permissions import IsTenantAdmin, has_role
from tenants.models import User


class DashboardPermission(IsAuthenticated):
    """Tableau de bord : chaque role de l'entreprise a le sien. Le contenu depend du role (selectors.ROLE_TILES)."""

    def has_permission(self, request, view):
        return has_role(request.user, *User.Role.values)


def _filters(data):
    return dashboard_filters.resolve(product_id=data.get("product"), equipment_id=data.get("equipment"),
                                     shift=data.get("shift"))


class DashboardView(TenantAPIView):
    permission_classes = [DashboardPermission]

    @extend_schema(parameters=[OpenApiParameter("days", int, description="7, 30, 90 ou 365 jours")])
    def get(self, request):
        query = DashboardQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        d = query.validated_data
        site = selectors.site_scope(request.user, d.get("site"))
        return Response(selectors.dashboard(user=request.user, days=d.get("days"), site=site, filters=_filters(d)))


class OptionsView(TenantAPIView):
    """Options d'affichage : lisibles par tous les roles du tableau de bord, reglees par l'Admin."""

    def get_permissions(self):
        if self.request.method == "GET":
            return [DashboardPermission()]
        return [IsAuthenticated(), IsTenantAdmin()]

    @extend_schema(responses={200: OptionsSerializer})
    def get(self, request):
        return Response(selectors.options())

    @extend_schema(request=OptionsSerializer, responses={200: OptionsSerializer})
    def put(self, request):
        serializer = OptionsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.set_option(tenant_id=request.user.tenant_id, user=request.user, code="fictive",
                            enabled=serializer.validated_data["fictive"])
        return Response(selectors.options())


class ThresholdListView(TenantAPIView):
    """Seuils des couleurs : lisibles par tous les roles (les ecrans en ont besoin), regles par l'Admin."""

    permission_classes = [DashboardPermission]

    @extend_schema(responses={200: ThresholdSerializer(many=True)})
    def get(self, request):
        return Response(ThresholdSerializer(selectors.thresholds().values(), many=True).data)


class ThresholdDetailView(TenantAPIView):
    def get_permissions(self):
        return [IsAuthenticated(), IsTenantAdmin()]

    def _code(self, code):
        if code not in THRESHOLDS:
            raise NotFound("Indicateur inconnu.")
        return code

    @extend_schema(request=ThresholdWriteSerializer, responses={200: ThresholdSerializer})
    def put(self, request, code):
        code = self._code(code)
        serializer = ThresholdWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.set_threshold(tenant_id=request.user.tenant_id, user=request.user, code=code,
                               **serializer.validated_data)
        return Response(ThresholdSerializer(selectors.thresholds()[code]).data)

    @extend_schema(responses={200: ThresholdSerializer})
    def delete(self, request, code):
        code = self._code(code)
        services.reset_threshold(tenant_id=request.user.tenant_id, user=request.user, code=code)
        return Response(ThresholdSerializer(selectors.thresholds()[code]).data)


class TargetView(TenantAPIView):
    """Cibles mensuelles par produit : lisibles par tous les roles, saisies par l'Admin."""

    def get_permissions(self):
        if self.request.method == "GET":
            return [DashboardPermission()]
        return [IsAuthenticated(), IsTenantAdmin()]

    def _payload(self, year, site):
        rows = product_selectors.targets_for_year(year, site_id=site.id if site else None)
        return {"year": year, "months": product_selectors.MONTHS, "site": selectors.site_ref(site),
                "sites": selectors.site_options(self.request.user), "site_locked": bool(self.request.user.site_id),
                "articles": [{**r, "id": str(r["id"])} for r in rows],
                "change_reasons": [{"code": c, "label": label} for c, label in target_reasons.TARGET_CHANGE.items()]}

    @extend_schema(parameters=[OpenApiParameter("year", int, description="Année (défaut : l'année en cours)")])
    def get(self, request):
        query = TargetQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        site = selectors.site_scope(request.user, query.validated_data.get("site"))
        return Response(self._payload(query.validated_data.get("year") or timezone.localdate().year, site))

    @extend_schema(request=TargetWriteSerializer)
    def put(self, request):
        serializer = TargetWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        article = Article.objects.filter(pk=data["article"]).first()
        if article is None:
            raise ValidationError({"article": ["Introuvable."]})
        site = selectors.site_scope(request.user, data.get("site"))
        services.set_targets(tenant_id=request.user.tenant_id, user=request.user, article=article,
                             year=data["year"], months=data["months"], reason_code=data["reason_code"],
                             reason_comment=data["reason_comment"], site=site)
        row = next(r for r in self._payload(data["year"], site)["articles"] if r["id"] == str(article.id))
        return Response(row)


class StockLevelView(TenantAPIView):
    """Seuils de stock par article (minimum, securite, maximum) : lisibles par tous les roles, regles par l'Admin.
    Site vide : seuils de l'entreprise. Un utilisateur rattache a un site ne voit et ne regle que le sien."""

    def get_permissions(self):
        if self.request.method == "GET":
            return [DashboardPermission()]
        return [IsAuthenticated(), IsTenantAdmin()]

    def _rows(self, site):
        return StockLevelRowSerializer(stock_selectors.level_rows(site.id if site else None), many=True).data

    @extend_schema(parameters=[StockLevelQuerySerializer])
    def get(self, request):
        query = StockLevelQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        site = selectors.site_scope(request.user, query.validated_data.get("site"))
        return Response({"site": selectors.site_ref(site), "sites": selectors.site_options(request.user),
                         "site_locked": bool(request.user.site_id), "window_days": stock_selectors.COVER_WINDOW_DAYS,
                         "articles": self._rows(site)})

    @extend_schema(request=StockLevelWriteSerializer)
    def put(self, request):
        serializer = StockLevelWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        # Article d'une autre entreprise : cache par la RLS, donc introuvable.
        article = Article.objects.filter(pk=data["article"]).first()
        if article is None:
            raise Http404
        site = selectors.site_scope(request.user, data.get("site"))
        services.set_stock_level(tenant_id=request.user.tenant_id, user=request.user, article=article, site=site,
                                 minimum=data["minimum"], safety=data["safety"], maximum=data["maximum"])
        return Response(next(r for r in self._rows(site) if r["id"] == str(article.id)))


class GapPermission(IsAuthenticated):
    """Explication de l'ecart : les roles qui voient les cibles (pas l'operateur)."""

    def has_permission(self, request, view):
        return has_role(request.user, User.Role.ADMIN, User.Role.LECTURE, User.Role.PRODUCTION, User.Role.QUALITE)


class _GapView(TenantAPIView):
    permission_classes = [GapPermission]

    def period(self, request):
        query = GapQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        return query.validated_data["period"]

    def site(self, request):
        query = GapQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        return selectors.site_scope(request.user, query.validated_data.get("site"))

    @staticmethod
    def attainment_status():
        t = selectors.thresholds()["target_attainment_pct"]
        return lambda pct: status_for(pct, direction=t["direction"], green=t["green"], red=t["red"])


class GapView(_GapView):
    """Niveau 1 : produits avec cible, reel et ecart, le plus grand retard en premier."""

    @extend_schema(parameters=[OpenApiParameter("period", str, description="jour, semaine ou mois (a date)")])
    def get(self, request):
        return Response(gap_selectors.products(self.attainment_status(), self.period(request),
                                               site=self.site(request)))


class GapProductView(_GapView):
    """Niveau 2 : cascade de l'ecart d'un produit et ses equipements."""

    @extend_schema(parameters=[OpenApiParameter("period", str, description="jour, semaine ou mois (a date)")])
    def get(self, request, article_id):
        return Response(gap_selectors.product(self.attainment_status(), self.period(request), article_id,
                                              site=self.site(request)))


class GapEquipmentView(_GapView):
    """Niveau 3 : un equipement pour un produit, frise, Pareto, arrets et lot en cours."""

    @extend_schema(parameters=[OpenApiParameter("period", str, description="jour, semaine ou mois (a date)")])
    def get(self, request, article_id, equipment_id):
        return Response(gap_selectors.equipment(self.attainment_status(), self.period(request), article_id,
                                                equipment_id, site=self.site(request)))


class ReportView(TenantAPIView):
    """Rapport d'un mois, pour l'impression (PDF depuis le navigateur). Pas pour l'operateur."""

    permission_classes = [GapPermission]

    @extend_schema(parameters=[OpenApiParameter("month", str, description="AAAA-MM, défaut : le mois en cours")])
    def get(self, request):
        query = ReportQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        site = selectors.site_scope(request.user, query.validated_data.get("site"))
        return Response(report_selectors.monthly_report(user=request.user, month=query.validated_data.get("month"),
                                                        site=site))


class AuditDossierOptionsView(TenantAPIView):
    """Choix de l'ecran Dossier de preuves d'audit : produits et sites visibles."""

    permission_classes = [GapPermission]

    def get(self, request):
        require_module("dossier_audit")
        return Response(dossier_selectors.dossier_options(request.user))


class AuditDossierView(TenantAPIView):
    """Dossier de preuves d'audit (certification bio), a imprimer en PDF. Chaque generation est enregistree et
    journalisee (qui, quelle periode, quel perimetre). Pas pour l'operateur. Module activable par client."""

    permission_classes = [GapPermission]

    @extend_schema(request=AuditDossierSerializer, responses={200: dict})
    def post(self, request):
        require_module("dossier_audit")
        s = AuditDossierSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        site = selectors.site_scope(request.user, d.get("site"))
        product = dossier_selectors.resolve_product(d.get("product"))
        start_day, end_day, start, end = dossier_selectors.parse_period(d.get("date_from"), d.get("date_to"))
        scope = dossier_selectors.Scope(start_day=start_day, end_day=end_day, start=start, end=end, site=site,
                                        product=product, with_producers=d.get("producers", False))
        lot_id = d.get("lot") or dossier_selectors.lot_id_from_code(d.get("lot_code"))
        dossier = dossier_selectors.audit_dossier(user=request.user, scope=scope, lot_id=lot_id)
        trace = next(x for x in dossier["sections"] if x["code"] == "tracabilite")
        params = {"from": dossier["from"], "to": dossier["to"], "producers": scope.with_producers}
        if site is not None:
            params["site"] = str(site.id)
        if product is not None:
            params["product"] = str(product.id)
        if trace.get("lot"):
            params["lot"] = trace["lot"]["code"]
        services.record_export(tenant_id=request.user.tenant_id, user=request.user, kind="dossier_audit",
                               params=params, row_count=dossier_selectors.row_count(dossier))
        return Response(dossier)


class ExportView(TenantAPIView):
    """Export CSV du rapport d'un mois ou des tableaux d'une tuile. Chaque export est enregistre et journalise."""

    permission_classes = [GapPermission]

    @extend_schema(request=ExportSerializer, responses={200: str})
    def post(self, request):
        s = ExportSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        site = selectors.site_scope(request.user, d.get("site"))
        if d["kind"] == "report":
            report = report_selectors.monthly_report(user=request.user, month=d.get("month"), site=site)
            sections, params = report["sections"], {"month": report["month"]}
            name = f"tracalys-rapport-{report['month']}.csv"
        else:
            filters = _filters(d)
            sections = report_selectors.tile_tables(user=request.user, code=d.get("tile"), days=d["days"], site=site,
                                                    filters=filters)
            params = {"tile": d.get("tile"), "days": d["days"],
                      **{k: str(v) for k, v in d.items() if k in ("product", "equipment", "shift") and v}}
            name = f"tracalys-{d.get('tile')}-{d['days']}j.csv"
        if site is not None:
            params["site"] = str(site.id)
        text, count = report_selectors.to_csv(sections)
        services.record_export(tenant_id=request.user.tenant_id, user=request.user, kind=d["kind"], params=params,
                               row_count=count)
        response = HttpResponse(text, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{name}"'
        return response


class SavedViewListView(TenantAPIView):
    """Vues enregistrees de l'utilisateur connecte (jamais celles d'un collegue)."""

    permission_classes = [DashboardPermission]

    @extend_schema(responses={200: SavedViewSerializer(many=True)})
    def get(self, request):
        return Response(SavedViewSerializer(selectors.saved_views(request.user), many=True).data)

    @extend_schema(request=SavedViewWriteSerializer, responses={201: SavedViewSerializer})
    def post(self, request):
        s = SavedViewWriteSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        site = selectors.site_scope(request.user, d.get("site"))
        # Utilisateur rattache a un site : son site est impose partout, inutile de le garder dans la vue.
        if request.user.site_id:
            site = None
        view = services.create_view(tenant_id=request.user.tenant_id, user=request.user, days=d["days"], site=site,
                                    filters=_filters(d))
        return Response(SavedViewSerializer(view).data, status=201)


class SavedViewDetailView(TenantAPIView):
    permission_classes = [DashboardPermission]

    @extend_schema(responses={204: None})
    def delete(self, request, view_id):
        view = selectors.saved_view_or_404(request.user, view_id)
        services.delete_view(tenant_id=request.user.tenant_id, user=request.user, view=view)
        return Response(status=204)


class SavedViewDefaultView(TenantAPIView):
    """POST : vue par defaut (l'ancienne perd la marque). DELETE : plus de vue par defaut."""

    permission_classes = [DashboardPermission]

    def _set(self, request, view_id, is_default):
        view = selectors.saved_view_or_404(request.user, view_id)
        view = services.set_default_view(tenant_id=request.user.tenant_id, user=request.user, view=view,
                                          is_default=is_default)
        return Response(SavedViewSerializer(view).data)

    @extend_schema(request=None, responses={200: SavedViewSerializer})
    def post(self, request, view_id):
        return self._set(request, view_id, True)

    @extend_schema(request=None, responses={200: SavedViewSerializer})
    def delete(self, request, view_id):
        return self._set(request, view_id, False)
