from django.urls import path

from . import views

urlpatterns = [
    path("options/", views.OptionsView.as_view()),
    path("summary/", views.SummaryView.as_view()),
    path("vehicles/", views.VehicleListView.as_view()),
    path("vehicles/<int:pk>/", views.VehicleDetailView.as_view()),
    path("spots/", views.SpotListView.as_view()),
    path("spots/<int:pk>/", views.SpotDetailView.as_view()),
    path("spots/<int:pk>/assign/", views.AssignView.as_view()),
    path("spots/<int:pk>/unassign/", views.UnassignView.as_view()),
    path("spots/<int:pk>/occupy/", views.OccupyView.as_view()),
    path("spots/<int:pk>/release/", views.ReleaseView.as_view()),
    path("authorizations/", views.AuthorizationView.as_view()),
    path("history/", views.HistoryView.as_view()),
]
