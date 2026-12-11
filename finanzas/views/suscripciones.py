import hashlib
import hmac
import json
import logging
import os
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .. import planes
from ..models import Suscripcion
from ..services import AccountService, MercadoPagoService, RISCService

logger = logging.getLogger(__name__)


def _firma_mp_valida(request, data_id: str | None) -> bool:
    """Valida la cabecera HMAC-SHA256 `x-signature` de Mercado Pago cuando MERCADOPAGO_WEBHOOK_SECRET está definida."""
    secreto = (os.getenv('MERCADOPAGO_WEBHOOK_SECRET') or getattr(settings, 'MERCADOPAGO_WEBHOOK_SECRET', '') or '').strip()
    if not secreto:
        return True
    x_signature = request.headers.get('x-signature', '')
    if not x_signature or not data_id:
        return False
    partes = {}
    for item in x_signature.split(','):
        if '=' in item:
            k, v = item.split('=', 1)
            partes[k.strip().lower()] = v.strip()
    ts = partes.get('ts')
    v1 = partes.get('v1')
    if not ts or not v1:
        return False
    x_request_id = request.headers.get('x-request-id', '').strip()
    segmentos = [f"id:{data_id};"]
    if x_request_id:
        segmentos.append(f"request-id:{x_request_id};")
    segmentos.append(f"ts:{ts};")
    manifest = "".join(segmentos).encode('utf-8')
    esperado = hmac.new(secreto.encode('utf-8'), manifest, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperado, v1.lower())


@login_required
def gestionar_suscripcion(request):
    """Muestra los tres planes (Gratis, Personal, Pro), el plan vigente y los links de pago."""
    suscripcion, _ = Suscripcion.objects.get_or_create(usuario=request.user)
    plan_actual = planes.plan_de(request.user)

    links = {}
    try:
        mp_service = MercadoPagoService()
        success_url = request.build_absolute_uri(reverse('suscripcion_exitosa'))
        for plan in planes.PLANES_DE_PAGO:
            for periodo in planes.PERIODOS:
                links[f"{plan}_{periodo}"] = mp_service.crear_link_suscripcion(request.user, success_url, plan, periodo)
    except Exception:
        logger.exception("Error generando links de suscripción para %s", request.user.username)
        messages.error(request, "No pudimos generar los enlaces de pago en este momento. Intenta más tarde.")

    tarjetas = []
    for clave in (planes.GRATIS, planes.PERSONAL, planes.PRO):
        datos = planes.PLANES[clave]
        tarjetas.append({
            'clave': clave, 'nombre': datos['nombre'], 'resumen': datos['resumen'],
            'mensual': datos['mensual'], 'anual': datos['anual'], 'anual_por_mes': datos['anual'] // 12,
            'docs_mes': datos['docs_mes'], 'cfdi': datos['cfdi'], 'actual': clave == plan_actual,
            'link_mensual': links.get(f"{clave}_mensual"), 'link_anual': links.get(f"{clave}_anual"),
        })

    context = {
        'suscripcion': suscripcion,
        'plan_actual': plan_actual,
        'nombre_plan_actual': planes.PLANES[plan_actual]['nombre'],
        'tarjetas': tarjetas,
        'cuota': planes.resumen_cuota(request.user),
    }
    return render(request, 'gestionar_suscripcion.html', context)


@login_required
@require_POST
def cancelar_suscripcion(request):
    """Cancela el cobro recurrente en Mercado Pago. El usuario conserva Premium hasta `fecha_fin`."""
    destino = 'gestionar_suscripcion' if request.POST.get('next') == 'gestionar_suscripcion' else 'mi_perfil'
    try:
        suscripcion, cancelada = AccountService.cancelar_suscripcion(request.user)
    except Exception as e:
        logger.exception(f"Error cancelando la suscripción de {request.user.username}: {e}")
        messages.error(request, "No pudimos cancelar tu suscripción en Mercado Pago. Intenta de nuevo en unos minutos.")
        return redirect(destino)

    if not cancelada:
        messages.info(request, "No tienes una suscripción activa que cancelar.")
    else:
        fecha_fin = timezone.localtime(suscripcion.fecha_fin).strftime('%d/%m/%Y')
        messages.success(request, f"Tu suscripción se canceló: no habrá más cobros. Conservas Premium hasta el {fecha_fin}.")
    return redirect(destino)


def _aplicar_estado_mp(suscripcion, sub_data, mp_service, subscription_id):
    """Copia a nuestra Suscripcion lo que dice Mercado Pago de un preapproval (authorized/cancelled/paused)."""
    status = sub_data.get("status")
    if status == 'authorized':
        plan, periodo = mp_service.plan_por_preapproval(sub_data.get("preapproval_plan_id"))
        anterior = suscripcion.id_suscripcion_mercadopago
        if anterior and anterior != subscription_id:
            try:
                mp_service.cancelar_preapproval(anterior)
            except Exception as e:
                logger.error(f"No se pudo cancelar el preapproval anterior {anterior}: {e}")

        ahora = timezone.now()
        mismo_preapproval_vigente = (
            anterior == subscription_id
            and suscripcion.estado == 'activa'
            and suscripcion.plan == plan
            and suscripcion.periodo == periodo
            and suscripcion.fecha_fin is not None
            and suscripcion.fecha_fin > ahora + timedelta(days=3)
        )
        suscripcion.estado = 'activa'
        suscripcion.plan = plan
        suscripcion.periodo = periodo
        suscripcion.id_suscripcion_mercadopago = subscription_id
        if not mismo_preapproval_vigente:
            suscripcion.fecha_inicio = ahora
            suscripcion.fecha_fin = ahora + timedelta(days=planes.DIAS_POR_PERIODO[periodo])
        suscripcion.fecha_cancelacion = None
    elif status == 'cancelled':
        suscripcion.estado = 'cancelada'
        suscripcion.fecha_cancelacion = suscripcion.fecha_cancelacion or timezone.now()
    elif status == 'paused':
        suscripcion.estado = 'pausada'
    suscripcion.save()


def _suscripcion_de(subscription_id, sub_data):
    """Encuentra de quién es un preapproval: por id guardado, por external_reference o por correo del pagador."""
    suscripcion = Suscripcion.objects.filter(id_suscripcion_mercadopago=subscription_id).first()
    if suscripcion:
        return suscripcion
    referencia = str(sub_data.get("external_reference") or "").strip()
    user = User.objects.filter(pk=int(referencia)).first() if referencia.isdigit() else None
    if user is None and sub_data.get("payer_email"):
        user = User.objects.filter(email__iexact=sub_data["payer_email"]).first()
    if user is None:
        return None
    return Suscripcion.objects.get_or_create(usuario=user)[0]


def _vincular_preapproval(user, preapproval_id):
    """Liga un preapproval al usuario logueado al regresar de Mercado Pago, verificando que no pertenezca a otro."""
    if Suscripcion.objects.filter(id_suscripcion_mercadopago=preapproval_id).exclude(usuario=user).exists():
        logger.warning(f"{user.username} intentó ligar el preapproval {preapproval_id}, que ya es de otro usuario")
        return False
    mp_service = MercadoPagoService()
    respuesta = mp_service.sdk.preapproval().get(preapproval_id)
    if respuesta.get("status") != 200:
        logger.warning(f"Mercado Pago respondió {respuesta.get('status')} al consultar {preapproval_id}")
        return False
    sub_data = respuesta["response"]
    if sub_data.get("preapproval_plan_id") not in mp_service.planes.values():
        logger.warning(f"El preapproval {preapproval_id} no es de ninguno de nuestros planes")
        return False

    referencia = str(sub_data.get("external_reference") or "").strip()
    if referencia and referencia != str(user.pk):
        logger.warning(
            "%s intentó ligar el preapproval %s cuyo external_reference (%s) pertenece a otro usuario",
            user.username, preapproval_id, referencia,
        )
        return False

    payer_email = (sub_data.get("payer_email") or "").strip()
    if not referencia and payer_email:
        if User.objects.filter(email__iexact=payer_email).exclude(pk=user.pk).exists():
            logger.warning(
                "%s intentó ligar el preapproval %s cuyo payer_email coincide con otra cuenta registrada",
                user.username, preapproval_id,
            )
            return False

    suscripcion, _ = Suscripcion.objects.get_or_create(usuario=user)
    _aplicar_estado_mp(suscripcion, sub_data, mp_service, preapproval_id)
    logger.info(f"Preapproval {preapproval_id} ({sub_data.get('status')}) ligado a {user.username} al regresar de Mercado Pago")
    return True


@login_required
def suscripcion_exitosa(request):
    """Regreso desde Mercado Pago después de pagar."""
    preapproval_id = (request.GET.get('preapproval_id') or '').strip()
    logger.info(f"Regreso de Mercado Pago de {request.user.username} (preapproval_id presente: {bool(preapproval_id)})")
    if preapproval_id:
        try:
            if _vincular_preapproval(request.user, preapproval_id):
                suscripcion = Suscripcion.objects.get(usuario=request.user)
                if suscripcion.is_active():
                    nombre = planes.PLANES[suscripcion.plan]['nombre']
                    messages.success(request, f"¡Listo! Tu plan {nombre} ya está activo.")
                    return redirect('gestionar_suscripcion')
        except Exception as e:
            logger.exception(f"Error ligando el preapproval {preapproval_id} a {request.user.username}: {e}")
    messages.success(request, "¡Tu pago se está procesando! La activación puede tardar unos minutos.")
    return redirect('gestionar_suscripcion')


@login_required
def suscripcion_fallida(request):
    messages.error(request, "Hubo un problema con tu pago. Por favor, intenta de nuevo.")
    return redirect('gestionar_suscripcion')


@csrf_exempt
def mercadopago_webhook(request):
    """Recibe notificaciones de Mercado Pago para actualizar el estado de las suscripciones."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    try:
        data = json.loads(request.body)
        topic = data.get("type")
        subscription_id = (data.get("data") or {}).get("id") if isinstance(data.get("data"), dict) else None

        if not _firma_mp_valida(request, str(subscription_id) if subscription_id else request.GET.get("data.id")):
            logger.warning("Firma x-signature inválida en webhook de Mercado Pago.")
            return HttpResponse(status=401)

        if topic == "subscription_preapproval":
            if not subscription_id:
                return HttpResponse(status=400)

            mp_service = MercadoPagoService()
            subscription_details = mp_service.sdk.preapproval().get(subscription_id)

            if subscription_details["status"] == 200:
                sub_data = subscription_details["response"]
                suscripcion_obj = _suscripcion_de(subscription_id, sub_data)
                if suscripcion_obj is None:
                    logger.warning(
                        f"Webhook del preapproval {subscription_id}: ningún usuario con ese id, "
                        f"external_reference ni correo {sub_data.get('payer_email')}"
                    )
                    return HttpResponse(status=404)

                _aplicar_estado_mp(suscripcion_obj, sub_data, mp_service, subscription_id)

    except (json.JSONDecodeError, KeyError, Suscripcion.DoesNotExist) as e:
        logger.error(f"Error procesando webhook de Mercado Pago: {e}")
        return HttpResponse(status=400)

    return HttpResponse(status=200)


@csrf_exempt
def risc_webhook(request):
    """Endpoint para recibir y procesar notificaciones de seguridad de Google RISC."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    try:
        security_token = request.body.decode('utf-8')
        risc_service = RISCService()
        payload = risc_service.validate_token(security_token)
        risc_service.process_security_event(payload)
        return HttpResponse(status=202)
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as e:
        logger.error(f"Error procesando el webhook de RISC: {e}")
        return JsonResponse({'error': 'Invalid security event token'}, status=400)
