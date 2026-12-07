from django.urls import path

from dashboard.api import views

urlpatterns = [
    path("dashboard/", views.DashboardView.as_view(), name="dashboard"),
    path("dashboard/targets/", views.TargetView.as_view(), name="dashboard-targets"),
    path("dashboard/stock-levels/", views.StockLevelView.as_view(), name="dashboard-stock-levels"),
    path("dashboard/gap/", views.GapView.as_view(), name="dashboard-gap"),
    path("dashboard/gap/<uuid:article_id>/", views.GapProductView.as_view(), name="dashboard-gap-product"),
    path("dashboard/gap/<uuid:article_id>/equipment/<uuid:equipment_id>/", views.GapEquipmentView.as_view(),
         name="dashboard-gap-equipment"),
    path("dashboard/views/", views.SavedViewListView.as_view(), name="dashboard-views"),
    path("dashboard/views/<uuid:view_id>/", views.SavedViewDetailView.as_view(), name="dashboard-view"),
    path("dashboard/views/<uuid:view_id>/default/", views.SavedViewDefaultView.as_view(),
         name="dashboard-view-default"),
    path("dashboard/options/", views.OptionsView.as_view(), name="dashboard-options"),
    path("dashboard/report/", views.ReportView.as_view(), name="dashboard-report"),
    path("dashboard/audit-dossier/", views.AuditDossierView.as_view(), name="dashboard-audit-dossier"),
    path("dashboard/audit-dossier/options/", views.AuditDossierOptionsView.as_view(),
         name="dashboard-audit-dossier-options"),
    path("dashboard/export/", views.ExportView.as_view(), name="dashboard-export"),
    path("dashboard/thresholds/", views.ThresholdListView.as_view(), name="dashboard-thresholds"),
    path("dashboard/thresholds/<str:code>/", views.ThresholdDetailView.as_view(), name="dashboard-threshold"),
]
