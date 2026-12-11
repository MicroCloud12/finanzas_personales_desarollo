"""
Belvo (https://developers.belvo.com) como proveedor bancario, contra su API REST.

Llaves (nunca en el código ni en la base): variables de entorno
    BELVO_SECRET_ID, BELVO_SECRET_PASSWORD   las de tu cuenta de Belvo (sandbox gratis)
    BELVO_URL                                 opcional; por defecto el sandbox https://sandbox.belvo.com
                                              (producción: https://api.belvo.com)

Flujo: la vista "Conectar banco" pide un token de widget (`crear_token_widget`), el navegador abre el
Belvo Connect Widget con ese token, el usuario elige banco y captura sus credenciales EN BELVO, y el
widget nos regresa un `link_id`. Con el link pedimos `cuentas()` y `movimientos()`.
En el sandbox los bancos son ficticios (Erebor, Gringotts…) y las credenciales de prueba están en
la documentación de Belvo (ver README).
"""
import os
import re
from datetime import date

import requests

from .base import (CuentaProveedor, ErrorProveedor, Institucion, ProveedorBancario, ProveedorNoConfigurado,
                   a_decimal, a_fecha, normalizar_movimiento)

URL_SANDBOX = "https://sandbox.belvo.com"
TIEMPO_ESPERA = 60   # segundos; traer movimientos puede tardar

# Categoría de Belvo -> (categoría en la app, ¿es un traspaso entre cuentas?). Lo que no esté aquí
# queda sin categoría y la fila lleva nota de "Revisar" para que el historial o el usuario la completen.
CATEGORIAS = {
    "BILLS & UTILITIES":          ("Servicios", False),
    "CREDITS & LOANS":            ("Deudas", False),
    "DEPOSITS":                   (None, False),
    "FEES & CHARGES":             ("Gastos varios", False),
    "FOOD & GROCERIES":           ("Comida", False),
    "HOME & LIFE":                ("Gastos varios", False),
    "INCOME & PAYMENTS":          ("Nomina", False),
    "INSURANCE":                  ("Servicios", False),
    "INVESTMENTS & SAVINGS":      ("Ahorro", True),
    "ONLINE PLATFORMS & LEISURES": ("Entretenimiento", False),
    "PERSONAL SHOPPING":          ("Gastos varios", False),
    "TAXES":                      ("Impuestos", False),
    "TRANSFERS":                  ("Transferencia", True),
    "TRANSPORT & TRAVEL":         ("Transporte", False),
    "WITHDRAWAL & ATM":           ("Retiros en Efectivo", True),
    "UNKNOWN":                    (None, False),
}


class Belvo(ProveedorBancario):
    nombre = "belvo"
    etiqueta = "Belvo"
    variables = ("BELVO_SECRET_ID", "BELVO_SECRET_PASSWORD")

    def __init__(self, secret_id=None, secret_password=None, url=None, session=None):
        self.secret_id = secret_id or os.getenv("BELVO_SECRET_ID", "").strip()
        self.secret_password = secret_password or os.getenv("BELVO_SECRET_PASSWORD", "").strip()
        self.url = (url or os.getenv("BELVO_URL", "").strip() or URL_SANDBOX).rstrip("/")
        self.session = session or requests.Session()

    @property
    def configurado(self):
        return bool(self.secret_id and self.secret_password)

    @property
    def es_sandbox(self):
        return "sandbox" in self.url

    # ---------------------------------------------------------------- HTTP
    def _pedir(self, metodo, ruta, **kwargs):
        """Una llamada autenticada; devuelve el JSON. Convierte cualquier falla en ErrorProveedor legible."""
        if not self.configurado:
            raise ProveedorNoConfigurado("Faltan BELVO_SECRET_ID y BELVO_SECRET_PASSWORD en las variables de entorno.")
        url = ruta if ruta.startswith("http") else f"{self.url}{ruta}"
        try:
            r = self.session.request(metodo, url, auth=(self.secret_id, self.secret_password),
                                     timeout=TIEMPO_ESPERA, **kwargs)
        except requests.RequestException as e:
            raise ErrorProveedor(f"No pude conectar con Belvo: {e}") from e
        if r.status_code == 401:
            raise ErrorProveedor("Belvo rechazó las llaves (BELVO_SECRET_ID / BELVO_SECRET_PASSWORD); "
                                 "revisa que sean las del mismo ambiente que BELVO_URL.")
        if r.status_code >= 400:
            raise ErrorProveedor(f"Belvo respondió {r.status_code} en {metodo} {ruta}: {_mensaje_error(r)}")
        if r.status_code == 204 or not r.content:
            return None
        try:
            return r.json()
        except ValueError as e:
            raise ErrorProveedor(f"Belvo devolvió algo que no es JSON en {metodo} {ruta}") from e

    def _paginar(self, ruta, params):
        """GET con paginación de Belvo ({count, next, previous, results}); sigue `next` hasta el final."""
        resultados, pagina = [], self._pedir("GET", ruta, params=params)
        while True:
            if isinstance(pagina, list):            # algunos endpoints devuelven la lista directa
                resultados.extend(pagina)
                break
            resultados.extend(pagina.get("results") or [])
            siguiente = pagina.get("next")
            if not siguiente:
                break
            pagina = self._pedir("GET", siguiente)
        return resultados

    # ------------------------------------------------------ ProveedorBancario
    def instituciones(self):
        datos = self._paginar("/api/institutions/", {"page_size": 100, "country_codes__in": "MX"})
        return [Institucion(id=i.get("name", ""), nombre=i.get("display_name") or i.get("name", ""),
                            tipo=i.get("type", ""), pais=",".join(i.get("country_codes") or []),
                            logo=i.get("icon_logo") or i.get("logo") or "")
                for i in datos if i.get("name")]

    @staticmethod
    def _external_id(usuario) -> str:
        prefijo = (os.getenv("BELVO_ID_PREFIJO") or "pv").strip() or "pv"
        return f"{prefijo}-{usuario.pk}"

    @staticmethod
    def _validar_id_seguro(link_id: str) -> str:
        limpio = (link_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", limpio):
            raise ErrorProveedor("Identificador de conexión bancaria inválido.")
        return limpio

    def crear_token_widget(self, usuario):
        """Token para el Belvo Connect Widget, ligado al external_id del usuario autenticado."""
        cuerpo = {
            "id": self.secret_id,
            "password": self.secret_password,
            "scopes": "read_institutions,write_links,read_links",
            "external_id": self._external_id(usuario),
            "widget": {"branding": {"company_name": "Prisma Vault"}},
        }
        datos = self._pedir("POST", "/api/token/", json=cuerpo) or {}
        if not datos.get("access"):
            raise ErrorProveedor("Belvo no devolvió el token del widget.")
        return datos

    def link_desde_widget(self, link_id, usuario) -> str:
        """Valida formato seguro del link_id y comprueba que no pertenezca a otro external_id en Belvo."""
        limpio = self._validar_id_seguro(link_id)
        info = self._pedir("GET", f"/api/links/{limpio}/")
        if isinstance(info, dict):
            ext = (info.get("external_id") or "").strip()
            if ext and ext != self._external_id(usuario):
                raise ErrorProveedor("La conexión bancaria devuelta no corresponde a tu usuario.")
        return limpio

    def cuentas(self, link_id):
        """Primero lo que Belvo ya tiene guardado; si no hay nada, le pide traerlas del banco (POST)."""
        datos = self._paginar("/api/accounts/", {"link": link_id, "page_size": 100})
        if not datos:
            datos = self._pedir("POST", "/api/accounts/", json={"link": link_id, "save_data": True}) or []
            datos = datos.get("results", []) if isinstance(datos, dict) else datos
        return [self._cuenta(a) for a in datos if a.get("id")]

    @staticmethod
    def _cuenta(a):
        saldo = (a.get("balance") or {})
        return CuentaProveedor(
            id=a["id"], nombre=(a.get("name") or a.get("type") or "Cuenta").strip(),
            categoria=(a.get("category") or "").upper(), numero=(a.get("number") or "").strip(),
            moneda=a.get("currency") or "MXN",
            saldo=a_decimal(saldo.get("current") if saldo.get("current") is not None else saldo.get("available")),
            institucion=(a.get("institution") or {}).get("name", "") if isinstance(a.get("institution"), dict) else str(a.get("institution") or ""),
            extra={"type": a.get("type"), "bank_product_id": a.get("bank_product_id")},
        )

    def movimientos(self, link_id, desde, cuentas_por_id, hasta=None):
        hasta = hasta or date.today()
        params = {"link": link_id, "value_date__gte": desde.isoformat(), "value_date__lte": hasta.isoformat(),
                  "page_size": 1000}
        datos = self._paginar("/api/transactions/", params)
        if not datos:
            # Nada guardado todavía: pedirle a Belvo que los traiga del banco para ese periodo.
            cuerpo = {"link": link_id, "date_from": desde.isoformat(), "date_to": hasta.isoformat(), "save_data": True}
            datos = self._pedir("POST", "/api/transactions/", json=cuerpo) or []
            datos = datos.get("results", []) if isinstance(datos, dict) else datos
        filas = []
        for t in datos:
            fila = self._movimiento(t, cuentas_por_id, desde, hasta)
            if fila is not None:
                filas.append(fila)
        filas.sort(key=lambda f: (f["fecha"], f.get("_orden", "")))
        for f in filas:
            f.pop("_orden", None)
        return filas

    @staticmethod
    def _movimiento(t, cuentas_por_id, desde, hasta):
        """Una transacción de Belvo -> fila de importación, o None si la cuenta no está mapeada."""
        cuenta_prov = t.get("account") or {}
        id_cuenta = cuenta_prov.get("id") if isinstance(cuenta_prov, dict) else cuenta_prov
        cuenta = cuentas_por_id.get(id_cuenta)
        if cuenta is None:
            return None
        fecha = a_fecha(t.get("value_date") or t.get("accounted_date"))
        if fecha is None or not (desde <= fecha <= hasta):
            return None
        monto = a_decimal(t.get("amount"))
        if not monto:
            return None
        entra = (t.get("type") or "").upper() == "INFLOW"
        categoria, es_transferencia = CATEGORIAS.get((t.get("category") or "").upper(), (None, False))
        comercio = (t.get("merchant") or {}).get("name") if isinstance(t.get("merchant"), dict) else None
        descripcion = t.get("description") or ""
        nota = "Movimiento pendiente en el banco (puede cambiar)" if (t.get("status") or "").upper() == "PENDING" else ""
        fila = normalizar_movimiento(
            fecha, comercio or descripcion, monto, entra, cuenta, categoria=categoria, nota=nota,
            banco=descripcion or comercio, saldo=a_decimal(t.get("balance")), es_transferencia=es_transferencia)
        fila["_orden"] = str(t.get("accounted_date") or t.get("created_at") or "")
        return fila

    def eliminar_link(self, link_id):
        limpio = self._validar_id_seguro(link_id)
        self._pedir("DELETE", f"/api/links/{limpio}/")


def _mensaje_error(r):
    """Belvo responde los errores como [{code, message, request_id}, …]."""
    try:
        datos = r.json()
    except ValueError:
        return (r.text or "")[:200]
    if isinstance(datos, list):
        return "; ".join(f"{e.get('code', '')}: {e.get('message', '')}".strip(": ") for e in datos if isinstance(e, dict)) or str(datos)[:200]
    if isinstance(datos, dict):
        return datos.get("detail") or datos.get("message") or str(datos)[:200]
    return str(datos)[:200]
