"""Señales de seguridad e integridad de la app.

1. Conserva la marca `drive_ok` en `SocialAccount.extra_data` cuando allauth refresca el perfil.
2. Protege contra Pre-Account Takeover al auto-vincular Google OAuth sobre cuentas locales cuyo correo
   aún no estaba verificado (invalida la contraseña local previa y revoca sus sesiones activas).
3. Cifra de forma transparente en reposo (`enc:v1:<uid>:...`) los tokens OAuth (`token` y
   `token_secret`) de `SocialToken` usando la llave por usuario (`LlaveUsuario`).
"""
import logging

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialToken
from allauth.socialaccount.signals import pre_social_login
from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.db.models.signals import post_init, post_save, pre_save
from django.dispatch import receiver
from django.utils import timezone

from .crypto import decrypt_str, encrypt_str, is_encrypted

logger = logging.getLogger(__name__)


def revocar_sesiones_usuario(user) -> int:
    """Elimina todas las sesiones activas pertenecientes a `user`."""
    if not getattr(user, 'pk', None):
        return 0
    target_uid = str(user.pk)
    claves = []
    for sesion in Session.objects.filter(expire_date__gte=timezone.now()):
        try:
            datos = sesion.get_decoded()
        except Exception:
            continue
        if str(datos.get('_auth_user_id')) == target_uid:
            claves.append(sesion.session_key)
    if not claves:
        return 0
    borradas, _ = Session.objects.filter(session_key__in=claves).delete()
    return borradas


@receiver(pre_save, sender=SocialAccount)
def conservar_marca_drive(sender, instance, **kwargs):
    if not instance.pk or 'drive_ok' in (instance.extra_data or {}):
        return
    anterior = SocialAccount.objects.filter(pk=instance.pk).values_list('extra_data', flat=True).first()
    if anterior and anterior.get('drive_ok'):
        instance.extra_data = {**(instance.extra_data or {}), 'drive_ok': True}


@receiver(pre_social_login)
def proteger_vinculacion_oauth_correo_no_verificado(sender, request, sociallogin, **kwargs):
    """Mitiga Pre-Account Takeover (C-01): si una cuenta Google verificada entra por primera vez y
    coincide con un User local cuyo correo NO estaba verificado, invalida la contraseña local previa
    y cierra cualquier sesión activa antes de que allauth vincule la identidad."""
    if sociallogin.is_existing:
        return
    if (sociallogin.state or {}).get('process') == 'connect':
        return

    correos_verificados = {
        ea.email.strip().lower()
        for ea in (sociallogin.email_addresses or [])
        if getattr(ea, 'email', None) and getattr(ea, 'verified', False)
    }
    extra = getattr(sociallogin.account, 'extra_data', None) or {}
    if extra.get('email') and extra.get('email_verified'):
        correos_verificados.add(str(extra['email']).strip().lower())

    for correo in correos_verificados:
        for usuario_local in User.objects.filter(email__iexact=correo):
            estaba_verificado = EmailAddress.objects.filter(
                user=usuario_local,
                email__iexact=correo,
                verified=True,
            ).exists()
            if estaba_verificado:
                continue
            if usuario_local.has_usable_password():
                usuario_local.set_unusable_password()
                usuario_local.save(update_fields=['password'])
                logger.warning(
                    "Contraseña local no verificada invalidada para %s al vincular Google OAuth verificado.",
                    usuario_local.username,
                )
            revocar_sesiones_usuario(usuario_local)
            EmailAddress.objects.update_or_create(
                user=usuario_local,
                email=usuario_local.email or correo,
                defaults={'verified': True, 'primary': True},
            )


def _uid_de_social_token(instance: SocialToken) -> int:
    cache = getattr(getattr(instance, '_state', None), 'fields_cache', {}) or {}
    cuenta = cache.get('account')
    if cuenta is not None and getattr(cuenta, 'user_id', None):
        return int(cuenta.user_id)
    if instance.account_id:
        uid = SocialAccount.objects.filter(pk=instance.account_id).values_list('user_id', flat=True).first()
        if uid:
            return int(uid)
    return 0


def _descifrar_campos_token(instance: SocialToken) -> None:
    for campo in ('token', 'token_secret'):
        valor = getattr(instance, campo, None)
        if is_encrypted(valor):
            setattr(instance, campo, decrypt_str(valor))


@receiver(post_init, sender=SocialToken)
def descifrar_social_token_al_cargar(sender, instance, **kwargs):
    _descifrar_campos_token(instance)


@receiver(pre_save, sender=SocialToken)
def cifrar_social_token_al_guardar(sender, instance, **kwargs):
    uid = _uid_de_social_token(instance)
    for campo in ('token', 'token_secret'):
        valor = getattr(instance, campo, None)
        if valor and not is_encrypted(valor):
            setattr(instance, campo, encrypt_str(str(valor), uid))


@receiver(post_save, sender=SocialToken)
def restaurar_social_token_en_memoria(sender, instance, **kwargs):
    _descifrar_campos_token(instance)
