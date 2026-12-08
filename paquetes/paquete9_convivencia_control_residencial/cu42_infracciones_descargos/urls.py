from django.urls import path

from . import views

urlpatterns = [
    path("options/", views.OptionsView.as_view()),
    path("cases/", views.CaseListView.as_view()),
    path("cases/<int:pk>/", views.CaseDetailView.as_view()),
    path("cases/<int:pk>/evidence/", views.EvidenceView.as_view()),
    path("cases/<int:pk>/evidence/<int:evidence_id>/download/", views.EvidenceDownloadView.as_view()),
    path("cases/<int:pk>/request-info/", views.RequestInfoView.as_view()),
    path("cases/<int:pk>/verify/", views.VerifyView.as_view()),
    path("cases/<int:pk>/notify/", views.NotifyView.as_view()),
    path("cases/<int:pk>/defenses/", views.DefenseView.as_view()),
    path("cases/<int:pk>/start-review/", views.StartReviewView.as_view()),
    path("cases/<int:pk>/resolve/", views.ResolveView.as_view()),
    path("cases/<int:pk>/archive/", views.ArchiveView.as_view()),
]
