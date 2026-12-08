from django.urls import path

from labo.api import views

urlpatterns = [
    path("lab/samples/", views.SampleListView.as_view(), name="lab-sample-list"),
    path("lab/samples/options/", views.LabOptionsView.as_view(), name="lab-options"),
    path("lab/samples/<uuid:pk>/result/", views.ResultView.as_view(), name="lab-result"),
]
