import json
import logging
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from .. import planes
from ..models import Factura, TiendaFacturacion
from ..services import BillingService
from ..services.billing_service import (
    MAX_CAMPOS_TIENDA,
    limpiar_campos_requeridos,
    limpiar_nombre_campo,
    limpiar_nombre_tienda,
    validar_url_portal,
)
from ..tasks import process_drive_for_invoices, registrar_dueno_tarea
from ..utils import parse_date_safely

logger = logging.getLogger(__name__)


def _denegar_si_no_pro_json(user):
    if not planes.puede_facturar(user):
        return JsonResponse(
            {'status': 'error', 'success': False, 'error': 'La facturación CFDI es exclusiva del plan Pro.',
             'message': 'La facturación CFDI es exclusiva del plan Pro.'},
            status=403,
        )
    return None


@login_required
def facturacion(request):
    """Muestra el historial de facturas registradas."""
    facturas = Factura.objects.filter(propietario=request.user, estado='facturado').order_by('-fecha_emision')

    context = {
        'facturas': facturas,
        'es_usuario_premium': planes.puede_facturar(request.user) and planes.puede_procesar(request.user),
        'plan_actual': planes.plan_de(request.user),
    }
    return render(request, 'lista_facturacion.html', context)


@login_required
def revisar_facturas_pendientes(request):
    """Lista los tickets pendientes para facturación."""
    facturas_pendientes = Factura.objects.filter(propietario=request.user, estado='pendiente').order_by('-fecha_emision')
    return render(request, 'revisar_factura.html', {'tickets': facturas_pendientes})


@login_required
def revisar_factura_detalle(request, ticket_id):
    """Muestra los datos de facturación de un ticket concreto y permite corregir tienda/fecha/total."""
    factura_obj = get_object_or_404(Factura, id=ticket_id, propietario=request.user)

    if request.method == 'POST' and request.POST.get('accion') == 'editar_datos':
        nuevo_tienda = limpiar_nombre_tienda(request.POST.get('tienda'))
        nueva_fecha = request.POST.get('fecha_emision')
        nuevo_total = request.POST.get('total')

        if nuevo_tienda and nueva_fecha and nuevo_total:
            factura_obj.tienda = nuevo_tienda
            try:
                factura_obj.fecha_emision = parse_date_safely(nueva_fecha)
                factura_obj.total = Decimal(nuevo_total)
                factura_obj.save()
                messages.success(request, f"Datos actualizados para {nuevo_tienda}.")
            except (InvalidOperation, ValueError) as e:
                logger.warning("Datos inválidos editando factura %s: %s", ticket_id, e)
                messages.error(request, "El monto o la fecha ingresados no tienen un formato válido.")
            except Exception:
                logger.exception("Error guardando datos de factura %s", ticket_id)
                messages.error(request, "No se pudieron guardar los cambios de la factura.")
        else:
            messages.error(request, "Faltan datos para actualizar la factura.")
        return redirect('revisar_factura', ticket_id=ticket_id)

    contexto_facturacion = BillingService.procesar_datos_facturacion(factura_obj.datos_facturacion, user=request.user)
    if not contexto_facturacion.get('tienda') or contexto_facturacion.get('tienda') == 'DESCONOCIDO':
        contexto_facturacion['tienda'] = factura_obj.tienda
    contexto_facturacion['fecha_emision'] = factura_obj.fecha_emision
    contexto_facturacion['total_pagado'] = factura_obj.total
    contexto_facturacion['archivo_id'] = factura_obj.archivo_drive_id

    otros_pendientes = (
        Factura.objects.filter(propietario=request.user, estado='pendiente')
        .exclude(id=ticket_id)
        .order_by('-fecha_emision')
    )

    return render(
        request,
        'revisar_factura.html',
        {
            'factura': contexto_facturacion,
            'tickets': [factura_obj] + list(otros_pendientes),
            'ticket_seleccionado': factura_obj,
            'factura_json': json.dumps(contexto_facturacion.get('datos_para_cliente', {})),
        },
    )


@require_POST
@login_required
def iniciar_procesamiento_facturacion(request):
    """Inicia la sincronización de tickets pensada para facturación (exclusiva del plan Pro)."""
    denegado = _denegar_si_no_pro_json(request.user)
    if denegado is not None:
        return denegado
    try:
        task = process_drive_for_invoices.delay(request.user.id)
        registrar_dueno_tarea(task.id, request.user.id, request=request)
        return JsonResponse({"task_id": task.id}, status=202)
    except Exception:
        logger.exception("No se pudo iniciar process_drive_for_invoices para usuario %s", request.user.id)
        return JsonResponse({"error": "No se pudo iniciar la sincronización en este momento."}, status=500)


@login_required
def vista_procesamiento_facturacion(request):
    return render(request, 'procesamiento.html', {
        'titulo': 'Sincronización de Facturas',
        'subtitulo': 'Extrae datos fiscales (CFDI) de tus tickets',
        'icono': 'M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z',
        'paso2': 'Procesar',
        'descripcion': 'Buscaremos tickets en tu carpeta para extraer folios y datos fiscales.',
        'start_url': reverse('procesar_drive_facturacion'),
        'redirect_url': reverse('revisar_facturas_pendientes'),
    })


@require_POST
@login_required
def eliminar_factura_pendiente(request, ticket_id):
    """Elimina un ticket pendiente de facturación."""
    ticket = get_object_or_404(Factura, id=ticket_id, propietario=request.user, estado='pendiente')
    ticket.delete()
    messages.success(request, "Factura pendiente eliminada correctamente.")
    return redirect('revisar_facturas_pendientes')


@require_POST
@login_required
def eliminar_todas_facturas_pendientes(request):
    """Elimina todos los tickets pendientes de facturación de un jalón."""
    count, _ = Factura.objects.filter(propietario=request.user, estado='pendiente').delete()
    if count:
        messages.success(request, f"Se han eliminado {count} facturas pendientes correctamente.")
    else:
        messages.info(request, "No hay facturas pendientes para eliminar.")
    return redirect('revisar_facturas_pendientes')


@require_POST
@login_required
def marcar_ticket_facturado(request, ticket_id):
    """Marca un ticket pendiente como 'facturado' (mueve de pendientes al historial)."""
    factura_obj = get_object_or_404(Factura, id=ticket_id, propietario=request.user)
    factura_obj.estado = 'facturado'
    factura_obj.save()
    messages.success(request, "Factura archivada en el historial.")
    return redirect('revisar_facturas_pendientes')


@require_POST
@login_required
def actualizar_json_factura(request, ticket_id):
    """Actualiza el JSON de datos extraídos de un ticket pendiente (cuando el usuario edita un campo)."""
    denegado = _denegar_si_no_pro_json(request.user)
    if denegado is not None:
        return denegado
    factura_obj = get_object_or_404(Factura, id=ticket_id, propietario=request.user, estado='pendiente')
    try:
        nuevo_json = json.loads(request.body).get('datos_facturacion')
    except (json.JSONDecodeError, AttributeError):
        return JsonResponse({'status': 'error', 'message': 'JSON inválido'}, status=400)
    if not isinstance(nuevo_json, dict):
        return JsonResponse({'status': 'error', 'message': 'datos_facturacion debe ser un objeto JSON'}, status=400)
    factura_obj.datos_facturacion = nuevo_json
    factura_obj.save()
    return JsonResponse({'status': 'success'})


@login_required
def editar_factura_registro(request, factura_id):
    """Vista para editar una factura guardada."""
    factura = get_object_or_404(Factura, id=factura_id, propietario=request.user)

    if request.method == 'POST':
        tienda_limpia = limpiar_nombre_tienda(request.POST.get('tienda', factura.tienda))
        estado_nuevo = request.POST.get('estado', factura.estado)
        estados_validos = {clave for clave, _ in Factura.ESTADOS}
        if tienda_limpia:
            factura.tienda = tienda_limpia
        if estado_nuevo in estados_validos:
            factura.estado = estado_nuevo
        try:
            factura.total = Decimal(str(request.POST.get('total', factura.total)))
            factura.save()
            messages.success(request, "Factura actualizada correctamente.")
            return redirect('facturacion')
        except (InvalidOperation, ValueError):
            messages.error(request, "El monto total ingresado no es válido.")

    return render(request, 'editar_factura.html', {'factura': factura})


@login_required
@require_POST
def eliminar_factura_registro(request, factura_id):
    get_object_or_404(Factura, id=factura_id, propietario=request.user).delete()
    messages.success(request, "Factura eliminada correctamente.")
    return redirect('facturacion')


@require_POST
@login_required
def guardar_configuracion_tienda(request):
    """Guarda qué campos son requeridos para una tienda, aislados en la cuenta del usuario actual."""
    denegado = _denegar_si_no_pro_json(request.user)
    if denegado is not None:
        return denegado
    try:
        data = json.loads(request.body)
        nombre_tienda = limpiar_nombre_tienda(data.get('tienda', ''))
        if not nombre_tienda:
            return JsonResponse({'status': 'error', 'message': 'El nombre de la tienda es obligatorio'}, status=400)
        campos = limpiar_campos_requeridos(data.get('campos_seleccionados', []))
        url_portal = validar_url_portal(data.get('url_portal', ''))

        _, created = TiendaFacturacion.objects.update_or_create(
            propietario=request.user,
            tienda=nombre_tienda,
            defaults={
                'campos_requeridos': campos,
                'url_portal': url_portal,
                'configuracion_finalizada': True,
            },
        )
        accion = "creada" if created else "actualizada"
        return JsonResponse({'status': 'success', 'message': f'Configuración de {nombre_tienda} {accion} correctamente.'})
    except ValueError as ve:
        return JsonResponse({'status': 'error', 'message': str(ve)}, status=400)
    except Exception:
        logger.exception("Error guardando configuración de tienda para usuario %s", request.user.id)
        return JsonResponse({'status': 'error', 'message': 'Ocurrió un error inesperado al guardar la configuración'}, status=500)


def _tienda_y_campo(request):
    data = json.loads(request.body)
    return limpiar_nombre_tienda(data.get('tienda')), limpiar_nombre_campo(data.get('campo'))


def _obtener_o_clonar_config_usuario(user, nombre_tienda: str) -> TiendaFacturacion:
    config = TiendaFacturacion.objects.filter(propietario=user, tienda=nombre_tienda).first()
    if config is not None:
        return config
    plantilla = TiendaFacturacion.objects.filter(propietario__isnull=True, tienda=nombre_tienda).first()
    campos_base = list(plantilla.campos_requeridos) if (plantilla and isinstance(plantilla.campos_requeridos, list)) else []
    url_base = plantilla.url_portal if plantilla else ''
    return TiendaFacturacion.objects.create(
        propietario=user,
        tienda=nombre_tienda,
        campos_requeridos=campos_base,
        url_portal=url_base,
        configuracion_finalizada=False,
    )


@require_POST
@login_required
def agregar_campo_tienda(request):
    denegado = _denegar_si_no_pro_json(request.user)
    if denegado is not None:
        return denegado
    try:
        nombre_tienda, nuevo_campo = _tienda_y_campo(request)
        if not nombre_tienda or not nuevo_campo:
            return JsonResponse({'success': False, 'error': 'Faltan datos válidos'}, status=400)

        config = _obtener_o_clonar_config_usuario(request.user, nombre_tienda)
        if not isinstance(config.campos_requeridos, list):
            config.campos_requeridos = []
        if len(config.campos_requeridos) >= MAX_CAMPOS_TIENDA:
            return JsonResponse({'success': False, 'error': 'Se alcanzó el límite de campos por tienda'}, status=400)
        if nuevo_campo in config.campos_requeridos:
            return JsonResponse({'success': True, 'mensaje': 'El campo ya existía'})
        config.campos_requeridos.append(nuevo_campo)
        config.save()
        return JsonResponse({'success': True, 'mensaje': f'Campo "{nuevo_campo}" agregado correctamente'})
    except Exception:
        logger.exception("Error agregando campo de tienda para usuario %s", request.user.id)
        return JsonResponse({'success': False, 'error': 'Ocurrió un error inesperado al agregar el campo'}, status=500)


@require_POST
@login_required
def eliminar_campo_tienda(request):
    denegado = _denegar_si_no_pro_json(request.user)
    if denegado is not None:
        return denegado
    try:
        nombre_tienda, campo = _tienda_y_campo(request)
        if not nombre_tienda or not campo:
            return JsonResponse({'success': False, 'error': 'Faltan datos válidos'}, status=400)

        config = TiendaFacturacion.objects.filter(propietario=request.user, tienda=nombre_tienda).first()
        if config is None:
            plantilla = TiendaFacturacion.objects.filter(propietario__isnull=True, tienda=nombre_tienda).first()
            if plantilla is None:
                return JsonResponse({'success': False, 'error': 'Tienda no encontrada'}, status=404)
            config = _obtener_o_clonar_config_usuario(request.user, nombre_tienda)

        if campo not in (config.campos_requeridos or []):
            return JsonResponse({'success': True, 'mensaje': 'El campo no estaba en la configuración'})
        config.campos_requeridos.remove(campo)
        config.save()
        return JsonResponse({'success': True, 'mensaje': f'Campo "{campo}" eliminado correctamente'})
    except Exception:
        logger.exception("Error eliminando campo de tienda para usuario %s", request.user.id)
        return JsonResponse({'success': False, 'error': 'Ocurrió un error inesperado al eliminar el campo'}, status=500)


@require_POST
@login_required
def confirmar_datos_factura(request):
    """Guarda/actualiza los datos confirmados de un ticket en la tabla Factura y la marca como facturada."""
    denegado = _denegar_si_no_pro_json(request.user)
    if denegado is not None:
        return denegado
    try:
        data = json.loads(request.body)
        archivo_id = data.get('archivo_id')
        datos_fact = data.get('datos_facturacion', {})
        if not isinstance(datos_fact, dict):
            return JsonResponse({'status': 'error', 'message': 'datos_facturacion inválido'}, status=400)
        defaults = {
            'tienda': limpiar_nombre_tienda(data.get('tienda', 'DESCONOCIDO')) or 'DESCONOCIDO',
            'total': Decimal(str(data.get('total', 0))),
            'fecha_emision': parse_date_safely(data.get('fecha')),
            'datos_facturacion': datos_fact,
            'estado': 'facturado',
        }
        if archivo_id:
            Factura.objects.update_or_create(propietario=request.user, archivo_drive_id=str(archivo_id)[:255], defaults=defaults)
        else:
            Factura.objects.create(propietario=request.user, archivo_drive_id=None, **defaults)
        return JsonResponse({'status': 'success', 'message': 'Factura guardada y lista para procesar.'})
    except (InvalidOperation, ValueError):
        return JsonResponse({'status': 'error', 'message': 'Monto o formato de datos inválido.'}, status=400)
    except Exception:
        logger.exception("Error confirmando datos de factura para usuario %s", request.user.id)
        return JsonResponse({'status': 'error', 'message': 'Ocurrió un error inesperado al guardar la factura.'}, status=500)
