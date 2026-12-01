# Conexión bancaria por agregador (Belvo): el link del usuario con su banco y el mapeo de cada cuenta
# que reporta el banco a una Cuenta del libro mayor. link_id, nombre y numero van cifrados (Nivel 2).

import django.db.models.deletion
import finanzas.fields
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('finanzas', '0035_cifrar_datos_existentes'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='ConexionBancaria',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('proveedor', models.CharField(default='belvo', help_text='Clave del proveedor (ver finanzas/bancos)', max_length=20)),
                ('link_id', finanzas.fields.EncryptedCharField(help_text='Identificador del link en el proveedor', max_length=100)),
                ('institucion', models.CharField(blank=True, default='', help_text='Código del banco en el proveedor', max_length=100)),
                ('institucion_nombre', models.CharField(blank=True, default='', max_length=100)),
                ('estado', models.CharField(choices=[('ACTIVA', 'Activa'), ('ERROR', 'Con error')], default='ACTIVA', max_length=10)),
                ('ultimo_error', models.CharField(blank=True, default='', max_length=300)),
                ('ultima_sincronizacion', models.DateTimeField(blank=True, null=True)),
                ('creada', models.DateTimeField(auto_now_add=True)),
                ('propietario', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='conexiones_bancarias', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'verbose_name': 'Conexión bancaria',
                'verbose_name_plural': 'Conexiones bancarias',
                'ordering': ['-creada'],
            },
        ),
        migrations.CreateModel(
            name='CuentaVinculada',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('id_externo', models.CharField(help_text='Id de la cuenta en el proveedor', max_length=100)),
                ('nombre', finanzas.fields.EncryptedCharField(help_text='Como la llama el banco', max_length=100)),
                ('numero', finanzas.fields.EncryptedCharField(blank=True, default='', help_text='Número o terminación enmascarada', max_length=50)),
                ('categoria', models.CharField(blank=True, default='', help_text='Categoría del proveedor (CHECKING_ACCOUNT, CREDIT_CARD…)', max_length=40)),
                ('moneda', models.CharField(blank=True, default='MXN', max_length=3)),
                ('conexion', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='cuentas', to='finanzas.conexionbancaria')),
                ('cuenta', models.ForeignKey(blank=True, help_text='Cuenta del libro mayor a la que se ligan sus movimientos', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='vinculos_banco', to='finanzas.cuenta')),
            ],
            options={
                'verbose_name': 'Cuenta vinculada',
                'verbose_name_plural': 'Cuentas vinculadas',
                'ordering': ['id'],
                'unique_together': {('conexion', 'id_externo')},
            },
        ),
    ]
