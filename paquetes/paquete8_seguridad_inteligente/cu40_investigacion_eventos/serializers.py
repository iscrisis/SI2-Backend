from rest_framework import serializers


class InvestigationQuerySerializer(serializers.Serializer):
    """Filtros de la investigación. Las fechas son días del huso del condominio."""

    date_from = serializers.DateField(required=False, allow_null=True)
    date_to = serializers.DateField(required=False, allow_null=True)
    person = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    unit = serializers.IntegerField(required=False, allow_null=True, min_value=1)

    def validate(self, attrs):
        unknown = set(self.initial_data) - set(self.fields)
        if unknown:
            raise serializers.ValidationError({key: ["Filtro no reconocido."] for key in sorted(unknown)})
        return attrs
