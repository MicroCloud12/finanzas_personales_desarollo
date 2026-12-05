# Gasto de presupuesto compartido entre varias personas: `personas` (1 = solo yo, lo que ya existía) y
# `compartido_con` (nombre, cifrado como la categoría). El monto guardado sigue siendo el precio real.

import finanzas.fields
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('finanzas', '0037_usuario_proveedor'),
    ]

    operations = [
        migrations.AddField(
            model_name='presupuesto',
            name='personas',
            field=models.PositiveSmallIntegerField(default=1, help_text='Entre cuántas personas se reparte el pago (1 = lo pagas tú solo).'),
        ),
        migrations.AddField(
            model_name='presupuesto',
            name='compartido_con',
            field=finanzas.fields.EncryptedCharField(blank=True, default='', help_text='Con quién lo compartes (ej. Mamá); solo informativo.', max_length=100),
        ),
    ]
