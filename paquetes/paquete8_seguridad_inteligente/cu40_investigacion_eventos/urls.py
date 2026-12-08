from django.urls import path

from .views import InvestigationEventDetailView, InvestigationOptionsView, InvestigationView

urlpatterns = [
    path("investigations/", InvestigationView.as_view(), name="cu40-investigation"),
    path("investigations/options/", InvestigationOptionsView.as_view(), name="cu40-investigation-options"),
    path(
        "investigations/events/<slug:source>/<str:pk>/",
        InvestigationEventDetailView.as_view(),
        name="cu40-investigation-event",
    ),
]
