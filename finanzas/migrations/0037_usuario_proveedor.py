# Usuario registrado en el proveedor bancario (Syncfy: su id_user) para cada usuario de la app.
# id_externo va cifrado (Nivel 2), como el link_id de ConexionBancaria.

import django.db.models.deletion
import finanzas.fields
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('finanzas', '0036_conexion_bancaria'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='UsuarioProveedor',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('proveedor', models.CharField(help_text='Clave del proveedor (ver finanzas/bancos)', max_length=20)),
                ('id_externo', finanzas.fields.EncryptedCharField(help_text='Id del usuario en el proveedor (id_user de Syncfy)', max_length=100)),
                ('creado', models.DateTimeField(auto_now_add=True)),
                ('propietario', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='usuarios_proveedor', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'verbose_name': 'Usuario en proveedor',
                'verbose_name_plural': 'Usuarios en proveedores',
                'unique_together': {('propietario', 'proveedor')},
            },
        ),
    ]
