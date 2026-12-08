from django.urls import path

from .views import ChallengeListView, LivenessOptionsView, ReviewChallengeView, VerifyChallengeView

urlpatterns = [
    path("options/", LivenessOptionsView.as_view(), name="cu38-options"),
    path("challenges/", ChallengeListView.as_view(), name="cu38-challenges"),
    path("challenges/<int:challenge_id>/verify/", VerifyChallengeView.as_view(), name="cu38-verify"),
    path("challenges/<int:challenge_id>/review/", ReviewChallengeView.as_view(), name="cu38-review"),
]
