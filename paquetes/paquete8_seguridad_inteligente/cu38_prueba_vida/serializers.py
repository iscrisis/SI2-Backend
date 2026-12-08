from rest_framework import serializers


class StartChallengeSerializer(serializers.Serializer):
    resident_id = serializers.IntegerField(min_value=1)


class VerifyChallengeSerializer(serializers.Serializer):
    nonce = serializers.UUIDField()
    # Validación de cantidad y tamaño en el servicio, para registrar el motivo del rechazo.
    frames = serializers.ListField(child=serializers.CharField(allow_blank=False, trim_whitespace=False),
                                   allow_empty=True, max_length=30)


class ReviewSerializer(serializers.Serializer):
    human_confirmed = serializers.BooleanField()
