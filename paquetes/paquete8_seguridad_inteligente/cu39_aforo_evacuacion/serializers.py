from rest_framework import serializers

from .models import EvacuationRollCallEntry


class CapacitySerializer(serializers.Serializer):
    max_occupancy = serializers.IntegerField(min_value=1, max_value=100000)


class StartDrillSerializer(serializers.Serializer):
    notes = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")


class RollCallFilterSerializer(serializers.Serializer):
    search = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    status = serializers.ChoiceField(choices=("", "confirmed", "pending"), required=False, default="")
    kind = serializers.ChoiceField(choices=[("", "")] + list(EvacuationRollCallEntry.Kind.choices),
                                   required=False, default="")
