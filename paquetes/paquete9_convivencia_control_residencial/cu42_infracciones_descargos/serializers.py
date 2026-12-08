from rest_framework import serializers

from .models import InfractionCase


class CaseCreateSerializer(serializers.Serializer):
    occurred_at = serializers.DateTimeField()
    reason = serializers.CharField(max_length=160, min_length=3)
    description = serializers.CharField(max_length=4000, min_length=10)
    unit_id = serializers.IntegerField(min_value=1)
    resident_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    vehicle_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)


class CaseFilterSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=InfractionCase.Status.choices, required=False, allow_blank=True, default="")
    search = serializers.CharField(required=False, allow_blank=True, default="", max_length=80)
    unit_id = serializers.IntegerField(required=False, min_value=1)
    mine = serializers.BooleanField(required=False, default=False)


class MessageSerializer(serializers.Serializer):
    message = serializers.CharField(max_length=500, min_length=5)


class VerifySerializer(serializers.Serializer):
    rule_reference = serializers.CharField(max_length=200, min_length=3)
    notes = serializers.CharField(max_length=2000, required=False, allow_blank=True, default="")
    resident_id = serializers.IntegerField(min_value=1, required=False)
    without_evidence = serializers.BooleanField(required=False, default=False)


class NotifySerializer(serializers.Serializer):
    defense_deadline = serializers.DateTimeField(required=False, allow_null=True)
    message = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")


class DefenseSerializer(serializers.Serializer):
    statement = serializers.CharField(max_length=4000, min_length=10)


class ResolveSerializer(serializers.Serializer):
    outcome = serializers.ChoiceField(choices=InfractionCase.Outcome.choices)
    resolution = serializers.CharField(max_length=4000, min_length=20)
    measures = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class ArchiveSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=1000, min_length=10)
