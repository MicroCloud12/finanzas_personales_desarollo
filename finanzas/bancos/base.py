"""
Interfaz común de los proveedores de conexión bancaria (agregadores: Belvo, Finerio, Syncfy…).

La app nunca guarda credenciales del banco: el usuario las captura en el widget que aloja el
proveedor y nosotros solo recibimos un `link_id` opaco con el que pedimos cuentas y movimientos.
Cada proveedor implementa `ProveedorBancario` y entrega los movimientos ya normalizados al mismo
dict que produce `leer_csv` (finanzas/importacion.py), para que el resto del flujo (alias,
historial, duplicados, pantalla de revisión, importar) sea exactamente el del botón "Subir CSV".
"""
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from ..importacion import _fila as fila_csv   # la forma canónica de una fila: la misma que leer_csv


class ErrorProveedor(Exception):
    """El proveedor respondió con error o no se pudo hablar con él (sin red, llaves inválidas…)."""


class ProveedorNoConfigurado(ErrorProveedor):
    """Faltan las llaves del proveedor en las variables de entorno."""


@dataclass
class Institucion:
    id: str                 # código con el que el proveedor la identifica (ej. 'erebor_mx_retail')
    nombre: str             # nombre para mostrar (ej. 'Erebor')
    tipo: str = ''          # 'bank', 'fiscal', …
    pais: str = ''
    logo: str = ''


@dataclass
class CuentaProveedor:
    """Una cuenta tal como la reporta el proveedor (todavía no ligada a una `Cuenta` del usuario)."""
    id: str                             # id de la cuenta en el proveedor (opaco)
    nombre: str                         # como la llama el banco ('Cuenta de cheques', 'Tarjeta Oro')
    categoria: str                      # categoría del proveedor (CHECKING_ACCOUNT, CREDIT_CARD, …)
    numero: str = ''                    # número o terminación enmascarada, si viene
    moneda: str = 'MXN'
    saldo: Decimal | None = None
    institucion: str = ''
    extra: dict = field(default_factory=dict)

    @property
    def tipo_cuenta(self):
        """Tipo de `Cuenta` del libro mayor que le corresponde (para sugerir al mapear)."""
        return TIPO_POR_CATEGORIA.get((self.categoria or '').upper(), 'DEBITO')


# Categoría de cuenta del proveedor -> tipo de Cuenta en la app (Cuenta.TIPO_CUENTA).
TIPO_POR_CATEGORIA = {
    'CHECKING_ACCOUNT': 'DEBITO',
    'SAVINGS_ACCOUNT': 'AHORRO',
    'CREDIT_CARD': 'CREDITO',
    'LOAN_ACCOUNT': 'PRESTAMO',
    'INVESTMENT_ACCOUNT': 'INVERSION',
    'PENSION_FUND_ACCOUNT': 'INVERSION',
}

NOTA_SIN_CATEGORIA = "Revisar: el banco no dijo qué tipo de gasto es"
NOTA_INGRESO = "Revisar: depósito sin concepto claro (¿nómina, traspaso de otra cuenta tuya, devolución?)"
NOTA_TRANSFERENCIA = "Revisar: transferencia; si fue a otra cuenta tuya cámbiala a transferencia con destino"
NOTA_PAGO_TARJETA = "Revisar: pago a la tarjeta; indica de qué cuenta salió el dinero"


def limpiar_texto(texto, largo=100):
    """Colapsa espacios y recorta: 'DLO*UBER   RIDE  ' -> 'DLO*UBER RIDE'."""
    return re.sub(r"\s+", " ", (texto or "")).strip()[:largo]


def a_decimal(valor):
    if valor is None or valor == "":
        return None
    try:
        return Decimal(str(valor))
    except (InvalidOperation, ValueError):
        return None


def a_fecha(texto):
    """'2026-11-06' o '2026-11-06T13:20:00Z' -> date; None si no viene."""
    if not texto:
        return None
    if isinstance(texto, date):
        return texto
    return date.fromisoformat(str(texto)[:10])


def normalizar_movimiento(fecha, descripcion, monto, entra, cuenta, categoria=None, nota="",
                          banco=None, saldo=None, es_transferencia=False):
    """Arma la fila en el formato de `leer_csv` para un movimiento del banco visto desde `cuenta`
    (la `Cuenta` del usuario a la que está ligada la cuenta del proveedor).

      entra=False -> GASTO que sale de la cuenta
      entra=True  -> INGRESO a la cuenta; si la cuenta es pasivo (tarjeta/préstamo) es un pago a la
                     tarjeta: TRANSFERENCIA hacia ella sin origen (el usuario lo elige en la revisión)
      es_transferencia -> el banco lo clasificó como traspaso: se deja como gasto/ingreso con
                     categoría 'Transferencia' y nota, para que el historial o el usuario completen el destino

    Devuelve el mismo dict que una fila de CSV (fecha, descripcion, categoria, monto, tipo, origen,
    destino, nota, usuario, banco, saldo, entra).
    """
    nombre = cuenta.nombre
    monto = abs(a_decimal(monto) or Decimal("0"))
    descripcion = limpiar_texto(descripcion) or "SIN DESCRIPCIÓN"
    if entra and cuenta.es_pasivo:
        tipo, origen, destino = "TRANSFERENCIA", "", nombre
        categoria, nota = categoria or "Deudas", nota or NOTA_PAGO_TARJETA
    elif entra:
        tipo, origen, destino = "INGRESO", "", nombre
        if es_transferencia:
            categoria, nota = "Transferencia", nota or NOTA_TRANSFERENCIA
        elif not categoria:
            categoria, nota = "Otro", nota or NOTA_INGRESO
    else:
        tipo, origen, destino = "GASTO", nombre, ""
        if es_transferencia:
            categoria, nota = "Transferencia", nota or NOTA_TRANSFERENCIA
        elif not categoria:
            categoria, nota = "Gastos varios", nota or NOTA_SIN_CATEGORIA
    return fila_csv(fecha, descripcion, categoria, monto, tipo, origen, destino, nota,
                    banco=limpiar_texto(banco) if banco else descripcion, saldo=saldo, entra=entra)


class ProveedorBancario(ABC):
    """Lo que la app necesita de un agregador. `nombre` es la clave con la que se guarda en
    `ConexionBancaria.proveedor`; `etiqueta` es como se muestra."""
    nombre = ""
    etiqueta = ""
    variables = ()         # variables de entorno con sus llaves (la pantalla las nombra si faltan)
    configurado = True     # ¿tiene sus llaves? (False -> la pantalla explica qué variables faltan)
    es_sandbox = False     # ¿apunta a un ambiente de prueba con bancos ficticios?
    aviso = ""             # tras `movimientos`: texto para el usuario (de cuándo son los datos del banco…) o vacío

    @abstractmethod
    def instituciones(self) -> list[Institucion]:
        """Bancos disponibles en el proveedor (en sandbox, los ficticios)."""

    @abstractmethod
    def crear_token_widget(self, usuario) -> dict:
        """Token de corta vida para abrir el widget del proveedor en el navegador del usuario.
        Devuelve al menos {'access': <token>}; el widget regresa el link_id al terminar."""

    @abstractmethod
    def cuentas(self, link_id) -> list[CuentaProveedor]:
        """Cuentas del banco vinculadas a ese link."""

    @abstractmethod
    def movimientos(self, link_id, desde, cuentas_por_id, hasta=None) -> list[dict]:
        """Movimientos desde la fecha `desde` (inclusive) de las cuentas del link, ya normalizados
        con `normalizar_movimiento`. `cuentas_por_id` = {id de cuenta del proveedor: Cuenta del usuario};
        los movimientos de cuentas que no estén ahí (no mapeadas) se omiten."""

    def link_desde_widget(self, link_id, usuario) -> str:
        """Lo que el widget devolvió -> link_id que se guarda. Por defecto es el mismo; un proveedor
        puede completarlo del lado del servidor (Syncfy le antepone el id_user del usuario)."""
        return link_id

    def eliminar_link(self, link_id) -> None:
        """Borra el link en el proveedor (al desvincular). Opcional: por defecto no hace nada."""
        return None
