"""
Catálogo inicial de planes SaaS.

Sin esta migración una base nueva no tenía ningún plan y el alta pública de
condominios respondía 400 ("No hay planes de suscripción disponibles") hasta
que alguien ejecutara a mano `tenancy/seed_plans.py`.

Es idempotente: solo crea los planes cuyo `code` no existe. Nunca modifica ni
duplica un plan ya presente (precios o límites editados por la plataforma se
respetan) y la reversión no borra nada, porque puede haber suscripciones y
pagos que los referencian.
"""

from decimal import Decimal

from django.db import migrations


DEFAULT_PLANS = [
    {
        "code": "esencial",
        "name": "Plan Esencial",
        "tagline": "Ideal para condominios pequeños o comunidades residenciales compactas.",
        "description": "Control esencial de accesos y visitantes con tecnología QR rápida.",
        "price_bob": Decimal("150.00"),
        "price_usd": Decimal("22.00"),
        "billing_period": "MONTHLY",
        "max_units": 30,
        "max_residents": 100,
        "features": [
            "Hasta 30 departamentos o casas",
            "Pases de visita con Código QR instantáneo",
            "Gestión completa de residentes y unidades",
            "Bitácora digital de accesos en tiempo real",
            "Soporte por correo electrónico 24/7",
        ],
        "is_popular": False,
        "order": 1,
    },
    {
        "code": "profesional",
        "name": "Plan Profesional",
        "tagline": "La opción predilecta para condominios modernos y torres residenciales.",
        "description": "Plataforma completa de seguridad con biometría facial, finanzas y áreas comunes.",
        "price_bob": Decimal("350.00"),
        "price_usd": Decimal("50.00"),
        "billing_period": "MONTHLY",
        "max_units": 120,
        "max_residents": 500,
        "features": [
            "Hasta 120 departamentos o casas",
            "Todo lo incluido en el Plan Esencial",
            "Reconocimiento Facial biométrico de alta precisión",
            "Notificaciones push automáticas a residentes",
            "Gestión y reserva de áreas sociales y canchas",
            "Control de expensas y cobros integrados con Stripe",
            "Soporte prioritario y capacitación técnica inicial",
        ],
        "is_popular": True,
        "order": 2,
    },
    {
        "code": "corporativo",
        "name": "Plan Corporativo",
        "tagline": "Para complejos residenciales de gran escala y urbanizaciones privadas.",
        "description": "Potencia empresarial sin límites, con soporte 24/7 y multi-garitas simultáneas.",
        "price_bob": Decimal("700.00"),
        "price_usd": Decimal("100.00"),
        "billing_period": "MONTHLY",
        "max_units": 500,
        "max_residents": 2000,
        "features": [
            "Hasta 500 departamentos o casas",
            "Todo lo incluido en el Plan Profesional",
            "Múltiples garitas y accesos simultáneos",
            "Integración con barreras vehiculares y cámaras IP",
            "Auditoría y trazabilidad avanzada de seguridad",
            "Exportación contable y reportes ejecutivos",
            "Gerente de cuenta dedicado y SLA 99.9%",
        ],
        "is_popular": False,
        "order": 3,
    },
]


def seed_plans(apps, schema_editor):
    SubscriptionPlan = apps.get_model("tenancy", "SubscriptionPlan")
    alias = schema_editor.connection.alias
    for plan in DEFAULT_PLANS:
        values = dict(plan)
        code = values.pop("code")
        SubscriptionPlan.objects.using(alias).get_or_create(code=code, defaults=values)


class Migration(migrations.Migration):
    dependencies = [("tenancy", "0002_subscriptionplan_saaspayment_tenantsubscription")]

    operations = [migrations.RunPython(seed_plans, migrations.RunPython.noop)]
