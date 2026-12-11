import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout, views as auth_views
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST


import requests
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from allauth.socialaccount.models import SocialAccount, SocialToken

from ..forms import FormularioRegistroPersonalizado
from ..models import Suscripcion, Cuenta, registro_transacciones
from ..services import AccountService
from .. import planes
from .agent_ready import render_page_markdown, wants_markdown

logger = logging.getLogger(__name__)


def _ip_cliente(request) -> str:
    xff = (request.META.get("HTTP_X_FORWARDED_FOR") or "").strip()
    if xff:
        return xff.split(",")[0].strip()[:64]
    return (request.META.get("REMOTE_ADDR") or "unknown")[:64]


def _supera_limite(request, ambito: str, limite: int, ventana_seg: int = 600) -> bool:
    if not getattr(settings, "RATELIMIT_ENABLE", True):
        return False
    clave = f"rl:{ambito}:{_ip_cliente(request)}"
    actual = cache.get(clave, 0)
    if actual >= limite:
        return True
    if actual == 0:
        cache.set(clave, 1, timeout=ventana_seg)
    else:
        try:
            cache.incr(clave)
        except ValueError:
            cache.set(clave, actual + 1, timeout=ventana_seg)
    return False


class RateLimitedLoginView(auth_views.LoginView):
    """LoginView con límite de intentos fallidos por IP para mitigar fuerza bruta."""
    template_name = 'iniciosesion.html'
    MAX_FALLOS = 10
    VENTANA_SEG = 600

    def _clave_fallos(self) -> str:
        return f"rl:login_fail:{_ip_cliente(self.request)}"

    def post(self, request, *args, **kwargs):
        if getattr(settings, "RATELIMIT_ENABLE", True) and cache.get(self._clave_fallos(), 0) >= self.MAX_FALLOS:
            form = self.get_form()
            form.add_error(None, "Demasiados intentos fallidos. Espera unos minutos antes de intentarlo de nuevo.")
            return self.render_to_response(self.get_context_data(form=form), status=429)
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        if getattr(settings, "RATELIMIT_ENABLE", True):
            clave = self._clave_fallos()
            actual = cache.get(clave, 0)
            cache.set(clave, actual + 1, timeout=self.VENTANA_SEG)
        return super().form_invalid(form)

    def form_valid(self, form):
        cache.delete(self._clave_fallos())
        return super().form_valid(form)


@require_POST
def enviar_pregunta(request):
    destino = 'contact' if request.POST.get("next") == "contact" else 'home'
    if _supera_limite(request, "contacto", limite=5, ventana_seg=600):
        messages.error(request, "Has enviado demasiados mensajes seguidos. Intenta de nuevo en unos minutos.")
        return redirect(destino)

    email = (request.POST.get("email") or "").strip()
    message = (request.POST.get("message") or "").strip()
    if not email or not message or "\r" in email or "\n" in email or len(email) > 254:
        messages.error(request, "Por favor ingresa un correo válido y un mensaje.")
        return redirect(destino)
    try:
        validate_email(email)
    except ValidationError:
        messages.error(request, "La dirección de correo electrónico no es válida.")
        return redirect(destino)

    message = message[:2000]
    subject = "Nueva pregunta desde el sitio"
    body = f"Correo: {email}\n\nMensaje:\n{message}"
    if settings.EMAIL_HOST_USER:
        try:
            send_mail(subject, body, None, [settings.EMAIL_HOST_USER])
        except Exception:
            logger.exception("Error enviando correo de contacto desde enviar_pregunta")
            messages.error(request, "No pudimos enviar tu mensaje en este momento. Escríbenos a soporte@prismavault.mx.")
            return redirect(destino)
    messages.success(request, "Tu mensaje ha sido enviado correctamente.")
    return redirect(destino)


def home(request):
    if wants_markdown(request):
        return render_page_markdown(request, 'home')
    if request.user.is_authenticated:
        return redirect('dashboard')
    return render(request, 'index.html')


def registro(request):
    if request.method == 'POST':
        if _supera_limite(request, "registro", limite=10, ventana_seg=600):
            form = FormularioRegistroPersonalizado(request.POST)
            form.add_error(None, "Demasiados intentos de registro desde tu conexión. Intenta más tarde.")
            return render(request, 'registro.html', {'form': form}, status=429)
        form = FormularioRegistroPersonalizado(request.POST)

        if form.is_valid():
            user = form.save()
            login(request, user)
            return redirect('dashboard')
    else:
        form = FormularioRegistroPersonalizado()

    context = {'form': form}
    return render(request, 'registro.html', context)

def politica_privacidad(request):
    """
    Muestra la política de privacidad de la aplicación.
    """
    if wants_markdown(request):
        return render_page_markdown(request, 'privacy_policy')
    return render(request, 'privacy_policy.html')

def terminos_servicio(request):
    """
    Muestra los términos de servicio de la aplicación.
    """
    if wants_markdown(request):
        return render_page_markdown(request, 'terms_of_service')
    return render(request, 'terms_of_service.html')

@login_required
def mi_perfil(request):
    """
    Muestra y permite editar el perfil del usuario.
    """
    context = {
        'suscripcion': Suscripcion.objects.filter(usuario=request.user).first(),
        'nombre_plan': planes.PLANES[planes.plan_de(request.user)]['nombre'],
        'cuota': planes.resumen_cuota(request.user),
        # La conexión real con Drive vive en la cuenta social de allauth
        'google_cuenta': SocialAccount.objects.filter(user=request.user, provider='google').first(),
        'today': timezone.now().date(),
        'palabra_confirmacion': AccountService.PALABRA_CONFIRMACION,
        # Resumen de lo que tiene registrado (y de lo que se borraría con la cuenta)
        'num_cuentas': Cuenta.objects.filter(propietario=request.user).count(),
        'num_movimientos': registro_transacciones.objects.filter(propietario=request.user).count(),
    }
    return render(request, 'mi_perfil.html', context)


GOOGLE_TOKENINFO_URL = 'https://oauth2.googleapis.com/tokeninfo'


@login_required
def drive_conectado(request):
    """Google nos regresa aquí después de "Conectar Google Drive". Preguntamos a Google qué permisos
    trae el token (el usuario puede desmarcar Drive en la pantalla de consentimiento) y dejamos la
    marca `drive_ok` en su cuenta social, que es lo que consultan `tiene_drive` y los botones."""
    cuenta = SocialAccount.objects.filter(user=request.user, provider='google').first()
    token = SocialToken.objects.filter(account=cuenta).first() if cuenta else None
    ok = False
    if token:
        try:
            r = requests.get(GOOGLE_TOKENINFO_URL, params={'access_token': token.token}, timeout=10)
            ok = settings.GOOGLE_DRIVE_SCOPE in r.json().get('scope', '').split()
        except (requests.RequestException, ValueError) as e:
            logger.warning("No se pudo comprobar el permiso de Drive de %s: %s", request.user, e)
    if cuenta is not None:
        cuenta.extra_data = {**(cuenta.extra_data or {}), 'drive_ok': ok}
        cuenta.save(update_fields=['extra_data'])
    if ok:
        messages.success(request, "Google Drive conectado. Ya puedes procesar tus archivos.")
    else:
        messages.warning(request, "No obtuvimos permiso para leer tu Drive. Vuelve a intentarlo y, en la "
                                  "pantalla de Google, deja marcada la casilla de Google Drive.")
    destino = request.GET.get('next', '')
    if not url_has_allowed_host_and_scheme(destino, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        destino = reverse('mi_perfil')
    return redirect(destino)


@login_required
@require_POST
def eliminar_cuenta_usuario(request):
    """
    Borra definitivamente la cuenta del usuario y toda su información.
    El usuario confirma tecleando la palabra ELIMINAR (se valida también aquí,
    no solo en el navegador).
    """
    confirmacion = request.POST.get('confirmacion', '').strip().upper()
    if confirmacion != AccountService.PALABRA_CONFIRMACION:
        messages.error(request, f"Para eliminar tu cuenta escribe {AccountService.PALABRA_CONFIRMACION} en el cuadro de confirmación.")
        return redirect('mi_perfil')

    user = request.user
    try:
        AccountService.eliminar_cuenta(user)
    except Exception as e:
        logger.exception(f"No se pudo eliminar la cuenta de {user.username}: {e}")
        messages.error(request, "No pudimos cancelar tu suscripción en Mercado Pago, así que tu cuenta NO se eliminó. Intenta de nuevo en unos minutos.")
        return redirect('mi_perfil')

    # logout() limpia la sesión; el mensaje va después para que no se pierda con ella
    logout(request)
    messages.success(request, "Tu cuenta y toda tu información fueron eliminadas. ¡Gracias por usar la app!")
    return redirect('home')

