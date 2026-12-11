# finanzas/services/billing_service.py
from difflib import get_close_matches
import json
import re

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db.models import Q

from ..models import TiendaFacturacion

_CLAVES_META = frozenset([
    'tienda', 'fecha', 'total', 'es_conocida', 'campos_adicionales',
    'tipo_documento', 'confianza_extraccion', 'fecha_emision', 'total_pagado',
    'establecimiento', 'texto_ocr_preview', 'archivo_drive_id', 'nombre_archivo', '_razonamiento',
])

_CARACTERES_PELIGROSOS_PROMPT = re.compile(r'[\r\n\t`#|<>{}\[\]\\]')
_VALIDADOR_URL_HTTPS = URLValidator(schemes=['https'])
MAX_CAMPOS_TIENDA = 25
MAX_LEN_TIENDA = 80
MAX_LEN_CAMPO = 60


def limpiar_nombre_tienda(nombre: str) -> str:
    texto = _CARACTERES_PELIGROSOS_PROMPT.sub(' ', str(nombre or '')).strip().upper()
    texto = re.sub(r'\s{2,}', ' ', texto)
    return texto[:MAX_LEN_TIENDA]


def limpiar_nombre_campo(campo: str) -> str:
    texto = _CARACTERES_PELIGROSOS_PROMPT.sub(' ', str(campo or '')).strip()
    texto = re.sub(r'\s{2,}', ' ', texto)
    return texto[:MAX_LEN_CAMPO]


def limpiar_campos_requeridos(campos) -> list[str]:
    if not isinstance(campos, list):
        raise ValueError("La lista de campos requeridos es inválida.")
    limpios = []
    vistos = set()
    for item in campos[:MAX_CAMPOS_TIENDA]:
        if not isinstance(item, str):
            continue
        limpio = limpiar_nombre_campo(item)
        clave = limpio.lower()
        if limpio and clave not in vistos:
            vistos.add(clave)
            limpios.append(limpio)
    return limpios


def validar_url_portal(url: str | None) -> str:
    texto = (url or '').strip()
    if not texto:
        return ''
    try:
        _VALIDADOR_URL_HTTPS(texto)
    except ValidationError as exc:
        raise ValueError("El portal de facturación debe ser una URL HTTPS válida.") from exc
    return texto[:500]


class BillingService:
    @staticmethod
    def _queryset_visible(user=None):
        """Solo configuraciones del usuario actual o plantillas globales (`propietario=None`), nunca de terceros."""
        if user is not None and getattr(user, 'is_authenticated', True) and getattr(user, 'pk', None):
            return TiendaFacturacion.objects.filter(Q(propietario=user) | Q(propietario__isnull=True))
        return TiendaFacturacion.objects.filter(propietario__isnull=True)

    @staticmethod
    def obtener_exacta(nombre_tienda: str, user=None) -> TiendaFacturacion | None:
        nombre = limpiar_nombre_tienda(nombre_tienda)
        if not nombre:
            return None
        if user is not None and getattr(user, 'pk', None):
            propia = TiendaFacturacion.objects.filter(propietario=user, tienda=nombre).first()
            if propia is not None:
                return propia
        return TiendaFacturacion.objects.filter(propietario__isnull=True, tienda=nombre).first()

    @staticmethod
    def guardar_configuracion_tienda(nombre_tienda: str, campos_seleccionados: list, user=None, url_portal: str = ''):
        nombre = limpiar_nombre_tienda(nombre_tienda)
        if not nombre:
            return None
        campos = limpiar_campos_requeridos(campos_seleccionados)
        portal = validar_url_portal(url_portal)
        propietario = user if (user is not None and getattr(user, 'pk', None)) else None
        obj, _ = TiendaFacturacion.objects.update_or_create(
            propietario=propietario,
            tienda=nombre,
            defaults={
                'campos_requeridos': campos,
                'url_portal': portal,
                'configuracion_finalizada': True,
            },
        )
        return obj

    @staticmethod
    def buscar_tienda_fuzzy(nombre_detectado: str, user=None):
        nombre_detectado = limpiar_nombre_tienda(nombre_detectado)
        if not nombre_detectado:
            return None

        exacta = BillingService.obtener_exacta(nombre_detectado, user=user)
        if exacta is not None:
            return exacta

        correcciones = {
            "SIMITLA": "FARMACIAS SIMILARES",
            "SIMILARES": "FARMACIAS SIMILARES",
            "FARMACIAS SIMITLA": "FARMACIAS SIMILARES",
            "MCDONALDS": "MCDONALD'S",
            "MCDONALD´S": "MCDONALD'S",
            "0XX0": "OXXO",
            "WAL MART": "WALMART",
            "WAL-MART": "WALMART",
            "STARBUCKS COFFEE": "STARBUCKS",
        }

        if nombre_detectado in correcciones:
            nombre_corregido = correcciones[nombre_detectado]
            exacta_corr = BillingService.obtener_exacta(nombre_corregido, user=user)
            if exacta_corr is not None:
                return exacta_corr
            nombre_detectado = nombre_corregido

        palabras_ruido = ["FARMACIAS", "TIENDA", "SUPERMERCADO", "RESTAURANTE", "S.A. DE C.V.", "SA DE CV", "SUCURSAL"]
        nombre_limpio = nombre_detectado
        for p in palabras_ruido:
            nombre_limpio = nombre_limpio.replace(p, "").strip()

        qs_visible = BillingService._queryset_visible(user=user)
        inicial = nombre_limpio[0] if nombre_limpio else ""
        if inicial:
            candidatos_qs = qs_visible.filter(tienda__istartswith=inicial)
            if candidatos_qs.count() < 5 and nombre_limpio.split():
                primera_palabra = nombre_limpio.split()[0]
                candidatos_qs = qs_visible.filter(tienda__icontains=primera_palabra)
            nombres_tiendas = list(dict.fromkeys(candidatos_qs.values_list('tienda', flat=True)))
        else:
            nombres_tiendas = []

        if nombres_tiendas:
            coincidencias = get_close_matches(nombre_detectado, nombres_tiendas, n=1, cutoff=0.8)
            if coincidencias:
                return BillingService.obtener_exacta(coincidencias[0], user=user)

            if nombre_limpio and nombre_limpio != nombre_detectado:
                coincidencias_limpias = get_close_matches(nombre_limpio, nombres_tiendas, n=1, cutoff=0.8)
                if coincidencias_limpias:
                    return BillingService.obtener_exacta(coincidencias_limpias[0], user=user)

        return None

    @staticmethod
    def procesar_datos_facturacion(datos_json: dict, user=None) -> dict:
        tienda_detectada = limpiar_nombre_tienda(
            datos_json.get('tienda') or datos_json.get('establecimiento') or 'DESCONOCIDO'
        ) or 'DESCONOCIDO'
        config_tienda = BillingService.buscar_tienda_fuzzy(tienda_detectada, user=user)

        es_conocida = config_tienda.configuracion_finalizada if config_tienda else False
        tienda_nombre = config_tienda.tienda if config_tienda else tienda_detectada
        campos_requeridos = config_tienda.campos_requeridos if config_tienda else []
        try:
            url_portal = validar_url_portal(config_tienda.url_portal) if config_tienda else None
        except ValueError:
            url_portal = None

        campos_encontrados = datos_json.get('campos_adicionales') or datos_json
        datos_para_cliente = {}
        campos_faltantes = []

        if campos_requeridos:
            for campo in campos_requeridos:
                valor = (
                    campos_encontrados.get(campo)
                    or campos_encontrados.get(campo.lower())
                    or campos_encontrados.get(campo.replace(' ', '_').lower())
                    or campos_encontrados.get(campo.upper())
                )
                if valor:
                    datos_para_cliente[campo] = valor
                else:
                    campos_faltantes.append(campo)
        else:
            for k, v in campos_encontrados.items():
                if k not in _CLAVES_META and isinstance(v, (str, int, float)) and v:
                    datos_para_cliente[k] = v

        campos_en_config = set(datos_para_cliente.keys()) | set(campos_faltantes)
        campos_extra_detectados = {}
        for k, v in campos_encontrados.items():
            if k not in _CLAVES_META and k not in campos_en_config and isinstance(v, (str, int, float)) and v:
                campos_extra_detectados[k] = v

        return {
            'tienda': tienda_nombre,
            'tienda_original': tienda_detectada if tienda_detectada != tienda_nombre else None,
            'es_conocida': es_conocida,
            'url_portal': url_portal or None,
            'datos_para_cliente': datos_para_cliente,
            'campos_faltantes': campos_faltantes,
            'campos_extra_detectados': campos_extra_detectados,
            'raw_json': datos_json,
        }

    @staticmethod
    def preparar_contexto_para_gemini(texto_ticket: str, user=None) -> str:
        qs = BillingService._queryset_visible(user=user)
        por_nombre: dict[str, TiendaFacturacion] = {}
        # Primero globales, después las del usuario (ganan sobre la global para ese mismo usuario)
        for t in qs.order_by('propietario_id'):
            nombre_seguro = limpiar_nombre_tienda(t.tienda)
            if nombre_seguro:
                por_nombre[nombre_seguro] = t

        if not por_nombre:
            return "No hay tiendas conocidas configuradas. Extrae los datos estándar."

        contexto_str = "### BASE DE DATOS DE TIENDAS CONOCIDAS (USAR ESTOS NOMBRES EXACTOS):\n"
        for nombre_seguro, t in list(por_nombre.items())[:100]:
            try:
                campos_seguros = limpiar_campos_requeridos(t.campos_requeridos or [])
            except ValueError:
                campos_seguros = []
            campos_json = json.dumps(campos_seguros, ensure_ascii=False)
            contexto_str += f"- ID: '{nombre_seguro}' | REQUIERE EXTRACCIÓN DE: {campos_json}\n"

        return contexto_str
