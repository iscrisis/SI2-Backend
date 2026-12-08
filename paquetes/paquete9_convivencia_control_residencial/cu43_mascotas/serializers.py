from rest_framework import serializers

from .models import PetDocument, Species

SPECIES = [value for value, _ in Species.choices]


class PetFilterSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=["", "PENDING", "OBSERVED", "APPROVED", "REJECTED", "INACTIVE"],
                                     required=False, default="")
    species = serializers.ChoiceField(choices=[""] + SPECIES, required=False, default="")
    unit_id = serializers.IntegerField(required=False, min_value=1)
    resident_id = serializers.IntegerField(required=False, min_value=1)
    search = serializers.CharField(required=False, allow_blank=True, max_length=80, default="")
    include_inactive = serializers.BooleanField(required=False, default=False)


class PetSerializer(serializers.Serializer):
    unit_id = serializers.IntegerField(min_value=1)
    resident_id = serializers.IntegerField(min_value=1, required=False)
    name = serializers.CharField(max_length=80)
    species = serializers.ChoiceField(choices=SPECIES)
    breed = serializers.CharField(max_length=80, required=False, allow_blank=True, default="")
    features = serializers.CharField(max_length=300)


class PetUpdateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=80, required=False)
    species = serializers.ChoiceField(choices=SPECIES, required=False)
    breed = serializers.CharField(max_length=80, required=False, allow_blank=True)
    features = serializers.CharField(max_length=300, required=False)


class DocumentUploadSerializer(serializers.Serializer):
    requirement_id = serializers.IntegerField(min_value=1, required=False)


class DocumentReviewSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=[PetDocument.Status.APPROVED, PetDocument.Status.OBSERVED])
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class NoteSerializer(serializers.Serializer):
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class TransferSerializer(serializers.Serializer):
    unit_id = serializers.IntegerField(min_value=1, required=False)
    resident_id = serializers.IntegerField(min_value=1, required=False)
    reason = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")


class DeactivateSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=300)


class LinkSerializer(serializers.Serializer):
    infraction_case_id = serializers.IntegerField(min_value=1, required=False)
    incident_id = serializers.IntegerField(min_value=1, required=False)
    note = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")


class RequirementSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120)
    description = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")
    species = serializers.ChoiceField(choices=[""] + SPECIES, required=False, default="")
    is_active = serializers.BooleanField(required=False, default=True)
