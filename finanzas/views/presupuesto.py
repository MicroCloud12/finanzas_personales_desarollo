import calendar
import json
import logging
import re
import unicodedata
from datetime import date, timedelta

from django.utils import timezone
from django.contrib import messages
from django.http import JsonResponse
from django.urls import reverse
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect, get_object_or_404
from django.views.decorators.http import require_POST

from ..forms import PresupuestoForm
from ..services import GoogleDriveService, get_gemini_service
from ..tasks import process_drive_utility_bills, carpeta_recibos
from ..models import Presupuesto, HistorialReciboServicio, registro_transacciones, proximo_dia_del_mes
from ..services.prediccion import (Recibo, Prediccion, cadencia_dias, proxima_fecha, estimar_monto,  # noqa: F401
                                   estimar_estacional_servicio, proximo_pago, prediccion_variable, mes_siguiente,
                                   nombre_mes, dia_del_mes, DIAS_PARA_PAGAR)

logger = logging.getLogger(__name__)
DIAS_QUINCENA = (13, 28)   # días en que cae la nómina; el plan de apartado va de una nómina a la siguiente
DIAS_POR_QUINCENA = 15


def _vence(recibo):
    """Fecha límite de pago del recibo: la que leyó la IA o, si no venía, emisión + DIAS_PARA_PAGAR."""
    texto = (recibo.datos_json or {}).get('fecha_limite_pago')
    try:
        if texto:
            return date.fromisoformat(str(texto)[:10])
    except ValueError:
        pass
    return recibo.fecha_emision + timedelta(days=DIAS_PARA_PAGAR) if recibo.fecha_emision else None


def recibos_de(presupuesto):
    """Historial de recibos procesados como `Recibo`s, ordenados cronológicamente."""
    recibos = [Recibo(h.fecha_emision, _vence(h), float(h.monto_total))
               for h in presupuesto.historial_recibos.order_by('id')]
    return sorted(recibos, key=lambda r: r.emision or (r.vence - timedelta(days=DIAS_PARA_PAGAR) if r.vence else date.min))


def _plano(texto):
    """minúsculas y sin acentos, para comparar nombres ('Teléfono' == 'telefono')."""
    return unicodedata.normalize('NFKD', texto or '').encode('ascii', 'ignore').decode().lower()


def recibos_del_libro(presupuesto, hoy):
    """Respaldo cuando no hay recibos procesados: los gastos de los últimos 13 meses cuya descripción o
    categoría mencionen el concepto como palabra completa ('gas' agarra 'GAS', no 'GASOLINA')."""
    nombre = _plano(presupuesto.categoria).strip()
    if not nombre:
        return []
    patron = re.compile(r'\b' + re.escape(nombre) + r'\b')
    movimientos = (registro_transacciones.objects
                   .filter(propietario=presupuesto.propietario, tipo='GASTO',
                           fecha__gte=hoy - timedelta(days=400), fecha__lte=hoy)
                   .order_by('fecha', 'id'))
    return [Recibo(m.fecha, m.fecha, float(m.monto)) for m in movimientos
            if patron.search(_plano(m.descripcion)) or patron.search(_plano(m.categoria))]


def proximo_recibo(historial, categoria, hoy):
    """(fecha, monto, días entre recibos, ya_facturado) del siguiente pago según los recibos (modelos
    HistorialReciboServicio, del más viejo al más nuevo). Ver `proximo_pago` en services/prediccion."""
    recibos = [Recibo(h.fecha_emision, _vence(h), float(h.monto_total)) for h in historial]
    pago, paso = proximo_pago(recibos, categoria, hoy)
    if pago is None:
        return None, estimar_monto([r.monto for r in recibos]), paso, False
    return pago.fecha, pago.monto, paso, pago.exacto


def _ultima_fecha_recibo(recibos):
    fechas = [r.emision or (r.vence - timedelta(days=DIAS_PARA_PAGAR) if r.vence else None) for r in recibos]
    fechas = [f for f in fechas if f]
    return max(fechas) if fechas else None


def _prediccion_ia_vigente(presupuesto, recibos, categoria, hoy):
    """Si el usuario ya generó un pronóstico con IA posterior al último recibo y aún vigente, devuelve
    (fecha, monto, paso_dias). Cuando llega un recibo nuevo en esa fecha o vence, deja de ser vigente."""
    fecha = presupuesto.fecha_proximo_recibo
    monto = float(presupuesto.monto_presupuestado or 0)
    if not fecha or fecha < hoy or monto <= 0:
        return None
    ultima = _ultima_fecha_recibo(recibos)
    if ultima and fecha <= ultima + timedelta(days=5):
        return None
    fechas_hist = sorted(
        f for f in (r.emision or (r.vence - timedelta(days=DIAS_PARA_PAGAR) if r.vence else None) for r in recibos) if f
    )
    if ultima and 14 <= (fecha - ultima).days <= 95:
        paso = (fecha - ultima).days
    elif len(fechas_hist) >= 2:
        paso = cadencia_dias(fechas_hist, categoria)
    else:
        paso = cadencia_dias([], categoria)
    return fecha, round(monto, 2), paso


def prediccion_mes(presupuesto, hoy, anio, mes):
    """Lo que toca pagar de este concepto en el mes (anio, mes).

    Monto fijo: su monto el día de pago. Pago único: solo si es ese mes. Recibo variable: el pronóstico IA
    vigente si ya se generó; si no, la estimación automática por recibos, movimientos o lo capturado a mano.
    """
    monto = float(presupuesto.monto_presupuestado or 0)
    if not presupuesto.es_recurrente and presupuesto.mes and presupuesto.anio:
        if (presupuesto.anio, presupuesto.mes) != (anio, mes):
            return Prediccion(0.0, None, False, 'no_toca', 'no toca')
        return Prediccion(monto, dia_del_mes(anio, mes, presupuesto.dia_pago), True, 'unico', 'pago único')
    if presupuesto.usa_monto_fijo:
        fecha = dia_del_mes(anio, mes, presupuesto.dia_pago) if presupuesto.dia_pago else None
        return Prediccion(monto, fecha, True, 'fijo', 'monto fijo')
    categoria = presupuesto.categoria.lower().strip()
    recibos = recibos_de(presupuesto)
    movimientos = [] if recibos else recibos_del_libro(presupuesto, hoy)
    base_hist = recibos or movimientos
    vigente = _prediccion_ia_vigente(presupuesto, base_hist, categoria, hoy)
    if vigente is not None:
        f_ia, m_ia, _ = vigente
        fuente = 'ia' if base_hist else 'capturado'
        nota = 'pronóstico IA' if base_hist else 'lo que capturaste'
        return Prediccion(m_ia, f_ia, False, fuente, nota)
    if recibos:
        return prediccion_variable(recibos, categoria, anio, mes, hoy)
    if movimientos:
        return prediccion_variable(movimientos, categoria, anio, mes, hoy, fuente='movimientos')
    return Prediccion(0.0, None, False, 'sin_datos', 'sin datos: procesa recibos')


def proxima_quincena(hoy, dias=DIAS_QUINCENA):
    """Primer día de nómina estrictamente posterior a hoy."""
    return min(f for f in (proximo_dia_del_mes(d, hoy=hoy + timedelta(days=1)) for d in dias) if f)


def estimacion(presupuesto, hoy):
    """(próximo pago, monto pronosticado, días entre pagos, ya_facturado) de un concepto.

    Monto fijo: ese monto cada mes. Recibo variable: el pronóstico IA vigente si existe; si no, la
    proyección automática a partir de recibos, movimientos o lo capturado.
    """
    monto = float(presupuesto.monto_presupuestado or 0)
    if not presupuesto.es_recurrente and presupuesto.mes and presupuesto.anio:   # un solo pago en ese mes
        ultimo = calendar.monthrange(presupuesto.anio, presupuesto.mes)[1]
        fecha = date(presupuesto.anio, presupuesto.mes, min(presupuesto.dia_pago or ultimo, ultimo))
        return (fecha if fecha >= hoy else None), monto, 30, False
    if presupuesto.usa_monto_fijo:
        fecha = proximo_dia_del_mes(presupuesto.dia_pago, hoy=hoy) if presupuesto.dia_pago else None
        return fecha, monto, 30, False
    categoria = presupuesto.categoria.lower().strip()
    recibos = recibos_de(presupuesto) or recibos_del_libro(presupuesto, hoy)
    vigente = _prediccion_ia_vigente(presupuesto, recibos, categoria, hoy)
    if vigente is not None:
        f_ia, m_ia, paso_ia = vigente
        return f_ia, m_ia, paso_ia, False
    if recibos:
        pago, paso = proximo_pago(recibos, categoria, hoy)
        if pago is not None:
            return pago.fecha, pago.monto, paso, pago.exacto
        return None, estimar_monto([r.monto for r in recibos]), paso, False
    fecha = presupuesto.fecha_proximo_recibo
    return (fecha if fecha and fecha >= hoy else None), monto, cadencia_dias([], categoria), False


def plan_quincenal(presupuestos, hoy):
    """Cuánto apartar cada quincena para llegar a cada pago, y qué vence antes de la próxima nómina.

    `estimado` y `proximo_mes.monto` son el precio real del servicio; en un gasto compartido lo que se
    aparta, lo que vence y los totales usan solo la parte propia (`mi_parte`, `mi_parte_mes`).
    """
    nomina = proxima_quincena(hoy)
    anio, mes = mes_siguiente(hoy)
    filas, total, antes, total_mes = [], 0.0, 0.0, 0.0
    for p in presupuestos:
        fecha, monto, paso, facturado = estimacion(p, hoy)
        proximo_mes = prediccion_mes(p, hoy, anio, mes)
        mi_parte = p.mi_parte(monto)
        mi_parte_mes = p.mi_parte(proximo_mes.monto)
        total_mes += mi_parte_mes
        if p.es_recurrente:
            por_quincena = round(mi_parte * DIAS_POR_QUINCENA / max(paso, 1), 2)
        else:  # un solo pago: lo que falte repartido en las quincenas que quedan
            quincenas = max(1, ((fecha - hoy).days // DIAS_POR_QUINCENA) + 1) if fecha else 1
            por_quincena = round(mi_parte / quincenas, 2)
        vence_antes = bool(fecha and fecha < nomina)
        filas.append({'p': p, 'proximo': fecha, 'estimado': monto, 'mi_parte': mi_parte, 'cada_dias': paso,
                      'facturado': facturado, 'por_quincena': por_quincena, 'vence_antes': vence_antes,
                      'proximo_mes': proximo_mes, 'mi_parte_mes': mi_parte_mes})
        total += por_quincena
        if vence_antes:
            antes += mi_parte
    return {'filas': filas, 'total_quincena': round(total, 2), 'proxima_nomina': nomina,
            'vence_antes': round(antes, 2), 'n_vencen': sum(1 for f in filas if f['vence_antes']),
            'mes_siguiente': nombre_mes(mes), 'total_proximo_mes': round(total_mes, 2),
            'n_sin_datos': sum(1 for f in filas if f['proximo_mes'].fuente == 'sin_datos'),
            'n_compartidos': sum(1 for f in filas if f['p'].es_compartido)}


@login_required
def presupuesto_view(request):
    presupuestos = Presupuesto.objects.filter(propietario=request.user).order_by('-monto_presupuestado')
    plan = plan_quincenal(presupuestos, timezone.localdate())
    return render(request, 'presupuesto.html', {'presupuestos': presupuestos, 'hoy': timezone.localdate(), **plan})

@login_required
def crear_presupuesto(request):
    form = PresupuestoForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        presupuesto = form.save(commit=False)
        presupuesto.propietario = request.user
        presupuesto.save()
        messages.success(request, 'Concepto de presupuesto guardado exitosamente.')
        return redirect('presupuesto')
    return render(request, 'form_presupuesto.html', {
        'form': form, 'titulo': 'Añadir Nuevo Concepto', 'boton': 'Guardar Concepto', 'cancel_url': reverse('presupuesto')})

@login_required
def editar_presupuesto(request, presupuesto_id):
    presupuesto = get_object_or_404(Presupuesto, id=presupuesto_id, propietario=request.user)
    form = PresupuestoForm(request.POST or None, instance=presupuesto)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Concepto de presupuesto actualizado exitosamente.')
        return redirect('presupuesto')
    return render(request, 'form_presupuesto.html', {
        'form': form, 'titulo': 'Editar Concepto', 'boton': 'Guardar Cambios', 'cancel_url': reverse('presupuesto')})

@require_POST
@login_required
def eliminar_presupuesto(request, presupuesto_id):
    """Borra el concepto y su historial de recibos (se confirma en la lista)."""
    presupuesto = get_object_or_404(Presupuesto, id=presupuesto_id, propietario=request.user)
    presupuesto.delete()
    messages.success(request, f"El concepto '{presupuesto.categoria}' se eliminó.")
    return redirect('presupuesto')

def _es_ajax(request):
    return request.headers.get('x-requested-with') == 'XMLHttpRequest'

def _aviso(request, mensaje, status, nivel=messages.warning):
    """Error como JSON para fetch() o como mensaje + redirect para navegación normal."""
    if _es_ajax(request):
        return JsonResponse({'error': mensaje}, status=status)
    nivel(request, mensaje)
    return redirect('presupuesto')

@login_required
def buscar_recibos_presupuesto(request, presupuesto_id):
    presupuesto = get_object_or_404(Presupuesto, id=presupuesto_id, propietario=request.user)
    categoria_lower = presupuesto.categoria.lower().strip()
    if presupuesto.usa_monto_fijo:
        return _aviso(request, f'{presupuesto.categoria} es de monto fijo; los recibos son para los conceptos variables.', 400)

    try:
        archivos = carpeta_recibos(GoogleDriveService(request.user), categoria_lower)
    except ValueError as e:  # falta la carpeta 'Recibos' o la subcarpeta
        return _aviso(request, str(e), 404)
    except Exception as e:
        return _aviso(request, f"Error al acceder a Google Drive: {e}. Recuerda vincular tu cuenta.", 500, messages.error)

    if _es_ajax(request):
        return JsonResponse({'cantidad': len(archivos)})
    messages.success(request, f"Se encontró la carpeta '{categoria_lower}' en Drive con {len(archivos)} archivo(s). ¡Listo para el siguiente paso!")
    return redirect('presupuesto')

@login_required
def procesar_recibos_anteriores_presupuesto(request, presupuesto_id):
    if not _es_ajax(request):
        return JsonResponse({'error': 'Método no permitido'}, status=405)

    presupuesto = get_object_or_404(Presupuesto, id=presupuesto_id, propietario=request.user)
    categoria_lower = presupuesto.categoria.lower().strip()
    if presupuesto.usa_monto_fijo:
        return JsonResponse({'error': f'{presupuesto.categoria} es de monto fijo; los recibos son para los conceptos variables.'}, status=400)

    try:
        task = process_drive_utility_bills.delay(request.user.id, presupuesto.id, categoria_lower)
        return JsonResponse({
            'success': True,
            'task_id': task.id,
            'mensaje': 'Tus recibos se están procesando en segundo plano. Los resultados aparecerán pronto.'
        })
    except Exception as e:
        logger.exception("Error al encolar process_drive_utility_bills")
        return JsonResponse({'error': f'Ocurrió un error al encolar la tarea: {str(e)}'}, status=500)

def _contexto_historial_ia(presupuesto, recibos, fuente, hoy, anio, mes, siguiente, paso):
    if fuente == 'recibos':
        filas = sorted(
            presupuesto.historial_recibos.order_by('id'),
            key=lambda h: h.fecha_emision or (_vence(h) - timedelta(days=DIAS_PARA_PAGAR) if _vence(h) else date.min),
        )
        items = [
            {
                "fecha_emision": h.fecha_emision.strftime('%Y-%m-%d') if h.fecha_emision else None,
                "fecha_limite_pago": (h.datos_json or {}).get("fecha_limite_pago"),
                "periodo_facturado": (h.datos_json or {}).get("periodo_facturado") or "No especificado",
                "consumo": (h.datos_json or {}).get("consumo") or "No especificado",
                "monto_total": float(h.monto_total),
            }
            for h in filas
        ]
    else:
        items = [
            {"fecha_pago": r.emision.strftime('%Y-%m-%d') if r.emision else None, "monto_total": r.monto}
            for r in recibos
        ]
    return json.dumps({
        "servicio": presupuesto.categoria,
        "fecha_actual": hoy.strftime('%Y-%m-%d'),
        "proximo_mes_calendario": f"{nombre_mes(mes)} {anio}",
        "fecha_sugerida_proximo_recibo": siguiente.fecha.strftime('%Y-%m-%d'),
        "cadencia_aproximada_dias": paso,
        "fuente_historial": fuente,
        "historial": items,
    }, ensure_ascii=False)


def _fecha_predicha_valida(texto_fecha, hoy, ultima_fecha, respaldo):
    if texto_fecha:
        try:
            f = date.fromisoformat(str(texto_fecha).strip()[:10])
            if f > hoy and (ultima_fecha is None or f > ultima_fecha + timedelta(days=5)):
                return f
        except ValueError:
            pass
    return respaldo


@login_required
def predecir_recibo_presupuesto(request, presupuesto_id):
    """Botón "Predecir recibo del próximo mes": usa Gemini IA considerando consumo histórico,
    periodo facturado y estacionalidad climática (ej. invierno vs verano), sin bloquear por días faltantes."""
    if not _es_ajax(request):
        return JsonResponse({'error': 'Método no permitido'}, status=405)

    presupuesto = get_object_or_404(Presupuesto, id=presupuesto_id, propietario=request.user)
    categoria_lower = presupuesto.categoria.lower().strip()
    if presupuesto.usa_monto_fijo:
        return JsonResponse({'error': f'{presupuesto.categoria} es de monto fijo; no hay nada que predecir.'}, status=400)

    try:
        hoy = timezone.localdate()
        anio, mes = mes_siguiente(hoy)
        recibos, fuente = recibos_de(presupuesto), 'recibos'
        if not recibos:
            recibos, fuente = recibos_del_libro(presupuesto, hoy), 'movimientos'
        if not recibos:
            return JsonResponse({'error': f'No tengo con qué predecir {presupuesto.categoria}: procesa sus recibos de Drive '
                                          f'(botón verde) o registra algún pago con "{presupuesto.categoria}" en la descripción.'},
                                status=400)

        siguiente, paso = proximo_pago(recibos, categoria_lower, hoy)
        if siguiente is None:
            return JsonResponse({'error': 'Los recibos no traen fecha de emisión; no puedo proyectar.'}, status=400)

        contexto = _contexto_historial_ia(presupuesto, recibos, fuente, hoy, anio, mes, siguiente, paso)
        respuesta_ia = get_gemini_service().extract_from_text("prediccion_servicio", "", contexto)
        if isinstance(respuesta_ia, list):
            respuesta_ia = respuesta_ia[0] if respuesta_ia else {}

        ultima = _ultima_fecha_recibo(recibos)
        consumo_est = ""
        fuente_resultado = 'ia'

        if respuesta_ia.get("error"):
            logger.warning("IA no disponible al predecir recibo (%s); usando estimación estacional.", respuesta_ia.get("error"))
            monto_ia, razonamiento = estimar_estacional_servicio(recibos, categoria_lower, siguiente.fecha)
            fecha_ia = siguiente.fecha
            fuente_resultado = 'estacional'
        else:
            try:
                monto_ia = round(float(respuesta_ia.get("monto_predicho") or 0), 2)
            except (TypeError, ValueError):
                monto_ia = 0.0
            if monto_ia <= 0:
                monto_ia, _ = estimar_estacional_servicio(recibos, categoria_lower, siguiente.fecha)
            fecha_ia = _fecha_predicha_valida(respuesta_ia.get("fecha_predicha"), hoy, ultima, siguiente.fecha)
            razonamiento = (respuesta_ia.get("razonamiento") or "").strip()
            consumo_est = (respuesta_ia.get("consumo_estimado") or "").strip()

        presupuesto.monto_presupuestado = monto_ia
        presupuesto.fecha_proximo_recibo = fecha_ia
        presupuesto.save(update_fields=['monto_presupuestado', 'fecha_proximo_recibo'])

        nombre = nombre_mes(mes)
        detalle_consumo = f" ({consumo_est})" if consumo_est and consumo_est.upper() != 'N/A' else ""
        mi_parte = presupuesto.mi_parte(monto_ia)
        detalle_parte = f" Tu parte: ${mi_parte:,.2f} (entre {presupuesto.personas})." if presupuesto.es_compartido else ""
        encabezado = (f"{presupuesto.categoria}: ${monto_ia:,.2f}{detalle_consumo} estimado para el "
                      f"{fecha_ia:%d/%m/%Y}.{detalle_parte}")
        mensaje = f"{encabezado} {razonamiento}".strip() if razonamiento else encabezado
        messages.success(request, mensaje)

        return JsonResponse({
            'success': True,
            'mes': nombre,
            'monto_predicho': monto_ia,
            'mi_parte': mi_parte,
            'fecha_predicha': fecha_ia.strftime('%Y-%m-%d'),
            'consumo_estimado': consumo_est,
            'razonamiento': razonamiento,
            'exacto': False,
            'fuente': fuente_resultado,
            'siguiente_pago': {'monto': monto_ia, 'fecha': fecha_ia.strftime('%Y-%m-%d')},
            'mensaje': mensaje,
        })

    except Exception as e:
        logger.exception("Error al predecir recibo")
        return JsonResponse({'error': f'Ocurrió un error al predecir: {str(e)}'}, status=500)

@login_required
def revisar_historicos(request):
    """
    Vista para revisar el historial de recibos procesados (luz, agua, gas).
    """
    
    historicos = HistorialReciboServicio.objects.filter(
        propietario=request.user
    ).select_related('presupuesto').order_by('-fecha_emision', '-id')
    
    return render(request, 'revisar_historicos.html', {
        'historicos': historicos
    })
