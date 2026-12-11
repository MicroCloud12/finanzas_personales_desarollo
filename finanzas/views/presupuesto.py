import calendar
import json
import logging
import re
import unicodedata
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone
from django.contrib import messages
from django.http import JsonResponse
from django.urls import reverse
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect, get_object_or_404
from django.views.decorators.http import require_POST

from ..forms import PresupuestoForm
from ..services import GoogleDriveService, get_gemini_service
from ..tasks import carpeta_recibos, process_drive_utility_bills, registrar_dueno_tarea
from ..models import (ApartadoPresupuesto, Presupuesto, HistorialReciboServicio, registro_transacciones,
                      proximo_dia_del_mes)
from ..services.prediccion import (Recibo, Prediccion, cadencia_dias, proxima_fecha, estimar_monto,  # noqa: F401
                                   estimar_estacional_servicio, proximo_pago, prediccion_variable, mes_siguiente,
                                   nombre_mes, dia_del_mes, DIAS_PARA_PAGAR)

logger = logging.getLogger(__name__)
DIAS_QUINCENA = (13, 28)   # días en que cae la nómina; el plan de apartado va de una nómina a la siguiente
DIAS_POR_QUINCENA = 15
DIAS_MARGEN_NOMINA = 7     # una nómina que llegó hasta 7 días antes de su día (el 8 cuando toca el 13) es esa quincena
DIAS_BUSCAR_NOMINA = 45    # una nómina más vieja que esto ya no dice nada de la quincena actual
DIAS_LIBRO = 120           # ventana del libro (4 meses) para ligar transferencias y pagos con los conceptos
CENTAVO = Decimal('0.01')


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


_NOMINA = re.compile(r'\bnomina\b')


def ultima_nomina(usuario, hoy):
    """Fecha del último ingreso del libro que diga NÓMINA (descripción o categoría) en los últimos 45 días."""
    ingresos = (registro_transacciones.objects
                .filter(propietario=usuario, tipo='INGRESO', fecha__gte=hoy - timedelta(days=DIAS_BUSCAR_NOMINA),
                        fecha__lte=hoy)
                .order_by('-fecha', '-id'))
    for m in ingresos:
        if _NOMINA.search(_plano(m.descripcion)) or _NOMINA.search(_plano(m.categoria)):
            return m.fecha
    return None


def proxima_quincena(hoy, dias=DIAS_QUINCENA, ultima=None):
    """Primer día de nómina estrictamente posterior a hoy. Si la última nómina ya llegó (aunque haya caído unos
    días antes de su día, como el 8 cuando toca el 13), la siguiente se cuenta a partir de ella."""
    desde = max(hoy, ultima + timedelta(days=DIAS_MARGEN_NOMINA)) if ultima else hoy
    return min(f for f in (proximo_dia_del_mes(d, hoy=desde + timedelta(days=1)) for d in dias) if f)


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


# Apartados: lo que el usuario va juntando para el siguiente pago de cada concepto, contra su Estimado (el
# pronóstico IA o el monto fijo: su presupuesto). Semáforo de la media dona: etiqueta y clases de Tailwind.
ESTADOS_FONDO = {
    'apartando': ('apartando', 'bg-indigo-50 text-indigo-700'),
    'casi': ('casi completo', 'bg-amber-50 text-amber-700'),
    'listo': ('listo para pagar', 'bg-emerald-50 text-emerald-700'),
    'sin_monto': ('sin monto', 'bg-gray-100 text-gray-500'),
}
COLOR_ANILLO = {'casi': 'text-amber-500', 'listo': 'text-emerald-500'}


def apartados_pendientes(usuario):
    """Apartados sin aplicar del usuario, por id de concepto (el monto va cifrado: se suma en Python)."""
    por_concepto = {}
    for a in (ApartadoPresupuesto.objects.filter(propietario=usuario, aplicado=False)
              .select_related('movimiento').order_by('fecha', 'id')):
        por_concepto.setdefault(a.presupuesto_id, []).append(a)
    return por_concepto


# Liga con el libro de movimientos: una transferencia que diga el nombre del concepto ("APARTADO RENTA") cuenta
# sola como apartado, y un gasto con ese nombre vacía lo apartado como "Ya lo pagué" y queda de último real.
def _patron(nombre):
    nombre = _plano(nombre).strip()
    return re.compile(r'\b' + re.escape(nombre) + r'\b') if nombre else None


def _menciona(patron, movimiento):
    return bool(patron.search(_plano(movimiento.descripcion)) or patron.search(_plano(movimiento.categoria)))


def _aplicar_pago(presupuesto, gasto):
    """Un gasto del libro con el nombre del concepto: lo apartado hasta esa fecha queda usado (como "Ya lo pagué"),
    el sobrante se queda apartado y lo pagado es el último real. En un gasto compartido, si lo pagado es al menos
    1.5 veces mi parte se toma como el precio completo; si no, como mi parte. Si el concepto tiene recibos
    procesados, el último real lo siguen diciendo los recibos."""
    pendientes = list(presupuesto.apartados.filter(aplicado=False, fecha__lte=gasto.fecha).order_by('fecha', 'id'))
    pagado = gasto.monto.quantize(CENTAVO, rounding=ROUND_HALF_UP)
    n = presupuesto.personas or 1
    referencia = presupuesto.mi_parte(presupuesto.monto_presupuestado or Decimal('0'))
    if referencia <= 0:
        referencia = sum((a.monto for a in pendientes), Decimal('0'))
    if n > 1 and referencia > 0 and pagado >= referencia * Decimal('1.5'):
        precio_real, mi_parte = pagado, (pagado / n).quantize(CENTAVO, rounding=ROUND_HALF_UP)
    else:
        precio_real, mi_parte = pagado * n, pagado
    total = sum((a.monto for a in pendientes), Decimal('0'))
    for a in pendientes:
        a.aplicado, a.fecha_aplicado = True, gasto.fecha
        a.save(update_fields=['aplicado', 'fecha_aplicado'])
    sobra = total - mi_parte
    if sobra > 0:
        ApartadoPresupuesto.objects.create(propietario=presupuesto.propietario, presupuesto=presupuesto,
                                           fecha=gasto.fecha, monto=sobra)
    presupuesto.ultimo_pago = gasto
    campos = ['ultimo_pago']
    if not presupuesto.historial_recibos.exists():
        presupuesto.monto_real = precio_real
        campos.append('monto_real')
    presupuesto.save(update_fields=campos)


def ligar_movimientos(presupuestos, hoy):
    """Recorre el libro de los últimos 4 meses en orden y liga cada movimiento con su concepto una sola vez:
    las transferencias quedan como apartados (ligados por `movimiento`) y los gastos se aplican como pagos
    (`ultimo_pago`). Una transferencia de antes del último pago ya aplicado se crea como usada."""
    presupuestos = list(presupuestos)
    if not presupuestos:
        return
    usuario = presupuestos[0].propietario
    movimientos = list(registro_transacciones.objects
                       .filter(propietario=usuario, tipo__in=('TRANSFERENCIA', 'GASTO'),
                               fecha__gte=hoy - timedelta(days=DIAS_LIBRO), fecha__lte=hoy)
                       .order_by('fecha', 'id'))
    if not movimientos:
        return
    ligados = set(ApartadoPresupuesto.objects.filter(propietario=usuario, movimiento__isnull=False)
                  .values_list('movimiento_id', flat=True))
    with transaction.atomic():
        for p in presupuestos:
            patron = _patron(p.categoria)
            if patron is None:
                continue
            corte = (p.ultimo_pago.fecha, p.ultimo_pago.id) if p.ultimo_pago_id else None
            for m in movimientos:
                if not _menciona(patron, m):
                    continue
                if m.tipo == 'TRANSFERENCIA':
                    if m.id in ligados:
                        continue
                    usado = corte is not None and m.fecha <= corte[0]
                    ApartadoPresupuesto.objects.create(
                        propietario=usuario, presupuesto=p, movimiento=m, fecha=m.fecha,
                        monto=m.monto.quantize(CENTAVO, rounding=ROUND_HALF_UP),
                        aplicado=usado, fecha_aplicado=corte[0] if usado else None)
                    ligados.add(m.id)
                elif corte is None or (m.fecha, m.id) > corte:
                    _aplicar_pago(p, m)
                    corte = (m.fecha, m.id)


def fondo_del_concepto(objetivo, pendientes, por_quincena):
    """Cómo va lo apartado para el siguiente pago contra el objetivo (el Estimado, mi parte): lo apartado, lo que
    falta o sobra, el % de la media dona y el semáforo. `sugerido` es lo de la quincena o lo que falte."""
    apartado = round(sum(float(a.monto) for a in pendientes), 2)
    falta = round(max(objetivo - apartado, 0.0), 2)
    if objetivo <= 0:
        estado = 'sin_monto'
    elif falta < 0.01:
        estado = 'listo'
    elif apartado / objetivo >= 0.85:
        estado = 'casi'
    else:
        estado = 'apartando'
    if estado == 'listo':
        pct = 100
    else:
        pct = int(round(min(apartado / objetivo * 100, 100))) if objetivo > 0 else 0
    etiqueta, clases = ESTADOS_FONDO[estado]
    return {'objetivo': objetivo, 'apartado': apartado, 'falta': falta,
            'sobra': round(max(apartado - objetivo, 0.0), 2) if objetivo > 0 else 0.0,
            'pct': pct, 'estado': estado, 'estado_etiqueta': etiqueta, 'estado_clases': clases,
            'color_anillo': COLOR_ANILLO.get(estado, 'text-indigo-500'), 'apartados': pendientes,
            'sugerido': (min(por_quincena, falta) if por_quincena > 0 else falta) if falta > 0 else 0.0}


def plan_quincenal(presupuestos, hoy):
    """Cuánto apartar cada quincena para llegar a cada pago, qué vence antes de la próxima nómina y cómo va
    lo ya apartado de cada concepto contra su Estimado.

    `estimado` y `proximo_mes.monto` son el precio real del servicio; en un gasto compartido lo que se
    aparta, lo que vence, el objetivo y los totales usan solo la parte propia (`mi_parte`, `mi_parte_mes`).
    """
    presupuestos = list(presupuestos)
    ultima = ultima_nomina(presupuestos[0].propietario, hoy) if presupuestos else None
    nomina = proxima_quincena(hoy, ultima=ultima)
    anio, mes = mes_siguiente(hoy)
    pendientes = apartados_pendientes(presupuestos[0].propietario) if presupuestos else {}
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
                      'proximo_mes': proximo_mes, 'mi_parte_mes': mi_parte_mes,
                      **fondo_del_concepto(mi_parte, pendientes.get(p.id, []), por_quincena)})
        total += por_quincena
        if vence_antes:
            antes += mi_parte
    con_objetivo = [f for f in filas if f['objetivo'] > 0]
    objetivo_total = round(sum(f['objetivo'] for f in con_objetivo), 2)
    apartado_total = round(sum(min(f['apartado'], f['objetivo']) for f in con_objetivo), 2)
    falta_total = round(sum(f['falta'] for f in con_objetivo), 2)
    if not con_objetivo:
        estado_total = 'sin_monto'
    elif falta_total < 0.01:
        estado_total = 'listo'
    elif apartado_total / objetivo_total >= 0.85:
        estado_total = 'casi'
    else:
        estado_total = 'apartando'
    etiqueta_total, clases_total = ESTADOS_FONDO[estado_total]
    return {'filas': filas, 'total_quincena': round(total, 2), 'proxima_nomina': nomina, 'ultima_nomina': ultima,
            'vence_antes': round(antes, 2), 'n_vencen': sum(1 for f in filas if f['vence_antes']),
            'mes_siguiente': nombre_mes(mes), 'total_proximo_mes': round(total_mes, 2),
            'n_sin_datos': sum(1 for f in filas if f['proximo_mes'].fuente == 'sin_datos'),
            'n_compartidos': sum(1 for f in filas if f['p'].es_compartido),
            'objetivo_total': objetivo_total, 'apartado_total': apartado_total, 'falta_total': falta_total,
            'pct_total': 100 if estado_total == 'listo' else (int(round(apartado_total / objetivo_total * 100)) if objetivo_total > 0 else 0),
            'estado_total': estado_total, 'estado_total_etiqueta': etiqueta_total, 'estado_total_clases': clases_total,
            'color_total': COLOR_ANILLO.get(estado_total, 'text-indigo-500'),
            'n_listos': sum(1 for f in con_objetivo if f['estado'] == 'listo'), 'n_objetivos': len(con_objetivo)}


@login_required
def presupuesto_view(request):
    hoy = timezone.localdate()
    presupuestos = list(Presupuesto.objects.filter(propietario=request.user)
                        .select_related('ultimo_pago').order_by('-monto_presupuestado'))
    ligar_movimientos(presupuestos, hoy)
    plan = plan_quincenal(presupuestos, hoy)
    return render(request, 'presupuesto.html', {'presupuestos': presupuestos, 'hoy': hoy, **plan})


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

def _monto_capturado(texto):
    """Decimal a centavos de lo que escribió el usuario ('1,234.50' o '1234,50'); None si no es un monto > 0."""
    texto = (texto or '').strip().replace('$', '').replace(' ', '')
    if texto.count(',') == 1 and '.' not in texto:
        texto = texto.replace(',', '.')
    texto = texto.replace(',', '')
    try:
        monto = Decimal(texto).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return None
    return monto if monto > 0 else None


@require_POST
@login_required
def apartar_presupuesto(request, presupuesto_id):
    """Botón "Apartar": suma dinero al fondo del concepto y dice cuánto falta para su siguiente pago."""
    presupuesto = get_object_or_404(Presupuesto, id=presupuesto_id, propietario=request.user)
    monto = _monto_capturado(request.POST.get('monto'))
    if monto is None:
        messages.warning(request, 'Escribe cuánto apartas (un monto mayor a cero).')
        return redirect('presupuesto')
    hoy = timezone.localdate()
    ApartadoPresupuesto.objects.create(propietario=request.user, presupuesto=presupuesto, fecha=hoy, monto=monto)
    f = plan_quincenal([presupuesto], hoy)['filas'][0]
    if f['estado'] == 'listo':
        detalle = f"ya tienes los ${f['objetivo']:,.2f} para pagarlo" + (f" y te sobran ${f['sobra']:,.2f}." if f['sobra'] else '.')
    elif f['objetivo'] > 0:
        detalle = f"llevas ${f['apartado']:,.2f} de ${f['objetivo']:,.2f}; te faltan ${f['falta']:,.2f}."
    else:
        detalle = f"llevas ${f['apartado']:,.2f} apartados."
    messages.success(request, f"Apartaste ${monto:,.2f} para {presupuesto.categoria}: {detalle}")
    return redirect('presupuesto')


@require_POST
@login_required
def quitar_apartado(request, apartado_id):
    """Quita un apartado capturado a mano que aún no se ha usado (para corregir un monto). Los que vienen de
    una transferencia del libro se quitan borrando o editando el movimiento."""
    apartado = get_object_or_404(ApartadoPresupuesto, id=apartado_id, propietario=request.user, aplicado=False,
                                 movimiento__isnull=True)
    apartado.delete()
    messages.success(request, f"Se quitó el apartado de ${apartado.monto:,.2f} de {apartado.presupuesto.categoria}.")
    return redirect('presupuesto')


@require_POST
@login_required
def pagar_presupuesto(request, presupuesto_id):
    """"Ya lo pagué": lo apartado del concepto queda como usado para empezar a juntar el siguiente pago; si
    había más que el Estimado, el sobrante se queda apartado."""
    presupuesto = get_object_or_404(Presupuesto, id=presupuesto_id, propietario=request.user)
    hoy = timezone.localdate()
    objetivo = Decimal(str(plan_quincenal([presupuesto], hoy)['filas'][0]['objetivo']))
    total = sum((a.monto for a in presupuesto.apartados.filter(aplicado=False)), Decimal('0'))
    sobra = total - objetivo if objetivo > 0 else Decimal('0')
    presupuesto.apartados.filter(aplicado=False).update(aplicado=True, fecha_aplicado=hoy)
    if sobra > 0:
        ApartadoPresupuesto.objects.create(propietario=request.user, presupuesto=presupuesto, fecha=hoy, monto=sobra)
    usado = min(total, objetivo) if objetivo > 0 else total
    messages.success(request, f"{presupuesto.categoria} pagado: usaste ${usado:,.2f} de lo apartado"
                              + (f" y quedan ${sobra:,.2f} para el siguiente." if sobra > 0 else '.'))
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
    except Exception:
        logger.exception("Error accediendo a Google Drive en buscar_recibos_presupuesto para usuario %s", request.user.id)
        return _aviso(request, "No pudimos acceder a tu Google Drive. Verifica que tu cuenta siga vinculada.", 500, messages.error)

    if _es_ajax(request):
        return JsonResponse({'cantidad': len(archivos)})
    messages.success(request, f"Se encontró la carpeta '{categoria_lower}' en Drive con {len(archivos)} archivo(s). ¡Listo para el siguiente paso!")
    return redirect('presupuesto')

@require_POST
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
        registrar_dueno_tarea(task.id, request.user.id, request=request)
        return JsonResponse({
            'success': True,
            'task_id': task.id,
            'mensaje': 'Tus recibos se están procesando en segundo plano. Los resultados aparecerán pronto.'
        })
    except Exception:
        logger.exception("Error al encolar process_drive_utility_bills")
        return JsonResponse({'error': 'Ocurrió un error al iniciar el procesamiento de recibos.'}, status=500)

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


@require_POST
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

    except Exception:
        logger.exception("Error al predecir recibo")
        return JsonResponse({'error': 'Ocurrió un error inesperado al generar el pronóstico.'}, status=500)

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
