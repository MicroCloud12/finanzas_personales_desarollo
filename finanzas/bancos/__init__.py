"""
Conexión directa con el banco a través de agregadores, como opción aparte del botón "Subir CSV":
trae cuentas y movimientos por API con el consentimiento del usuario y los manda a la misma pantalla
de revisión que el CSV.

Proveedores:
    syncfy  Syncfy (antes Paybook): bancos de México para personas (Banamex, Santander, BBVA…). El recomendado.
    belvo   Belvo: hoy solo documenta bancos de Brasil; se conserva por si vuelve a cubrir México.

    from finanzas.bancos import obtener_proveedor
    proveedor = obtener_proveedor()            # el de BANCOS_PROVEEDOR o el primero que tenga llaves
    proveedor = obtener_proveedor('syncfy')

Para agregar un proveedor: implementa `ProveedorBancario` (base.py) y regístralo en PROVEEDORES.
"""
import os

from .base import (CuentaProveedor, ErrorProveedor, Institucion, ProveedorBancario, ProveedorNoConfigurado,
                   normalizar_movimiento)
from .belvo import Belvo
from .syncfy import Syncfy

PROVEEDORES = {Syncfy.nombre: Syncfy, Belvo.nombre: Belvo}
PROVEEDOR_POR_DEFECTO = None    # None = automático (ver proveedor_por_defecto); las pruebas lo fijan


def proveedor_por_defecto():
    """Clave del proveedor que usa "Conectar banco": la variable BANCOS_PROVEEDOR si es válida; si no,
    el primero (en el orden de PROVEEDORES) que tenga sus llaves; si ninguno, Syncfy (para que la
    pantalla diga qué variables faltan)."""
    nombre = os.getenv("BANCOS_PROVEEDOR", "").strip().lower()
    if nombre in PROVEEDORES:
        return nombre
    for nombre, clase in PROVEEDORES.items():
        if clase().configurado:
            return nombre
    return Syncfy.nombre


def obtener_proveedor(nombre=None, **kwargs) -> ProveedorBancario:
    """Instancia del proveedor por su clave ('syncfy', 'belvo'); las llaves salen de las variables de entorno."""
    nombre = nombre or PROVEEDOR_POR_DEFECTO or proveedor_por_defecto()
    clase = PROVEEDORES.get(nombre)
    if clase is None:
        raise ErrorProveedor(f"Proveedor bancario desconocido: {nombre!r}")
    return clase(**kwargs)


__all__ = ['Belvo', 'CuentaProveedor', 'ErrorProveedor', 'Institucion', 'PROVEEDORES', 'PROVEEDOR_POR_DEFECTO',
           'ProveedorBancario', 'ProveedorNoConfigurado', 'Syncfy', 'normalizar_movimiento', 'obtener_proveedor',
           'proveedor_por_defecto']
