from django.urls import path

from . import views

urlpatterns = [
    path("options/", views.OptionsView.as_view()),
    path("summary/", views.SummaryView.as_view()),
    path("requirements/", views.RequirementListView.as_view()),
    path("requirements/<int:pk>/", views.RequirementDetailView.as_view()),
    path("pets/", views.PetListView.as_view()),
    path("pets/<int:pk>/", views.PetDetailView.as_view()),
    path("pets/<int:pk>/documents/", views.DocumentView.as_view()),
    path("pets/<int:pk>/documents/<int:document_id>/download/", views.DocumentDownloadView.as_view()),
    path("pets/<int:pk>/documents/<int:document_id>/review/", views.DocumentReviewView.as_view()),
    path("pets/<int:pk>/request-correction/", views.RequestCorrectionView.as_view()),
    path("pets/<int:pk>/approve/", views.ApproveView.as_view()),
    path("pets/<int:pk>/reject/", views.RejectView.as_view()),
    path("pets/<int:pk>/transfer/", views.TransferView.as_view()),
    path("pets/<int:pk>/deactivate/", views.DeactivateView.as_view()),
    path("pets/<int:pk>/links/", views.LinkView.as_view()),
]
