"""
Conexión directa con el banco a través de agregadores (Belvo por ahora), como opción aparte del
botón "Subir CSV": trae cuentas y movimientos por API con el consentimiento del usuario y los manda a
la misma pantalla de revisión que el CSV.

    from finanzas.bancos import obtener_proveedor
    proveedor = obtener_proveedor('belvo')

Para agregar un proveedor: implementa `ProveedorBancario` (base.py) y regístralo en PROVEEDORES.
"""
from .base import (CuentaProveedor, ErrorProveedor, Institucion, ProveedorBancario, ProveedorNoConfigurado,
                   normalizar_movimiento)
from .belvo import Belvo

PROVEEDORES = {Belvo.nombre: Belvo}
PROVEEDOR_POR_DEFECTO = Belvo.nombre


def obtener_proveedor(nombre=None, **kwargs) -> ProveedorBancario:
    """Instancia del proveedor por su clave ('belvo'); las llaves salen de las variables de entorno."""
    clase = PROVEEDORES.get(nombre or PROVEEDOR_POR_DEFECTO)
    if clase is None:
        raise ErrorProveedor(f"Proveedor bancario desconocido: {nombre!r}")
    return clase(**kwargs)


__all__ = ['Belvo', 'CuentaProveedor', 'ErrorProveedor', 'Institucion', 'PROVEEDORES', 'PROVEEDOR_POR_DEFECTO',
           'ProveedorBancario', 'ProveedorNoConfigurado', 'normalizar_movimiento', 'obtener_proveedor']
