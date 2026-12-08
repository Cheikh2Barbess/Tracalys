from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/v1/", include("core.urls")),
    path("api/v1/", include("tenants.api.urls")),
    path("api/v1/", include("catalog.api.urls")),
    path("api/v1/", include("audit.api.urls")),
    path("api/v1/", include("lots.api.urls")),
    path("api/v1/", include("production.api.urls")),
    path("api/v1/", include("shipping.api.urls")),
    path("api/v1/", include("dashboard.api.urls")),
    path("api/v1/", include("actions.api.urls")),
    path("api/v1/", include("labo.api.urls")),
    path("api/v1/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/v1/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="docs"),
]
