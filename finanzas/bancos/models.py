"""
Modelos de la conexión bancaria. Se registran en la app `finanzas` (los importa finanzas/models.py).

ConexionBancaria  un link del usuario con un banco a través de un proveedor (Belvo…). El `link_id`
                  va cifrado con los mismos campos cifrados del proyecto (Nivel 2, por usuario).
CuentaVinculada   cada cuenta que el banco reporta para ese link y la `Cuenta` del libro mayor a la
                  que el usuario decidió ligarla (sin `cuenta` = no se importan sus movimientos).
UsuarioProveedor  el usuario de la app registrado en el proveedor (Syncfy pide un "user" por persona
                  y con él abre las sesiones); su id va cifrado.
"""
from django.contrib.auth.models import User
from django.db import models

from ..fields import EncryptedCharField, EncryptedQuerySet

_EncryptedManager = models.Manager.from_queryset(EncryptedQuerySet)


class ConexionBancaria(models.Model):
    ESTADOS = (
        ('ACTIVA', 'Activa'),
        ('ERROR', 'Con error'),
    )

    propietario = models.ForeignKey(User, on_delete=models.CASCADE, related_name='conexiones_bancarias')
    proveedor = models.CharField(max_length=20, default='belvo', help_text="Clave del proveedor (ver finanzas/bancos)")
    link_id = EncryptedCharField(max_length=100, help_text="Identificador del link en el proveedor")
    institucion = models.CharField(max_length=100, blank=True, default='', help_text="Código del banco en el proveedor")
    institucion_nombre = models.CharField(max_length=100, blank=True, default='')
    estado = models.CharField(max_length=10, choices=ESTADOS, default='ACTIVA')
    ultimo_error = models.CharField(max_length=300, blank=True, default='')
    ultima_sincronizacion = models.DateTimeField(null=True, blank=True)
    creada = models.DateTimeField(auto_now_add=True)

    objects = _EncryptedManager()

    class Meta:
        ordering = ['-creada']
        verbose_name = "Conexión bancaria"
        verbose_name_plural = "Conexiones bancarias"

    def __str__(self):
        return f"{self.nombre_banco} ({self.proveedor})"

    @property
    def nombre_banco(self):
        return self.institucion_nombre or self.institucion or self.proveedor

    @property
    def etiqueta_proveedor(self):
        from . import PROVEEDORES
        clase = PROVEEDORES.get(self.proveedor)
        return clase.etiqueta if clase else self.proveedor

    def cuentas_mapeadas(self):
        """{id de cuenta en el proveedor: Cuenta del usuario} solo de las cuentas que el usuario ligó."""
        return {cv.id_externo: cv.cuenta for cv in self.cuentas.select_related('cuenta') if cv.cuenta_id}

    def marcar_error(self, mensaje):
        self.estado, self.ultimo_error = 'ERROR', str(mensaje)[:300]
        self.save(update_fields=['estado', 'ultimo_error'])

    def marcar_ok(self, cuando):
        self.estado, self.ultimo_error, self.ultima_sincronizacion = 'ACTIVA', '', cuando
        self.save(update_fields=['estado', 'ultimo_error', 'ultima_sincronizacion'])


class CuentaVinculada(models.Model):
    conexion = models.ForeignKey(ConexionBancaria, on_delete=models.CASCADE, related_name='cuentas')
    id_externo = models.CharField(max_length=100, help_text="Id de la cuenta en el proveedor")
    nombre = EncryptedCharField(max_length=100, help_text="Como la llama el banco")
    numero = EncryptedCharField(max_length=50, blank=True, default='', help_text="Número o terminación enmascarada")
    categoria = models.CharField(max_length=40, blank=True, default='', help_text="Categoría del proveedor (CHECKING_ACCOUNT, CREDIT_CARD…)")
    moneda = models.CharField(max_length=3, blank=True, default='MXN')
    cuenta = models.ForeignKey('finanzas.Cuenta', on_delete=models.SET_NULL, null=True, blank=True,
                               related_name='vinculos_banco', help_text="Cuenta del libro mayor a la que se ligan sus movimientos")

    objects = _EncryptedManager()

    class Meta:
        unique_together = ('conexion', 'id_externo')
        ordering = ['id']
        verbose_name = "Cuenta vinculada"
        verbose_name_plural = "Cuentas vinculadas"

    def __str__(self):
        return f"{self.nombre} ({self.numero or self.categoria})"

    @property
    def propietario_id(self):
        """Los campos cifrados toman la llave del dueño a partir de este atributo."""
        return self.conexion.propietario_id if self.conexion_id else None

    @property
    def tipo_sugerido(self):
        """Tipo de Cuenta que sugiere la categoría del proveedor (CREDIT_CARD -> CREDITO…)."""
        from .base import TIPO_POR_CATEGORIA
        return TIPO_POR_CATEGORIA.get((self.categoria or '').upper(), 'DEBITO')

    @property
    def tipo_sugerido_nombre(self):
        from ..models import Cuenta
        return dict(Cuenta.TIPO_CUENTA).get(self.tipo_sugerido, self.tipo_sugerido)


class UsuarioProveedor(models.Model):
    propietario = models.ForeignKey(User, on_delete=models.CASCADE, related_name='usuarios_proveedor')
    proveedor = models.CharField(max_length=20, help_text="Clave del proveedor (ver finanzas/bancos)")
    id_externo = EncryptedCharField(max_length=100, help_text="Id del usuario en el proveedor (id_user de Syncfy)")
    creado = models.DateTimeField(auto_now_add=True)

    objects = _EncryptedManager()

    class Meta:
        unique_together = ('propietario', 'proveedor')
        verbose_name = "Usuario en proveedor"
        verbose_name_plural = "Usuarios en proveedores"

    def __str__(self):
        return f"{self.propietario_id} en {self.proveedor}"
