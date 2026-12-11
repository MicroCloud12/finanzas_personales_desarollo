"""
"Bancos conectados": vincular un banco a través de un agregador (Belvo en sandbox), ligar sus cuentas a
las del libro mayor y sincronizar movimientos. Es una opción APARTE de "Subir CSV": no toca ese flujo,
solo reutiliza su pantalla de revisión (subir_csv_revisar.html + confirmar_csv) para que lo que trae el
banco se revise y se guarde igual que un archivo.
"""
import logging
from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from ..bancos import ErrorProveedor, ProveedorNoConfigurado, obtener_proveedor
from ..bancos.models import ConexionBancaria
from ..bancos.sincronizacion import fecha_desde, registrar_cuentas, traer_movimientos
from ..categorias import categorias_para
from ..importacion import a_sesion
from ..models import Cuenta, Deuda
from .transacciones import _convertible, _cuentas_desconocidas

logger = logging.getLogger(__name__)

__all__ = ['bancos_conectados', 'conectar_banco', 'mapear_cuentas_banco', 'sincronizar_banco', 'desvincular_banco']


def _conexion(request, conexion_id):
    return get_object_or_404(ConexionBancaria, id=conexion_id, propietario=request.user)


def _fecha(texto):
    try:
        return date.fromisoformat((texto or '').strip())
    except ValueError:
        return None


@login_required
def bancos_conectados(request):
    """Lista de bancos vinculados con sus cuentas, estado y botones de sincronizar / cuentas / desvincular."""
    proveedor = obtener_proveedor()
    conexiones = list(ConexionBancaria.objects.filter(propietario=request.user).prefetch_related('cuentas__cuenta'))
    for c in conexiones:
        c.desde_sugerido = fecha_desde(c)
        c.cuentas_lista = list(c.cuentas.all())
        c.sin_mapear = sum(1 for cv in c.cuentas_lista if not cv.cuenta_id)
    return render(request, 'bancos_conexiones.html', {
        'conexiones': conexiones, 'proveedor': proveedor,
        'configurado': proveedor.configurado, 'es_sandbox': proveedor.es_sandbox, 'hoy': date.today(),
    })


@login_required
def conectar_banco(request):
    """GET: abre el widget del proveedor con un token de corta vida. POST: el widget terminó y nos
    manda el link_id; se guarda la conexión, se traen sus cuentas y se pasa a ligarlas."""
    proveedor = obtener_proveedor()
    if request.method == 'POST':
        link_id = (request.POST.get('link_id') or '').strip()
        institucion = (request.POST.get('institucion') or '').strip()[:100]
        institucion_nombre = (request.POST.get('institucion_nombre') or '').strip()[:100]
        if not link_id:
            messages.error(request, "El banco no devolvió un identificador de conexión; inténtalo de nuevo.")
            return redirect('bancos_conectados')
        try:
            link_id = proveedor.link_desde_widget(link_id, request.user)
        except ErrorProveedor as e:
            messages.error(request, f"No pude completar la vinculación: {e}")
            return redirect('bancos_conectados')
        # Evita que dos usuarios registren el mismo link_id del mismo proveedor
        for existente in ConexionBancaria.objects.filter(proveedor=proveedor.nombre).exclude(propietario=request.user):
            if existente.link_id == link_id:
                logger.warning("Intento de reutilizar link_id ajeno en %s por usuario %s", proveedor.nombre, request.user.id)
                messages.error(request, "Esa conexión bancaria no pertenece a tu cuenta.")
                return redirect('bancos_conectados')
        conexion = ConexionBancaria.objects.create(
            propietario=request.user, proveedor=proveedor.nombre, link_id=link_id[:100],
            institucion=institucion, institucion_nombre=institucion_nombre or _nombre_institucion(proveedor, institucion))
        try:
            cuentas = registrar_cuentas(conexion, proveedor)
        except ErrorProveedor as e:
            conexion.marcar_error(e)
            messages.warning(request, f"El banco quedó vinculado pero no pude traer sus cuentas: {e}")
            return redirect('bancos_conectados')
        messages.success(request, f"{conexion.nombre_banco} vinculado: {len(cuentas)} cuenta{'s' if len(cuentas) != 1 else ''}. "
                                  "Ahora dime a cuál de tus cuentas corresponde cada una.")
        return redirect('mapear_cuentas_banco', conexion.id)

    try:
        token = proveedor.crear_token_widget(request.user)
    except ProveedorNoConfigurado as e:
        messages.error(request, f"{e} Ver la sección 'Conexión bancaria' del README.")
        return redirect('bancos_conectados')
    except ErrorProveedor as e:
        messages.error(request, f"No pude abrir el conector del banco: {e}")
        return redirect('bancos_conectados')
    return render(request, 'bancos_conectar.html', {
        'token': token['access'], 'proveedor': proveedor, 'es_sandbox': proveedor.es_sandbox,
    })


def _nombre_institucion(proveedor, codigo):
    """Nombre para mostrar del banco: lo que diga el proveedor o, si no responde, el código legible."""
    if not codigo:
        return ''
    try:
        for i in proveedor.instituciones():
            if i.id == codigo:
                return i.nombre[:100]
    except ErrorProveedor:
        pass
    return codigo.split('_')[0].replace('-', ' ').title()[:100]


@login_required
def mapear_cuentas_banco(request, conexion_id):
    """Cada cuenta que reportó el banco se liga a una Cuenta del usuario (o a una nueva, o a ninguna)."""
    conexion = _conexion(request, conexion_id)
    cuentas_usuario = list(Cuenta.objects.filter(propietario=request.user).order_by('-es_principal', 'tipo', 'nombre'))

    if request.method == 'POST' and request.POST.get('accion') == 'actualizar':
        try:
            registrar_cuentas(conexion)
            messages.success(request, "Cuentas actualizadas desde el banco.")
        except ErrorProveedor as e:
            messages.error(request, f"No pude traer las cuentas: {e}")
        return redirect('mapear_cuentas_banco', conexion.id)

    if request.method == 'POST':
        por_id = {str(c.id): c for c in cuentas_usuario}
        ligadas = 0
        for cv in conexion.cuentas.all():
            eleccion = (request.POST.get(f'cuenta_{cv.id}') or '').strip()
            if eleccion == 'nueva':
                cv.cuenta = _crear_cuenta(request.user, cv)
                messages.info(request, f"Creé la cuenta '{cv.cuenta.nombre}' ({cv.cuenta.get_tipo_display()}) en Mis Tarjetas.")
            else:
                cv.cuenta = por_id.get(eleccion)
            cv.save(update_fields=['cuenta'])
            ligadas += 1 if cv.cuenta_id else 0
        if ligadas:
            messages.success(request, f"{ligadas} cuenta{'s' if ligadas != 1 else ''} ligada{'s' if ligadas != 1 else ''}. "
                                      "Ya puedes sincronizar movimientos.")
        else:
            messages.warning(request, "No ligaste ninguna cuenta: no se importará nada hasta que lo hagas.")
        return redirect('bancos_conectados')

    return render(request, 'bancos_mapear.html', {
        'conexion': conexion, 'cuentas_vinculadas': list(conexion.cuentas.select_related('cuenta')),
        'cuentas_usuario': cuentas_usuario,
    })


def _crear_cuenta(usuario, cv):
    """Cuenta nueva en el libro con el nombre que le da el banco y el tipo que sugiere su categoría.
    Si ya hay una con ese nombre se usa esa. Tarjetas y préstamos llevan su Deuda, como en Mis Tarjetas."""
    nombre = cv.nombre.strip()[:50] or f"{cv.conexion.nombre_banco} {cv.numero}".strip()[:50]
    existente = Cuenta.objects.por_nombre(usuario, nombre)
    if existente is not None:
        return existente
    cuenta = Cuenta.objects.create(propietario=usuario, nombre=nombre, tipo=cv.tipo_sugerido,
                                   terminacion=(cv.numero or '')[-4:] if (cv.numero or '')[-4:].isdigit() else None)
    if cuenta.tipo in ('CREDITO', 'PRESTAMO'):
        Deuda.objects.get_or_create(cuenta=cuenta, defaults={
            'propietario': usuario, 'nombre': cuenta.nombre,
            'tipo_deuda': 'TARJETA_CREDITO' if cuenta.tipo == 'CREDITO' else 'PRESTAMO',
            'monto_total': Decimal('0.00'), 'tasa_interes': Decimal('0.00'), 'plazo_meses': 1,
            'requiere_configuracion_adicional': True,
        })
    return cuenta


@require_POST
@login_required
def sincronizar_banco(request, conexion_id):
    """Trae los movimientos desde la última sincronización (o desde la fecha que pida el usuario) y los
    manda a la misma pantalla de revisión que "Subir CSV"; guardar es el mismo confirmar_csv."""
    conexion = _conexion(request, conexion_id)
    if not conexion.cuentas_mapeadas():
        messages.warning(request, f"Primero dime a qué cuentas tuyas corresponden las de {conexion.nombre_banco}.")
        return redirect('mapear_cuentas_banco', conexion.id)
    desde = _fecha(request.POST.get('desde'))
    proveedor = obtener_proveedor(conexion.proveedor)
    try:
        filas, iguales, desde = traer_movimientos(conexion, desde, proveedor=proveedor)
    except ErrorProveedor as e:
        messages.error(request, f"No pude traer los movimientos de {conexion.nombre_banco}: {e}")
        return redirect('bancos_conectados')
    if proveedor.aviso:
        messages.info(request, proveedor.aviso)
    nombre = f"{conexion.nombre_banco} vía {conexion.etiqueta_proveedor} · del {desde:%d/%m/%Y} al {date.today():%d/%m/%Y}"
    if not filas:
        messages.info(request, f"{nombre}: el banco no reporta movimientos nuevos en ese periodo.")
        return redirect('bancos_conectados')

    cuentas = list(Cuenta.objects.filter(propietario=request.user))
    nombres = {c.nombre.strip().upper() for c in cuentas}
    renglones = [{'i': i, 'fila': f, 'igual': c, 'marcar': c is None, 'ajustable': _convertible(f, c, nombres)}
                 for i, (f, c) in enumerate(zip(filas, iguales))]
    request.session['csv_pendiente'] = {'nombre': nombre, 'filas': a_sesion(filas),
                                        'iguales': [c['id'] if c else None for c in iguales]}
    return render(request, 'subir_csv_revisar.html', {
        'nombre': nombre, 'es_santander': False, 'renglones': renglones,
        'categorias': categorias_para(request.user),
        'nuevos': sum(1 for r in renglones if r['igual'] is None),
        'repetidos': sum(1 for r in renglones if r['igual'] is not None),
        'por_revisar': sum(1 for f in filas if f['nota']),
        'cuentas_desconocidas': _cuentas_desconocidas(filas, nombres),
        'mis_cuentas': sorted(c.nombre for c in cuentas),
    })


@require_POST
@login_required
def desvincular_banco(request, conexion_id):
    """Borra la conexión (y el link en el proveedor, si se puede). Los movimientos ya importados se quedan."""
    conexion = _conexion(request, conexion_id)
    nombre = conexion.nombre_banco
    try:
        obtener_proveedor(conexion.proveedor).eliminar_link(conexion.link_id)
    except ErrorProveedor as e:
        logger.warning("No se pudo borrar el link %s en %s: %s", conexion.id, conexion.proveedor, e)
    conexion.delete()
    messages.success(request, f"{nombre} desvinculado. Los movimientos que ya importaste se conservan.")
    return redirect('bancos_conectados')
