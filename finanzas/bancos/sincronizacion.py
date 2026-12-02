"""
Sincronizar una conexión bancaria: traer los movimientos del proveedor y pasarlos por el MISMO flujo
que un CSV (alias -> historial -> duplicados -> revisión/importar). Lo usan la vista "Sincronizar" y el
command `sincronizar_bancos`.
"""
from datetime import date, timedelta

from django.utils import timezone

from ..importacion import aplicar_alias, coincidencias, completar_desde_historial, importar
from . import obtener_proveedor
from .models import ConexionBancaria, CuentaVinculada

DIAS_MARGEN = 3        # se vuelve a pedir lo de los últimos días: coincidencias/importar evitan duplicados
DIAS_PRIMERA_VEZ = 90  # cuánto traer la primera vez


def fecha_desde(conexion, desde=None):
    """Desde cuándo pedir movimientos: lo que diga el usuario, o la última sincronización menos un
    margen, o 90 días la primera vez."""
    if desde is not None:
        return desde
    if conexion.ultima_sincronizacion:
        # Con el reloj local de la máquina, igual que date.today() en el resto de la app (TIME_ZONE es UTC).
        return conexion.ultima_sincronizacion.astimezone().date() - timedelta(days=DIAS_MARGEN)
    return date.today() - timedelta(days=DIAS_PRIMERA_VEZ)


def registrar_cuentas(conexion, proveedor=None):
    """Pide al proveedor las cuentas del link y las guarda como CuentaVinculada (sin ligar todavía).
    Si ya existían conserva el mapeo del usuario. Devuelve la lista de CuentaVinculada."""
    proveedor = proveedor or obtener_proveedor(conexion.proveedor)
    existentes = {cv.id_externo: cv for cv in conexion.cuentas.all()}
    resultado = []
    for c in proveedor.cuentas(conexion.link_id):
        cv = existentes.get(c.id)
        if cv is None:
            cv = CuentaVinculada(conexion=conexion, id_externo=c.id)
        cv.nombre, cv.numero, cv.categoria, cv.moneda = c.nombre[:100], (c.numero or '')[:50], c.categoria[:40], (c.moneda or 'MXN')[:3]
        cv.save()
        resultado.append(cv)
    return resultado


def traer_movimientos(conexion, desde=None, hasta=None, proveedor=None):
    """Movimientos de las cuentas mapeadas desde `desde`, ya con alias e historial aplicados, más la
    lista de coincidencias (lo que parece ya registrado). Devuelve (filas, iguales, desde).
    Marca la conexión como sincronizada (o con error) según salga."""
    proveedor = proveedor or obtener_proveedor(conexion.proveedor)
    desde = fecha_desde(conexion, desde)
    mapeo = conexion.cuentas_mapeadas()
    if not mapeo:
        return [], [], desde
    try:
        filas = proveedor.movimientos(conexion.link_id, desde, mapeo, hasta=hasta)
    except Exception as e:
        conexion.marcar_error(e)
        raise
    conexion.marcar_ok(timezone.now())
    usuario = conexion.propietario
    completar_desde_historial(usuario, aplicar_alias(usuario, filas))
    return filas, coincidencias(usuario, filas), desde


def importar_nuevos(conexion, desde=None, hasta=None, proveedor=None):
    """Sin pantalla: trae los movimientos y guarda solo los que no parecen ya registrados.
    Devuelve {'desde', 'traidos', 'repetidos', 'insertados', 'omitidos', 'sin_cuenta', 'filas'}."""
    filas, iguales, desde = traer_movimientos(conexion, desde, hasta, proveedor)
    nuevas = [f for f, igual in zip(filas, iguales) if igual is None]
    r = importar(conexion.propietario, nuevas) if nuevas else {'insertados': 0, 'omitidos': 0, 'sin_cuenta': {}}
    return {'desde': desde, 'traidos': len(filas), 'repetidos': len(filas) - len(nuevas), 'filas': nuevas, **r}


def conexiones_de(usuario, solo_activas=False):
    qs = ConexionBancaria.objects.filter(propietario=usuario)
    return qs.filter(estado='ACTIVA') if solo_activas else qs
