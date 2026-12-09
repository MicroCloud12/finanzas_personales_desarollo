# Apartados del presupuesto: cada vez que el usuario aparta dinero para un concepto queda registrado aquí;
# con "Ya lo pagué" los pendientes se marcan como aplicados. El monto va cifrado como los demás.

import datetime
import django.db.models.deletion
import finanzas.fields
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('finanzas', '0038_presupuesto_compartido'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='ApartadoPresupuesto',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('fecha', models.DateField(default=datetime.date.today)),
                ('monto', finanzas.fields.EncryptedDecimalField(decimal_places=2, max_digits=12)),
                ('aplicado', models.BooleanField(default=False, help_text='Ya se usó para pagar el recibo')),
                ('fecha_aplicado', models.DateField(blank=True, null=True)),
                ('creado', models.DateTimeField(auto_now_add=True)),
                ('presupuesto', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='apartados', to='finanzas.presupuesto')),
                ('propietario', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='apartados_presupuesto', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'verbose_name': 'Apartado de presupuesto',
                'verbose_name_plural': 'Apartados de presupuesto',
                'ordering': ['fecha', 'id'],
            },
        ),
    ]
