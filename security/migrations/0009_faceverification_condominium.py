"""CU17: verificación facial aislada por condominio (campo aditivo + relleno)."""

import django.db.models.deletion
from django.db import migrations, models


def backfill_condominium(apps, schema_editor):
    FaceVerification = apps.get_model("security", "FaceVerification")
    alias = schema_editor.connection.alias
    pending = FaceVerification.objects.using(alias).filter(condominium__isnull=True).select_related(
        "matched_resident", "guard_staff"
    )
    for verification in pending.iterator():
        condominium_id = (
            getattr(verification.matched_resident, "condominium_id", None)
            or getattr(verification.guard_staff, "condominium_id", None)
        )
        if condominium_id:
            FaceVerification.objects.using(alias).filter(pk=verification.pk).update(condominium_id=condominium_id)


class Migration(migrations.Migration):
    dependencies = [
        ("condominiums", "0007_resident_condominium_staff_condominium"),
        ("security", "0008_cu32_visual_vision"),
    ]

    operations = [
        migrations.AddField(
            model_name="faceverification",
            name="condominium",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="face_verifications",
                to="condominiums.condominium",
            ),
        ),
        migrations.RunPython(backfill_condominium, migrations.RunPython.noop),
    ]
