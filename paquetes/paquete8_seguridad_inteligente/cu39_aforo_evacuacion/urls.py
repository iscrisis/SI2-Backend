from django.urls import path

from .views import CapacityView, ConfirmEntryView, DrillDetailView, DrillListView, FinishDrillView, OccupancyView

urlpatterns = [
    path("occupancy/", OccupancyView.as_view(), name="cu39-occupancy"),
    path("occupancy/capacity/", CapacityView.as_view(), name="cu39-capacity"),
    path("drills/", DrillListView.as_view(), name="cu39-drills"),
    path("drills/<int:drill_id>/", DrillDetailView.as_view(), name="cu39-drill-detail"),
    path("drills/<int:drill_id>/entries/<int:entry_id>/confirm/", ConfirmEntryView.as_view(), name="cu39-confirm"),
    path("drills/<int:drill_id>/finish/", FinishDrillView.as_view(), name="cu39-finish"),
]
