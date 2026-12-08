from rest_framework import serializers

from security.models import DemoVehicle

STATES = ("AVAILABLE", "ASSIGNED", "OCCUPIED", "INACTIVE")


class VehicleSerializer(serializers.Serializer):
    plate = serializers.CharField(max_length=30)
    resident_id = serializers.IntegerField(min_value=1)
    unit_id = serializers.IntegerField(min_value=1)
    vehicle_type = serializers.ChoiceField(choices=DemoVehicle.Type.choices, default=DemoVehicle.Type.CAR)
    brand = serializers.CharField(max_length=40, required=False, allow_blank=True, default="")
    model = serializers.CharField(max_length=40, required=False, allow_blank=True, default="")
    color = serializers.CharField(max_length=30, required=False, allow_blank=True, default="")
    description = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")


class VehicleFilterSerializer(serializers.Serializer):
    search = serializers.CharField(required=False, allow_blank=True, default="", max_length=60)
    unit_id = serializers.IntegerField(required=False, min_value=1)
    vehicle_type = serializers.ChoiceField(choices=DemoVehicle.Type.choices, required=False, allow_blank=True, default="")
    state = serializers.ChoiceField(choices=("active", "inactive", "all"), required=False, default="active")


class SpotSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=20)
    location = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    is_active = serializers.BooleanField(required=False)


class SpotFilterSerializer(serializers.Serializer):
    search = serializers.CharField(required=False, allow_blank=True, default="", max_length=60)
    state = serializers.ChoiceField(choices=STATES, required=False, allow_blank=True, default="")
    unit_id = serializers.IntegerField(required=False, min_value=1)


class AssignSerializer(serializers.Serializer):
    unit_id = serializers.IntegerField(min_value=1)
    notes = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")


class OccupySerializer(serializers.Serializer):
    vehicle_id = serializers.IntegerField(min_value=1, required=False)
    plate = serializers.CharField(max_length=30, required=False, allow_blank=True, default="")

    def validate(self, attrs):
        if not attrs.get("vehicle_id") and not attrs.get("plate"):
            raise serializers.ValidationError("Indica el vehículo o la placa.")
        return attrs


class AuthorizationQuerySerializer(serializers.Serializer):
    plate = serializers.CharField(max_length=30)


class HistoryFilterSerializer(serializers.Serializer):
    resource = serializers.ChoiceField(choices=("parking_vehicle", "parking_spot"), required=False, allow_blank=True, default="")
    resource_id = serializers.IntegerField(required=False, min_value=1)
    action = serializers.CharField(required=False, allow_blank=True, default="", max_length=40)
