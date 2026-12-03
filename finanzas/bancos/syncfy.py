"""
Syncfy (antes Paybook, https://syncfy.com) como proveedor bancario. Es el agregador mexicano: cubre
Banamex, Santander, BBVA, Banorte, HSBC, Scotiabank… para personas (ver https://syncfy.com/coverage/).

Llaves (nunca en el código ni en la base): variables de entorno
    SYNCFY_API_KEY   la API key de tu cuenta; el panel de Syncfy da una de sandbox y otra de producción
    SYNCFY_SANDBOX   '1' (por defecto) si la llave es la de sandbox: bancos ficticios y widget en modo de prueba
    SYNCFY_URL       opcional; por defecto https://opendata-api.syncfy.com
    SYNCFY_ID_PREFIJO  opcional ('finanzas' por defecto): prefijo del id con que se registra a cada usuario en
                     Syncfy ("<prefijo>-<pk>"). Si varias instalaciones (desarrollo, producción) comparten la
                     misma cuenta de Syncfy, dale a cada una un prefijo distinto o el usuario 1 de cada una
                     sería el mismo "user" para Syncfy.

Cómo funciona Syncfy: la API key es de la app. Cada usuario de la app se registra una sola vez como
"user" en Syncfy (su id_user queda en UsuarioProveedor; a Syncfy solo va un identificador numérico,
nunca su nombre ni su correo) y con ese id_user se abre un token de sesión (Bearer, caduca a los
5 minutos sin uso) que sirve para abrir el widget en el navegador y para pedir cuentas y movimientos
desde el servidor. El usuario captura las credenciales del banco EN EL WIDGET DE SYNCFY; a nosotros
solo nos llega el id_credential. Como cuentas y movimientos se piden con la sesión del usuario dueño,
el link_id que se guarda es "<id_user>:<id_credential>" (lo arma el servidor en `link_desde_widget`,
nunca el navegador).

Supuestos sobre la API (todo en este archivo): el `amount` de una transacción viene con signo
(negativo = cargo, positivo = abono) y `dt_transaction` es un timestamp UNIX; el día se toma en la
zona horaria de México.
"""
import logging
import os
import re
from datetime import date, datetime, time, timedelta, timezone

import requests

from .base import (CuentaProveedor, ErrorProveedor, Institucion, ProveedorBancario, ProveedorNoConfigurado,
                   a_decimal, limpiar_texto, normalizar_movimiento)

logger = logging.getLogger(__name__)

URL_API = "https://opendata-api.syncfy.com"
TIEMPO_ESPERA = 60      # segundos
POR_PAGINA = 500        # Syncfy pagina con skip/limit
TIPO_ORGANIZACION_BANCO = "56cf4f5b784806cf028b4568"
# Ambientes de Syncfy (ids que usa su propio panel; las credenciales traen id_environment)
AMBIENTE_SANDBOX = "574894bf7848066d138b4570"
AMBIENTE_PRODUCCION = "574894bf7848066d138b4571"   # id del tipo "Bank" en el catálogo de Syncfy
NOTA_PENDIENTE = "Movimiento pendiente en el banco (puede cambiar)"

# account_type de Syncfy -> categoría de cuenta (las claves de TIPO_POR_CATEGORIA en base.py)
TIPOS_CUENTA = {
    "checking": "CHECKING_ACCOUNT",
    "savings": "SAVINGS_ACCOUNT",
    "credit card": "CREDIT_CARD",
    "loan": "LOAN_ACCOUNT",
    "mortgage": "LOAN_ACCOUNT",
    "investment": "INVESTMENT_ACCOUNT",
}


class UsuarioDesconocido(ErrorProveedor):
    """El id_user guardado no existe en el ambiente de la API key actual (sandbox ↔ producción)."""


def _zona_mexico():
    """Zona horaria de los bancos mexicanos; si la máquina no tiene la base de zonas (Windows sin
    tzdata) se usa UTC-6 fijo, que es lo que aplica desde que México quitó el horario de verano."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("America/Mexico_City")
    except Exception:   # ZoneInfoNotFoundError u otros: no hay base de zonas
        return timezone(timedelta(hours=-6))


ZONA_BANCOS = _zona_mexico()


class SesionCaducada(ErrorProveedor):
    """El token de sesión ya no sirve (5 minutos sin uso): se abre otro y se reintenta una vez."""


class Syncfy(ProveedorBancario):
    nombre = "syncfy"
    etiqueta = "Syncfy"
    variables = ("SYNCFY_API_KEY",)

    def __init__(self, api_key=None, url=None, sandbox=None, session=None, prefijo=None):
        self.api_key = (api_key or os.getenv("SYNCFY_API_KEY", "")).strip()
        self.url = (url or os.getenv("SYNCFY_URL", "").strip() or URL_API).rstrip("/")
        self.prefijo = (prefijo or os.getenv("SYNCFY_ID_PREFIJO", "")).strip() or "finanzas"
        if sandbox is None:
            sandbox = os.getenv("SYNCFY_SANDBOX", "1").strip().lower() not in ("0", "false", "no")
        self.sandbox = bool(sandbox)
        self.session = session or requests.Session()
        self._tokens = {}     # id_user -> token de sesión (vive lo que dura esta instancia)

    @property
    def configurado(self):
        return bool(self.api_key)

    @property
    def es_sandbox(self):
        return self.sandbox

    # ---------------------------------------------------------------- HTTP
    def _pedir(self, metodo, ruta, token=None, **kwargs):
        """Una llamada a la API. Sin `token` va con la API key (usuarios y sesiones); con `token` va
        con la sesión del usuario (catálogos, credenciales, cuentas, transacciones). Devuelve el campo
        `response` del sobre de Syncfy y convierte cualquier falla en ErrorProveedor legible."""
        if not self.configurado:
            raise ProveedorNoConfigurado("Falta SYNCFY_API_KEY en las variables de entorno.")
        headers = {"Authorization": f"Bearer {token}" if token else f"api_key api_key={self.api_key}"}
        try:
            r = self.session.request(metodo, f"{self.url}{ruta}", headers=headers, timeout=TIEMPO_ESPERA, **kwargs)
        except requests.RequestException as e:
            raise ErrorProveedor(f"No pude conectar con Syncfy: {e}") from e
        datos = _json(r)
        if r.status_code == 401:
            if token:
                raise SesionCaducada("La sesión con Syncfy caducó.")
            if isinstance(datos, dict) and str(datos.get("message") or "").strip().lower() == "invalid user":
                raise UsuarioDesconocido("Syncfy no reconoce ese usuario en este ambiente "
                                         "(pasa al cambiar la API key entre sandbox y producción).")
            raise ErrorProveedor("Syncfy rechazó la API key (SYNCFY_API_KEY); revisa que sea la del ambiente correcto.")
        if r.status_code == 402:
            raise ErrorProveedor("Syncfy respondió 402 (Payment Required): la prueba gratuita terminó o el plan no cubre esta llamada.")
        if r.status_code >= 400 or (isinstance(datos, dict) and datos.get("status") is False):
            raise ErrorProveedor(f"Syncfy respondió {r.status_code} en {metodo} {ruta}: {_mensaje_error(datos, r)}")
        return datos.get("response") if isinstance(datos, dict) else datos

    def _sesion(self, id_user, nueva=False):
        """Token de sesión del usuario (POST /v1/sessions); se reutiliza mientras viva la instancia."""
        if nueva or id_user not in self._tokens:
            datos = self._pedir("POST", "/v1/sessions", json={"id_user": id_user}) or {}
            if not isinstance(datos, dict) or not datos.get("token"):
                raise ErrorProveedor("Syncfy no devolvió el token de sesión.")
            self._tokens[id_user] = datos["token"]
        return self._tokens[id_user]

    def _pedir_usuario(self, id_user, metodo, ruta, **kwargs):
        """Llamada con la sesión del usuario; si caducó, abre otra y reintenta una vez."""
        try:
            return self._pedir(metodo, ruta, token=self._sesion(id_user), **kwargs)
        except SesionCaducada:
            return self._pedir(metodo, ruta, token=self._sesion(id_user, nueva=True), **kwargs)

    def _paginar(self, id_user, ruta, params):
        resultados, skip = [], 0
        while True:
            pagina = self._pedir_usuario(id_user, "GET", ruta, params={**params, "limit": POR_PAGINA, "skip": skip}) or []
            if not isinstance(pagina, list):
                pagina = [pagina]
            resultados.extend(pagina)
            if len(pagina) < POR_PAGINA:
                return resultados
            skip += POR_PAGINA

    # ---------------------------------------------------------------- usuarios
    def _id_externo(self, usuario):
        # Con prefijo por instalación (SYNCFY_ID_PREFIJO): a Syncfy solo va este identificador, nunca el
        # nombre ni el correo del usuario.
        return f"{self.prefijo}-{usuario.pk}"

    def id_usuario(self, usuario, renovar=False):
        """id_user de Syncfy del usuario de la app: el guardado en UsuarioProveedor o, la primera vez,
        el que ya exista en Syncfy con nuestro id externo (p. ej. tras restaurar la base) o uno nuevo.
        Con `renovar` ignora el guardado (era de otro ambiente) y lo vuelve a resolver por el id externo."""
        from .models import UsuarioProveedor
        registro = UsuarioProveedor.objects.filter(propietario=usuario, proveedor=self.nombre).first()
        if registro is not None and not renovar:
            return registro.id_externo
        id_externo = self._id_externo(usuario)
        existentes = self._pedir("GET", "/v1/users", params={"id_external": id_externo}) or []
        existentes = [u for u in existentes if isinstance(u, dict) and u.get("id_external") == id_externo]
        if existentes:
            id_user = existentes[0].get("id_user")
        else:
            datos = self._pedir("POST", "/v1/users", json={"id_external": id_externo, "name": id_externo}) or {}
            id_user = datos.get("id_user") if isinstance(datos, dict) else None
        if not id_user:
            raise ErrorProveedor("Syncfy no devolvió el id del usuario.")
        if registro is None:
            UsuarioProveedor.objects.create(propietario=usuario, proveedor=self.nombre, id_externo=id_user)
        else:
            registro.id_externo = id_user
            registro.save(update_fields=["id_externo"])
        return id_user

    # ------------------------------------------------------ ProveedorBancario
    def instituciones(self):
        """Bancos del catálogo de Syncfy (sitios para personas). El catálogo pide una sesión de usuario:
        se usa la de cualquier usuario ya registrado; si todavía no hay ninguno, lista vacía."""
        usuarios = self._pedir("GET", "/v1/users", params={"limit": 1}) or []
        if not usuarios or not isinstance(usuarios[0], dict) or not usuarios[0].get("id_user"):
            return []
        organizaciones = self._pedir_usuario(usuarios[0]["id_user"], "GET", "/v1/catalogues/organizations/sites",
                                             params={"is_personal": 1}) or []
        resultado = []
        for org in organizaciones:
            if not isinstance(org, dict):
                continue
            es_banco = org.get("id_site_organization_type") == TIPO_ORGANIZACION_BANCO
            for sitio in org.get("sites") or []:
                if not sitio.get("id_site"):
                    continue
                nombre = org.get("name") or sitio.get("name") or ""
                if sitio.get("name") and sitio["name"] != nombre:
                    nombre = f"{nombre} · {sitio['name']}"
                resultado.append(Institucion(id=sitio["id_site"], nombre=nombre[:100], tipo="bank" if es_banco else "other",
                                             pais="MX", logo=org.get("avatar") or ""))
        return resultado

    def diagnostico(self):
        """Qué ve la API key: usuarios registrados, catálogo y ambiente (sandbox o producción). El ambiente
        sale del id_environment de las credenciales; si no hay ninguna, de si el catálogo trae bancos reales
        (en sandbox todos llevan "(Sandbox)" o son los sitios de prueba "Acme Bank")."""
        usuarios = self._pedir("GET", "/v1/users", params={"limit": 50}) or []
        usuarios = [u for u in usuarios if isinstance(u, dict) and u.get("id_user")]
        info = {"usuarios": len(usuarios), "sitios": 0, "sitios_reales": [], "ambientes": set(), "ambiente": None}
        if not usuarios:
            return info
        instituciones = self.instituciones()
        info["sitios"] = len(instituciones)
        info["sitios_reales"] = [i.nombre for i in instituciones
                                 if "(Sandbox)" not in i.nombre and not i.nombre.startswith("Acme Bank")]
        for u in usuarios[:5]:
            for c in self._pedir_usuario(u["id_user"], "GET", "/v1/credentials") or []:
                if isinstance(c, dict) and c.get("id_environment"):
                    info["ambientes"].add(c["id_environment"])
        if AMBIENTE_PRODUCCION in info["ambientes"] or (not info["ambientes"] and info["sitios_reales"]):
            info["ambiente"] = "produccion"
        elif AMBIENTE_SANDBOX in info["ambientes"] or not info["sitios_reales"]:
            info["ambiente"] = "sandbox"
        return info

    def crear_token_widget(self, usuario):
        """Token de sesión del usuario para abrir el widget de Syncfy en su navegador."""
        id_user = self.id_usuario(usuario)
        try:
            token = self._sesion(id_user, nueva=True)
        except UsuarioDesconocido:
            # El id_user guardado era del otro ambiente (sandbox ↔ producción): se reinscribe con el id externo.
            id_user = self.id_usuario(usuario, renovar=True)
            token = self._sesion(id_user, nueva=True)
        return {"access": token, "id_user": id_user}

    def link_desde_widget(self, link_id, usuario):
        """El widget devuelve el id_credential; el link que se guarda lleva delante el id_user del
        usuario que está conectando (lo pone el servidor, así nadie puede colar el de otro)."""
        id_credential = (link_id or "").strip().split(":")[-1]
        if not id_credential:
            raise ErrorProveedor("Syncfy no devolvió el id de la credencial.")
        return f"{self.id_usuario(usuario)}:{id_credential}"

    @staticmethod
    def _partes(link_id):
        id_user, _, id_credential = (link_id or "").partition(":")
        if not (id_user and id_credential):
            raise ErrorProveedor("La conexión no tiene un link válido de Syncfy (id_user:id_credential); vuelve a vincular el banco.")
        return id_user, id_credential

    def cuentas(self, link_id):
        id_user, id_credential = self._partes(link_id)
        datos = self._paginar(id_user, "/v1/accounts", {"id_credential": id_credential})
        return [self._cuenta(a) for a in datos if isinstance(a, dict) and a.get("id_account") and not a.get("is_disable")]

    @staticmethod
    def _cuenta(a):
        sitio = a.get("site") if isinstance(a.get("site"), dict) else {}
        tipo = str(a.get("account_type") or "").strip()
        return CuentaProveedor(
            id=a["id_account"], nombre=limpiar_texto(a.get("name") or tipo or "Cuenta"),
            categoria=TIPOS_CUENTA.get(tipo.lower()) or re.sub(r"\W+", "_", tipo.upper()).strip("_") or "CHECKING_ACCOUNT",
            numero=str(a.get("number") or "").strip(), moneda=a.get("currency") or "MXN",
            saldo=a_decimal(a.get("balance")),
            institucion=sitio.get("organization") or sitio.get("name") or "",
            extra={"account_type": tipo, "site": sitio.get("name"), "id_site": a.get("id_site")},
        )

    def movimientos(self, link_id, desde, cuentas_por_id, hasta=None):
        hasta = hasta or date.today()
        id_user, id_credential = self._partes(link_id)
        self._refrescar(id_user, id_credential)
        params = {"id_credential": id_credential, "dt_transaction_from": _timestamp(desde),
                  "dt_transaction_to": _timestamp(hasta, fin_del_dia=True)}
        filas = []
        for t in self._paginar(id_user, "/v1/transactions", params):
            fila = self._movimiento(t, cuentas_por_id, desde, hasta) if isinstance(t, dict) else None
            if fila is not None:
                filas.append(fila)
        filas.sort(key=lambda f: (f["fecha"], f.get("_orden", 0)))
        for f in filas:
            f.pop("_orden", None)
        return filas

    def _refrescar(self, id_user, id_credential):
        """Le pide a Syncfy que vuelva a entrar al banco por movimientos nuevos. Es asíncrono: lo que
        traiga aparece en esta o en la siguiente sincronización. Solo para credenciales que pueden
        sincronizarse solas (las de token/2FA se actualizan desde el widget) y nunca detiene la
        sincronización si falla (límite de 5 minutos entre pulls, banco en mantenimiento…)."""
        try:
            creds = self._pedir_usuario(id_user, "GET", "/v1/credentials", params={"id_credential": id_credential}) or []
            cred = next((c for c in creds if isinstance(c, dict) and c.get("id_credential") == id_credential), None)
            if cred is None or cred.get("is_twofa") or not cred.get("can_sync", 1):
                return
            self._pedir_usuario(id_user, "PUT", f"/v1/credentials/{id_credential}/pulls")
        except ErrorProveedor as e:
            logger.info("Syncfy no refrescó la credencial %s: %s", id_credential, e)

    @staticmethod
    def _movimiento(t, cuentas_por_id, desde, hasta):
        """Una transacción de Syncfy -> fila de importación, o None si no va (cuenta sin mapear,
        borrada, fuera del periodo, sin monto)."""
        cuenta = cuentas_por_id.get(t.get("id_account"))
        if cuenta is None or t.get("is_deleted") or t.get("is_disable"):
            return None
        fecha = _fecha(t.get("dt_transaction"))
        if fecha is None or not (desde <= fecha <= hasta):
            return None
        monto = a_decimal(t.get("amount"))
        if not monto:
            return None
        descripcion = limpiar_texto(t.get("description") or "")
        fila = normalizar_movimiento(fecha, descripcion, abs(monto), monto > 0, cuenta,
                                     nota=NOTA_PENDIENTE if t.get("is_pending") else "", banco=descripcion)
        fila["_orden"] = int(t.get("dt_transaction") or 0)
        return fila

    def eliminar_link(self, link_id):
        id_user, id_credential = self._partes(link_id)
        self._pedir_usuario(id_user, "DELETE", f"/v1/credentials/{id_credential}")


# ---------------------------------------------------------------- ayudas
def _json(r):
    if not getattr(r, "content", None):
        return None
    try:
        return r.json()
    except ValueError:
        return None


def _mensaje_error(datos, r):
    """Syncfy responde {code, status, errors, message, response}; se juntan message y errors."""
    if isinstance(datos, dict):
        partes = [str(datos["message"])] if datos.get("message") else []
        errores = datos.get("errors")
        if isinstance(errores, list):
            partes.extend(str(e.get("message") or e) if isinstance(e, dict) else str(e) for e in errores)
        elif errores:
            partes.append(str(errores))
        if partes:
            return "; ".join(partes)[:300]
    return (getattr(r, "text", "") or "")[:200] or f"HTTP {r.status_code}"


def _timestamp(dia, fin_del_dia=False):
    """Timestamp UNIX del inicio (o del final) de ese día en la zona de los bancos."""
    return int(datetime.combine(dia, time.max if fin_del_dia else time.min, tzinfo=ZONA_BANCOS).timestamp())


def _fecha(ts):
    try:
        return datetime.fromtimestamp(int(ts), tz=ZONA_BANCOS).date()
    except (TypeError, ValueError, OverflowError, OSError):
        return None
