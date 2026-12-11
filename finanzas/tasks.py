import time
import logging
from datetime import datetime, date, timedelta
from PIL import Image
from io import BytesIO
from decimal import Decimal, InvalidOperation
from dateutil.parser import parse as dateutil_parse, ParserError
from django.db.models import F
from .utils import parse_date_safely
from celery import shared_task, group
from celery.exceptions import Retry
from celery.result import GroupResult
from google.api_core.exceptions import ResourceExhausted
from django.conf import settings
from django.contrib.auth.models import User
from .services import GoogleDriveService, StockPriceService, TransactionService, InvestmentService, get_gemini_service, ExchangeRateService, MistralOCRService, BillingService
from .services.integration_service import escape_drive_query_literal
from . import planes
from .models import (Deuda, AmortizacionPendiente, Factura, HistorialReciboServicio, Presupuesto,
                     PortfolioHistory, inversiones, Cuenta, registro_transacciones)

logger = logging.getLogger(__name__)

# Protección contra decompression bombs en imágenes maliciosas
Image.MAX_IMAGE_PIXELS = 25_000_000

PREFIJOS_GRUPO_PERMITIDOS = (
    'finanzas.tasks.process_single_ticket-',
    'finanzas.tasks.process_single_inversion-',
    'finanzas.tasks.process_single_amortization-',
    'finanzas.tasks.process_single_invoice-',
    'finanzas.tasks.process_single_utility_bill-',
)


def _clave_dueno_tarea(task_id: str) -> str:
    return f"tarea-dueno-{task_id}"


def registrar_dueno_tarea(task_id: str, user_id: int, request=None) -> None:
    """Registra la propiedad `task_id -> user_id` en caché, sesión HTTP y backend de Celery."""
    if not task_id or not user_id:
        return
    from django.core.cache import cache
    clave = _clave_dueno_tarea(task_id)
    cache.set(clave, str(int(user_id)), timeout=86400)
    if request is not None and hasattr(request, 'session'):
        propias = list(request.session.get('mis_tareas_celery', []))
        if task_id not in propias:
            propias.append(task_id)
            request.session['mis_tareas_celery'] = propias[-30:]
    if not getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
        from config.celery import app
        try:
            app.backend.set(clave, str(int(user_id)).encode('utf-8'))
        except Exception:
            pass


def es_dueno_tarea(task_id: str, user_id: int, request=None) -> bool:
    """Comprueba que `task_id` haya sido iniciada por `user_id`."""
    if not task_id or not user_id:
        return False
    uid_str = str(int(user_id))
    if request is not None and hasattr(request, 'session'):
        if task_id in (request.session.get('mis_tareas_celery') or []):
            return True
    from django.core.cache import cache
    clave = _clave_dueno_tarea(task_id)
    en_cache = cache.get(clave)
    if en_cache is not None:
        return str(en_cache).strip() == uid_str
    if not getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
        from config.celery import app
        try:
            raw = app.backend.get(clave)
            if raw is not None:
                texto = raw.decode('utf-8') if isinstance(raw, (bytes, bytearray)) else str(raw)
                return texto.strip() == uid_str
        except Exception:
            pass
    return False


def es_dueno_grupo(group_id: str, user_id: int) -> bool:
    """Comprueba que el `group_id` determinista (`<tarea>-<uid>`) corresponda a `user_id`."""
    if not group_id or not user_id:
        return False
    sufijo = f"-{int(user_id)}"
    return group_id.endswith(sufijo) and group_id.startswith(PREFIJOS_GRUPO_PERMITIDOS)

def load_and_optimize_image(file_content, max_width: int = 1024, quality: int = 80) -> bytes:
    """Reduce el tamaño y comprime la imagen para agilizar la llamada a la IA."""
    image = Image.open(file_content).convert("RGB")
    if image.width > max_width:
        ratio = max_width / float(image.width)
        new_height = int(image.height * ratio)
        image = image.resize((max_width, new_height))
    buffer = BytesIO()
    image.save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()

def _get_optimized_file_data(gdrive_service, file_id: str, mime_type: str) -> bytes:
    """Descarga y optimiza el archivo de Drive si es imagen."""
    file_content = gdrive_service.get_file_content(file_id)
    return load_and_optimize_image(file_content) if 'image' in mime_type else file_content.getvalue()

def _get_files_from_drive_folder(user, folder_name: str, mimetypes=None):
    """Obtiene la lista de archivos de una carpeta específica de Drive."""
    gdrive_service = GoogleDriveService(user)
    if mimetypes is None:
        mimetypes = ['image/jpeg', 'image/png', 'application/pdf']
    return gdrive_service.list_files_in_folder(folder_name=folder_name, mimetypes=mimetypes)

def _clave_lote(gid):
    return f"lote-vence-{gid}"


def _lote_vigente(app, gid):
    """¿El lote guardado bajo `gid` sigue dentro de su plazo? Sin marca (expiró, el worker murió a medio
    lote, o el backend no la soporta) se da por perdido y se vuelve a lanzar: un grupo cuyas subtareas
    nunca terminan jamás se reporta "listo", y antes bloqueaba todos los clics siguientes del usuario."""
    try:
        marca = app.backend.get(_clave_lote(gid))
        return marca is not None and float(marca) > time.time()
    except Exception:
        return False


def _marcar_lote(app, gid, n_archivos):
    """Plazo del lote: un minuto por archivo (la espera entre archivos + la lectura de la IA), mínimo 30 min."""
    try:
        app.backend.set(_clave_lote(gid), str(time.time() + max(1800, n_archivos * 60)).encode())
    except Exception:
        logger.warning("No pude guardar el plazo del lote %s; el siguiente clic lo relanzará.", gid)


def olvidar_lote(gid):
    """Al cancelar: borra la marca para que el siguiente clic lance un lote nuevo."""
    from config.celery import app
    try:
        app.backend.delete(_clave_lote(gid))
    except Exception:
        pass


# Segundos entre un archivo y el siguiente al mandarlos a la IA. 5 s = 12 por minuto, dentro del límite
# del plan gratuito de Gemini (15/min); con plan de pago puede bajarse en settings (IA_SEGUNDOS_ENTRE_ARCHIVOS).
SEGUNDOS_ENTRE_ARCHIVOS = getattr(settings, 'IA_SEGUNDOS_ENTRE_ARCHIVOS', 5)


def _lanzar_grupo(tarea, archivos, *args):
    """Una subtarea por archivo, espaciadas SEGUNDOS_ENTRE_ARCHIVOS (límite de la API); devuelve el id del
    grupo para el progreso. El id del grupo es fijo por tarea y usuario (args[0]): si ese lote sigue
    corriendo (y dentro de su plazo), el clic se pega al lote en curso en vez de volver a mandar los
    mismos archivos a la IA."""
    gid = f"{tarea.name}-{args[0]}"
    en_curso = GroupResult.restore(gid)
    if en_curso is not None and not en_curso.ready() and _lote_vigente(tarea.app, gid):
        return {'status': 'STARTED', 'task_group_id': gid, 'total_tasks': len(en_curso)}
    # Cuota del plan: reserva atómica con select_for_update para evitar carreras concurrentes.
    usuario = User.objects.get(id=args[0])
    asignados = planes.reservar_documentos(usuario, len(archivos))
    if asignados <= 0:
        return {'status': 'SIN_CUOTA', 'message': planes.mensaje_sin_cuota(usuario)}
    archivos = archivos[:asignados]
    job = group(tarea.s(*args, item['id'], item['name'], item['mimeType']).set(countdown=i * SEGUNDOS_ENTRE_ARCHIVOS)
                for i, item in enumerate(archivos))
    result_group = job.apply_async(task_id=gid)  # en un group, task_id se usa como id del grupo
    result_group.save()
    _marcar_lote(tarea.app, gid, len(archivos))
    return {'status': 'STARTED', 'task_group_id': result_group.id, 'total_tasks': len(archivos)}

def _build_user_context(user) -> str:
    cuentas = Cuenta.objects.filter(propietario=user)
    lista_cuentas_str = ", ".join([f"'{c.nombre}' (Terminación: {c.terminacion or 'N/A'})" for c in cuentas])
    categorias = list(registro_transacciones.objects.filter(propietario=user).values_list('categoria', flat=True).distinct()[:20])
    return f"Cuentas disponibles del usuario: [{lista_cuentas_str}]. Categorías conocidas del usuario: {categorias}."

@shared_task(bind=True, max_retries=3, default_retry_delay=60)
def process_single_ticket(self, user_id: int, file_id: str, file_name: str, mime_type: str):
    """Procesa un único ticket: extrae datos con Gemini y lo guarda como pendiente."""
    try:
        user = User.objects.get(id=user_id)
        file_data = _get_optimized_file_data(GoogleDriveService(user), file_id, mime_type)
        contexto_usuario = _build_user_context(user)
        
        extracted_data = get_gemini_service().extract_data(
            prompt_name="tickets",
            file_data=file_data,
            mime_type=mime_type,
            context=contexto_usuario
        )
        
        if isinstance(extracted_data, list):
            extracted_data = extracted_data[0] if extracted_data else {}

        if extracted_data.get("error"):
            if extracted_data.get("transitorio") and self.request.retries < self.max_retries:
                # La API estuvo lenta/saturada: lo volvemos a intentar en un minuto en vez de darlo por perdido.
                raise self.retry(countdown=60)
            return {'status': 'FAILURE', 'file_name': file_name,
                    'error': extracted_data.get('raw_response') or extracted_data.get('error') or 'Error desconocido'}

        TransactionService().create_pending_transaction(user, extracted_data)
        return {'status': 'SUCCESS', 'file_name': file_name}
    except Retry:
        raise
    except Exception as e:
        self.retry(exc=e)
        return {'status': 'FAILURE', 'file_name': file_name, 'error': str(e)}

@shared_task
def process_drive_tickets(user_id: int):
    """Busca tickets en Drive y lanza tareas paralelas."""
    try:
        user = User.objects.get(id=user_id)
        files_to_process = _get_files_from_drive_folder(user, "Tickets de Compra")

        if not files_to_process:
            return {'status': 'NO_FILES', 'message': 'No se encontraron nuevos tickets.'}

        return _lanzar_grupo(process_single_ticket, files_to_process, user.id)
    except Exception as e:
        return {'status': 'ERROR', 'message': str(e)}

def _calculate_investment_metrics(extracted_data: dict) -> dict:
    try:
        cantidad = Decimal(str(extracted_data.get("cantidad_titulos", 0)))
        precio_orig = Decimal(str(extracted_data.get("precio_por_titulo", 0)))
    except InvalidOperation:
        raise ValueError('Datos numéricos inválidos de Gemini')

    fecha = parse_date_safely(extracted_data.get("fecha_compra") or extracted_data.get("fecha"))
    rate = ExchangeRateService().get_usd_mxn_rate(fecha)
    precio_actual_usd = StockPriceService().get_current_price(extracted_data.get('emisora_ticker', ''))
    
    if precio_actual_usd is None:
        precio_actual_usd = precio_orig if extracted_data.get("moneda") == "USD" else (precio_orig / rate if rate else None)

    if precio_actual_usd is None:
        raise ValueError('No se pudo obtener el precio actual ni el tipo de cambio')

    precio_usd = precio_orig
    if extracted_data.get("moneda") == "MXN":
        if not rate:
            raise ValueError('Tipo de cambio no disponible para conversión de MXN')
        precio_usd = precio_orig / rate

    costo_total = cantidad * precio_usd
    valor_actual = cantidad * precio_actual_usd
    
    return {
        'fecha_compra': extracted_data.get('fecha_compra'),
        'emisora_ticker': extracted_data.get('emisora_ticker'),
        'nombre_activo': extracted_data.get('nombre_activo'),
        'cantidad_titulos': str(cantidad),
        'precio_por_titulo': str(precio_usd),
        'costo_total_adquisicion': str(costo_total),
        'valor_actual_mercado': str(valor_actual),
        'ganancia_perdida_no_realizada': str(valor_actual - costo_total),
        'tipo_cambio': str(rate) if rate is not None else None,
        'moneda': "USD"
    }

@shared_task(bind=True, max_retries=3, default_retry_delay=60)
def process_single_inversion(self, user_id: int, file_id: str, file_name: str, mime_type: str):
    """Procesa una inversión y crea el registro correspondiente."""
    try:
        if mime_type not in ('image/jpeg', 'image/png', 'application/pdf'):
            return {'status': 'UNSUPPORTED', 'file_name': file_name, 'error': 'Unsupported file type'}
            
        user = User.objects.get(id=user_id)
        file_data = _get_optimized_file_data(GoogleDriveService(user), file_id, mime_type)

        extracted_data = get_gemini_service().extract_data(
            prompt_name="inversion",
            file_data=file_data,
            mime_type=mime_type
        )
        
        if isinstance(extracted_data, list):
            extracted_data = extracted_data[0] if extracted_data else {}
            
        valores = _calculate_investment_metrics(extracted_data)
        InvestmentService().create_pending_investment(user, valores)

        return {'status': 'SUCCESS', 'file_name': file_name}

    except ConnectionError as e:
        self.update_state(state='FAILURE', meta=str(e))
        return {'status': 'FAILURE', 'file_name': file_name, 'error': 'ConnectionError'}
    except Exception as e:
        self.retry(exc=e)
        return {'status': 'FAILURE', 'file_name': file_name, 'error': str(e)}

@shared_task
def process_drive_investments(user_id):
    """Tarea para procesar TODOS los archivos de la carpeta 'Inversiones'."""
    try:
        user = User.objects.get(id=user_id)
        files_to_process = _get_files_from_drive_folder(user, "Inversiones")

        if not files_to_process:
            return {'status': 'NO_FILES', 'message': 'No se encontraron nuevos tickets.'}

        return _lanzar_grupo(process_single_inversion, files_to_process, user.id)
    except Exception as e:
        return {'status': 'ERROR', 'message': str(e)}

@shared_task(bind=True, max_retries=3, default_retry_delay=60)
def process_single_amortization(self, user_id: int, deuda_id: int, file_id: str, file_name: str, mime_type: str):
    """Procesa un único archivo de tabla de amortización."""
    try:
        if mime_type not in ('image/jpeg', 'image/png', 'application/pdf'):
            return {'status': 'UNSUPPORTED', 'file_name': file_name}
            
        user = User.objects.get(id=user_id)
        deuda = Deuda.objects.get(id=deuda_id, propietario=user)
        file_data = _get_optimized_file_data(GoogleDriveService(user), file_id, mime_type)
        
        extracted_data = get_gemini_service().extract_data(
            prompt_name="deudas",
            file_data=file_data,
            mime_type=mime_type
        )

        AmortizacionPendiente.objects.create(
            propietario=user,
            deuda=deuda,
            datos_json=extracted_data,
            nombre_archivo=file_name,
            estado='pendiente'
        )

        return {'status': 'SUCCESS', 'file_name': file_name}

    except Deuda.DoesNotExist:
        return {'status': 'FAILURE', 'file_name': file_name, 'error': f'No se encontró la deuda con ID {deuda_id}'}
    except Exception as e:
        self.retry(exc=e)
        return {'status': 'FAILURE', 'file_name': file_name, 'error': str(e)}

@shared_task
def process_drive_amortizations(user_id: int, deuda_id: int):
    """Busca tablas de amortización en Drive que coincidan con la deuda."""
    try:
        user = User.objects.get(id=user_id)
        try:
            deuda = Deuda.objects.get(id=deuda_id, propietario=user)
        except Deuda.DoesNotExist:
            return {'status': 'ERROR', 'message': 'La deuda especificada no fue encontrada.'}

        todos_los_archivos = _get_files_from_drive_folder(user, "Tablas de Amortizacion")
        
        if not todos_los_archivos:
            return {'status': 'NO_FILES', 'message': 'No se encontraron archivos en la carpeta.'}

        files_to_process = [f for f in todos_los_archivos if deuda.nombre.lower() in f['name'].lower()]

        if not files_to_process:
            return {'status': 'NO_FILES', 'message': f"No se encontraron archivos que coincidan con el nombre '{deuda.nombre}'."}

        return _lanzar_grupo(process_single_amortization, files_to_process, user.id, deuda_id)
    except Exception as e:
        return {'status': 'ERROR', 'message': str(e)}

def _is_bank_transfer(text: str) -> bool:
    """Valida rápidamente si el texto corresponde a una transferencia bancaria."""
    text_upper = text.upper()
    bank_words = ["TRANSFERENCIA", "SPEI", "CLAVE DE RASTREO", "CUENTA ORIGEN", "CUENTA DESTINO", "FOLIO DE AUTORIZACIÓN", "REFERENCIA NUMÉRICA", "REFERENCIA NUMERICA"]
    return any(word in text_upper for word in bank_words) and "TICKET" not in text_upper and "FACTURA" not in text_upper

def _normalize_store_name(datos_extraidos: dict, user=None) -> str:
    """Obtiene y normaliza el nombre de la tienda."""
    nombre_ia = (datos_extraidos.get("tienda") or datos_extraidos.get("establecimiento") or "DESCONOCIDO").upper().strip()
    
    if datos_extraidos.get("es_conocida", False):
        logger.info(f"Tienda reconocida por IA: {nombre_ia}")
        return nombre_ia
        
    tienda_obj = BillingService.buscar_tienda_fuzzy(nombre_ia, user=user)
    if tienda_obj:
        logger.info(f"Tienda normalizada por Fuzzy: {nombre_ia} -> {tienda_obj.tienda}")
        return tienda_obj.tienda
        
    logger.info(f"Tienda nueva detectada: {nombre_ia}")
    return nombre_ia

@shared_task(bind=True, max_retries=2, default_retry_delay=10)
def process_single_invoice(self, user_id: int, file_id: str, file_name: str, mime_type: str):
    """Procesa un ticket para FACTURACIÓN."""
    try:
        user = User.objects.get(id=user_id)
        file_bytes = GoogleDriveService(user).get_file_content(file_id).getvalue()

        ocr_result = MistralOCRService().get_text_from_image(file_bytes, mime_type)
        if "error" in ocr_result:
            return {'status': 'FAILURE', 'file_name': file_name, 'error': f"Mistral: {ocr_result['error']}"}
            
        texto_ticket = ocr_result['text_content']

        if _is_bank_transfer(texto_ticket):
            return {'status': 'SKIPPED', 'file_name': file_name, 'reason': 'Parece transferencia bancaria, ignorado en facturación.'}

        contexto_str = BillingService.preparar_contexto_para_gemini(texto_ticket, user=user)
        
        try:
            datos_extraidos = get_gemini_service().extract_from_text(
                prompt_name="facturacion_from_text_with_context", 
                text=texto_ticket, 
                context=contexto_str
            )
        except ResourceExhausted:
            logger.warning(f"Rate Limit en Gemini para {file_name}. Pausando...")
            return {'status': 'THROTTLED', 'file_name': file_name, 'error': 'Cuota de Gemini excedida (15 RPM).'}
        except Exception as e:
             return {'status': 'FAILURE', 'file_name': file_name, 'error': f"Gemini Error: {str(e)}"}

        if not datos_extraidos:
             return {'status': 'FAILURE', 'file_name': file_name, 'error': 'JSON vacío de Gemini'}

        if isinstance(datos_extraidos, list):
            datos_extraidos = datos_extraidos[0] if datos_extraidos else {}

        if datos_extraidos.get("es_transferencia", False):
             return {'status': 'SKIPPED', 'file_name': file_name, 'reason': 'Gemini detectó que es una transferencia o pago de servicios.'}

        tienda_final = _normalize_store_name(datos_extraidos, user=user)

        payload_facturacion = datos_extraidos.get("campos_adicionales", {})
        payload_facturacion['tienda'] = tienda_final
        payload_facturacion['es_conocida'] = True 

        Factura.objects.create(
            propietario=user,
            tienda=tienda_final,
            fecha_emision=parse_date_safely(datos_extraidos.get("fecha")),
            total=Decimal(str(datos_extraidos.get("total", 0))),
            datos_facturacion=payload_facturacion,
            archivo_drive_id=file_id,
            estado='pendiente' 
        )

        return {'status': 'SUCCESS', 'file_name': file_name, 'tienda': tienda_final, 'es_conocida': True, 'mensaje': f"Tienda vinculada: {tienda_final}"}

    except Exception as e:
        logger.error(f"Error fatal procesando {file_name}: {e}")
        return {'status': 'FAILURE', 'file_name': file_name, 'error': str(e)}

@shared_task
def process_drive_for_invoices(user_id: int):
    """Tarea Maestra: Busca archivos y lanza los workers (exclusivo del plan Pro)."""
    try:
        user = User.objects.get(id=user_id)
        if not planes.puede_facturar(user):
            return {'status': 'SIN_PLAN', 'message': 'La facturación CFDI es exclusiva del plan Pro.'}
        files_to_process = _get_files_from_drive_folder(user, "Tickets de Compra")

        if not files_to_process:
            return {'status': 'NO_FILES', 'message': 'No se encontraron nuevos tickets.'}

        return _lanzar_grupo(process_single_invoice, files_to_process, user.id)

    except Exception as e:
        return {'status': 'ERROR', 'message': str(e)}

def _parse_optional_date(valor) -> date | None:
    if not valor or not isinstance(valor, str):
        return None
    texto = valor.strip()
    if not texto or texto.lower() == 'null':
        return None
    try:
        return date.fromisoformat(texto[:10])
    except ValueError:
        try:
            return dateutil_parse(texto, dayfirst=True).date()
        except (ParserError, ValueError, OverflowError):
            return None


def _parse_utility_bill_data(datos: dict) -> tuple:
    fecha_obj = _parse_optional_date(datos.get('fecha_emision'))
    if fecha_obj is None:
        limite = _parse_optional_date(datos.get('fecha_limite_pago'))
        if limite is not None:
            fecha_obj = limite - timedelta(days=12)

    try:
        monto = float(datos.get('monto_total', 0))
    except (ValueError, TypeError):
        monto = 0.0

    return fecha_obj, monto

@shared_task(bind=True, max_retries=3, default_retry_delay=60)
def process_single_utility_bill(self, user_id: int, presupuesto_id: int, file_id: str, file_name: str, mime_type: str):
    """Procesa un recibo de servicio usando Mistral y Gemini."""
    try:
        user = User.objects.get(id=user_id)
        presupuesto = Presupuesto.objects.get(id=presupuesto_id, propietario=user)
        file_data = _get_optimized_file_data(GoogleDriveService(user), file_id, mime_type)
        
        datos = get_gemini_service().extract_data(
            prompt_name="recibo_servicio",
            file_data=file_data,
            mime_type="application/pdf" if mime_type == "application/pdf" else "image/jpeg"
        )
        
        if isinstance(datos, list):
            datos = datos[0] if datos else {}
            
        if datos.get("error"):
            return {'status': 'FAILURE', 'file_name': file_name, 'error': datos.get('error')}
            
        fecha_obj, monto = _parse_utility_bill_data(datos)
            
        HistorialReciboServicio.objects.create(
            propietario=user,
            presupuesto=presupuesto,
            fecha_emision=fecha_obj,
            monto_total=monto,
            datos_json=datos,
            archivo_drive_id=file_id
        )

        # Reflejar el recibo más reciente (por fecha) como monto real del presupuesto.
        # ponytail: gana el de fecha_emision más nueva, no el último del lote.
        ultimo = (HistorialReciboServicio.objects
                  .filter(presupuesto=presupuesto)
                  .order_by(F('fecha_emision').desc(nulls_last=True), '-id').first())
        if ultimo:
            presupuesto.monto_real = ultimo.monto_total
            presupuesto.save(update_fields=['monto_real'])

        return {'status': 'SUCCESS', 'file_name': file_name}
    except Exception as e:
        self.retry(exc=e)
        return {'status': 'FAILURE', 'file_name': file_name, 'error': str(e)}

def carpeta_recibos(drive_service, categoria_lower: str) -> list:
    """Archivos de Drive en Recibos/<categoria>. ValueError si falta alguna de las carpetas."""
    query_recibos = "mimeType='application/vnd.google-apps.folder' and trashed=false and (name='recibos' or name='Recibos' or name='RECIBOS')"
    carpetas = drive_service.service.files().list(q=query_recibos, spaces='drive', fields='files(id)').execute().get('files', [])
    if not carpetas:
        raise ValueError("No se encontró la carpeta 'Recibos' en tu Google Drive. Asegúrate de crearla.")
        
    carpeta_id = escape_drive_query_literal(carpetas[0]['id'])
    cat_low_q = escape_drive_query_literal(categoria_lower)
    cat_title_q = escape_drive_query_literal(categoria_lower.capitalize())
    cat_upper_q = escape_drive_query_literal(categoria_lower.upper())
    query_sub = (
        f"mimeType='application/vnd.google-apps.folder' and '{carpeta_id}' in parents "
        f"and trashed=false and (name='{cat_low_q}' or name='{cat_title_q}' or name='{cat_upper_q}')"
    )

    subcarpetas = drive_service.service.files().list(q=query_sub, spaces='drive', fields='files(id)').execute().get('files', [])
    if not subcarpetas:
        raise ValueError(f"Se encontró la carpeta 'Recibos', pero no la subcarpeta '{categoria_lower}'. Asegúrate de crearla.")

    sub_id = escape_drive_query_literal(subcarpetas[0]['id'])
    return drive_service.service.files().list(
        q=f"'{sub_id}' in parents and trashed=false",
        fields="files(id, name, mimeType)"
    ).execute().get('files', [])

@shared_task
def process_drive_utility_bills(user_id: int, presupuesto_id: int, categoria_lower: str):
    """Busca y procesa recibos de servicio en Drive."""
    try:
        user = User.objects.get(id=user_id)
        drive_service = GoogleDriveService(user)
        
        try:
            archivos = carpeta_recibos(drive_service, categoria_lower)
        except ValueError as ve:
            return {'status': 'NO_FILES', 'message': str(ve)}
            
        if not archivos:
            return {'status': 'NO_FILES', 'message': 'No hay archivos para analizar en la carpeta.'}
            
        files_to_process = [
            a for a in archivos 
            if (a['mimeType'].startswith('image/') or a['mimeType'] == 'application/pdf') 
            and not HistorialReciboServicio.objects.filter(propietario=user, archivo_drive_id=a['id']).exists()
        ]
                
        if not files_to_process:
            return {'status': 'NO_FILES', 'message': 'No hay recibos nuevos por procesar.'}
            
        return _lanzar_grupo(process_single_utility_bill, files_to_process, user.id, presupuesto_id)
    except Exception as e:
        return {'status': 'ERROR', 'message': str(e)}

@shared_task
def update_user_portfolio_history(user_id: int):
    """Calcula y almacena el historial diario del portafolio para un usuario específico."""
    try:
        user = User.objects.get(id=user_id)
        
        # 1. Precios actuales primero, para que la tabla coincida con la gráfica
        price_service = StockPriceService()
        consultados = set()
        for inv in inversiones.objects.filter(propietario=user):
            if not inv.emisora_ticker:
                continue
            new_price = price_service.get_current_price(inv.emisora_ticker)
            if new_price is None:
                continue
            inv.precio_actual_titulo = Decimal(str(new_price))
            inv.save()
            if inv.emisora_ticker not in consultados:  # los repetidos salen de la caché
                consultados.add(inv.emisora_ticker)
                time.sleep(5)  # límite del plan gratuito de la API

        # 2. Historial diario
        registros = guardar_historial_portafolio(user)
        if not registros:
            return {'status': 'NO_DATA', 'message': f'No hay inversiones para el usuario {user.username}.'}
        return {'status': 'SUCCESS', 'records': registros}
    except Exception as e:
        logger.error(f"Error actualizando historial de portafolio para user {user_id}: {e}")
        return {'status': 'ERROR', 'message': str(e)}

def guardar_historial_portafolio(user) -> int:
    """Recalcula y reemplaza el historial diario del portafolio. Devuelve cuántos días guardó."""
    historial = InvestmentService.calculate_daily_portfolio_history(user)
    PortfolioHistory.objects.filter(usuario=user).delete()
    PortfolioHistory.objects.bulk_create(PortfolioHistory(usuario=user, **dia) for dia in historial)
    return len(historial)
