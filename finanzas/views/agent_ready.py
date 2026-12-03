import json
from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt

from .. import planes
from ..context_processors import build_base_url


MCP_SERVER_NAME = "mx.prismavault/mcp"
MCP_SERVER_TITLE = "Prisma Vault MCP Server"
MCP_SERVER_VERSION = "1.0.0"
MCP_PROTOCOL_VERSION = "2025-11-25"


def _parse_accept_q(accept_header: str, target_mime: str) -> float:
    """Devuelve el factor q explícito de un MIME type en la cabecera Accept (-1 si no aparece)."""
    best = -1.0
    for raw_part in accept_header.split(','):
        part = raw_part.strip()
        if not part:
            continue
        segments = [s.strip() for s in part.split(';')]
        mime = segments[0].lower()
        if mime != target_mime:
            continue
        q = 1.0
        for param in segments[1:]:
            if param.lower().startswith('q='):
                try:
                    q = float(param[2:])
                except ValueError:
                    q = 0.0
        if q > best:
            best = q
    return best


def wants_markdown(request) -> bool:
    """Determina si el cliente pidió explícitamente una representación en Markdown."""
    fmt = (request.GET.get('format') or '').strip().lower()
    if fmt in ('md', 'markdown'):
        return True
    accept = request.headers.get('Accept', '')
    if not accept:
        return False
    md_q = max(
        _parse_accept_q(accept, 'text/markdown'),
        _parse_accept_q(accept, 'text/x-markdown'),
    )
    if md_q <= 0:
        return False
    html_q = _parse_accept_q(accept, 'text/html')
    return md_q >= html_q


def _planes_markdown_lines() -> list[str]:
    lines = []
    for info in planes.PLANES.values():
        cfdi_txt = "Incluye facturación CFDI automática." if info['cfdi'] else "Sin facturación CFDI."
        if info['mensual'] == 0:
            precio = "$0 MXN/mes (gratis para siempre)"
        else:
            precio = f"${info['mensual']} MXN/mes o ${info['anual']:,} MXN/año"
        lines.append(
            f"- **Plan {info['nombre']}** ({precio}): {info['docs_mes']} documentos con IA al mes. "
            f"{info['resumen']}. {cfdi_txt}"
        )
    return lines


def render_page_markdown(request, page_key: str) -> HttpResponse:
    base_url = build_base_url(request)
    email = getattr(settings, 'PUBLIC_CONTACT_EMAIL', 'soporte@prismavault.mx')
    same_as = list(getattr(settings, 'PUBLIC_SAME_AS', ['https://www.tiktok.com/@prismavault6']))
    planes_md = "\n".join(_planes_markdown_lines())
    social_md = "\n".join(f"- {url}" for url in same_as)

    nav_md = (
        f"## Enlaces principales\n\n"
        f"- [Inicio]({base_url}{reverse('home')})\n"
        f"- [Acerca de Prisma Vault]({base_url}{reverse('about')})\n"
        f"- [Contacto]({base_url}{reverse('contact')})\n"
        f"- [Crear cuenta gratis]({base_url}{reverse('registro_usuarios')})\n"
        f"- [Iniciar sesión]({base_url}{reverse('login')})\n"
        f"- [Política de Privacidad]({base_url}{reverse('privacy_policy')})\n"
        f"- [Condiciones del Servicio]({base_url}{reverse('terms_of_service')})\n"
        f"- [Guía para agentes (llms.txt)]({base_url}{reverse('llms_txt')})\n"
        f"- [MCP Server Card]({base_url}{reverse('mcp_server_card')})\n"
    )

    if page_key == 'about':
        content = (
            f"# Acerca de Prisma Vault\n\n"
            f"Prisma Vault es una plataforma web mexicana diseñada para personas, profesionistas "
            f"independientes y negocios que buscan claridad contable sin captura manual.\n\n"
            f"## Qué resolvemos\n\n"
            f"- **Libro mayor de partida doble simplificada**: cuentas de efectivo, débito, ahorro, "
            f"inversión, tarjetas de crédito y préstamos con saldos conciliables contra el banco.\n"
            f"- **Extracción con IA desde Google Drive**: procesa tickets de compra, recibos de servicios, "
            f"comprobantes de inversión y tablas de amortización sin almacenar permanentemente tus archivos.\n"
            f"- **Importación bancaria y CSV**: concilia estados de cuenta y movimientos bancarios en México.\n"
            f"- **Inversiones y presupuestos**: seguimiento diario del portafolio y pronóstico de recibos.\n"
            f"- **Facturación CFDI**: disponible en el plan Pro.\n\n"
            f"## Planes y precios (MXN)\n\n{planes_md}\n\n"
            f"## Contacto\n\n"
            f"- Correo de soporte: [{email}](mailto:{email})\n"
            f"{social_md}\n\n"
            f"{nav_md}"
        )
    elif page_key == 'contact':
        content = (
            f"# Contacto | Prisma Vault\n\n"
            f"¿Tienes dudas sobre planes, seguridad, integraciones bancarias o facturación CFDI? "
            f"Escríbenos directamente:\n\n"
            f"- **Correo electrónico**: [{email}](mailto:{email})\n"
            f"- **Formulario web**: `{base_url}{reverse('enviar_pregunta')}` (POST: `email`, `message`)\n"
            f"{social_md}\n\n"
            f"{nav_md}"
        )
    elif page_key == 'privacy_policy':
        content = (
            f"# Política de Privacidad | Prisma Vault\n\n"
            f"Prisma Vault recopila únicamente la información necesaria para operar tu cuenta financiera "
            f"(usuario, correo y movimientos registrados).\n\n"
            f"- **Google Drive (solo lectura)**: se usa exclusivamente para extraer datos de los comprobantes "
            f"que autorices; los archivos originales no se almacenan de forma permanente.\n"
            f"- **Seguridad y cifrado**: tráfico bajo HTTPS y cifrado de datos sensibles en base de datos.\n"
            f"- **No venta de datos**: nunca vendemos ni alquilamos tu información personal a terceros.\n"
            f"- **Eliminación de cuenta**: puedes eliminar tu cuenta y todos tus datos de inmediato desde "
            f"`Mi Perfil` o solicitándolo a [{email}](mailto:{email}).\n\n"
            f"{nav_md}"
        )
    elif page_key == 'terms_of_service':
        content = (
            f"# Condiciones del Servicio | Prisma Vault\n\n"
            f"Prisma Vault ofrece herramientas digitales de organización y análisis financiero personal. "
            f"No constituye asesoría financiera, fiscal ni legal.\n\n"
            f"- El usuario es responsable de la veracidad de los registros y del resguardo de sus credenciales.\n"
            f"- Las suscripciones de pago se procesan con Mercado Pago y pueden cancelarse en cualquier momento "
            f"conservando el acceso hasta el final del periodo pagado.\n"
            f"- Soporte y consultas legales: [{email}](mailto:{email}).\n\n"
            f"{nav_md}"
        )
    else:
        content = (
            f"# Prisma Vault — Toma el control de tu ecosistema financiero\n\n"
            f"Conecta tus cuentas, procesa tickets automáticamente con inteligencia artificial y obtén una "
            f"visión clara de tus finanzas personales o de tu negocio en México.\n\n"
            f"## Características principales\n\n"
            f"- **Magia Automática con IA**: saca una foto a tu ticket o conéctalo desde Google Drive y la IA "
            f"extrae montos, fechas y categorías automáticamente.\n"
            f"- **Claridad Visual y Libro Mayor**: estado de resultados mensual, balance general, flujo de "
            f"efectivo, conciliación bancaria y portafolio de inversiones.\n"
            f"- **Tu Fortaleza Digital**: tus documentos permanecen en tu Google Drive bajo tu control y tus "
            f"datos sensibles se guardan cifrados.\n\n"
            f"## Planes disponibles\n\n{planes_md}\n\n"
            f"## Contacto directo\n\n"
            f"- Soporte: [{email}](mailto:{email})\n"
            f"{social_md}\n\n"
            f"{nav_md}"
        )

    return HttpResponse(content, content_type='text/markdown; charset=utf-8')


def about(request):
    if wants_markdown(request):
        return render_page_markdown(request, 'about')
    tarjetas_planes = [
        {
            'clave': clave,
            **info,
        }
        for clave, info in planes.PLANES.items()
    ]
    return render(request, 'about.html', {'planes_lista': tarjetas_planes})


def contact(request):
    if wants_markdown(request):
        return render_page_markdown(request, 'contact')
    return render(request, 'contact.html')


def llms_txt(request):
    base_url = build_base_url(request)
    email = getattr(settings, 'PUBLIC_CONTACT_EMAIL', 'soporte@prismavault.mx')
    same_as = list(getattr(settings, 'PUBLIC_SAME_AS', ['https://www.tiktok.com/@prismavault6']))
    planes_md = "\n".join(_planes_markdown_lines())
    perfiles_md = "\n".join(f"- [Perfil externo]({url})" for url in same_as)

    body = (
        f"# Prisma Vault\n\n"
        f"> Prisma Vault (prismavault.mx) es una aplicación web en México para gestionar finanzas "
        f"personales y de negocios mediante un libro mayor de partida doble, extracción automática "
        f"de tickets/facturas/recibos con IA desde Google Drive, conciliación bancaria, seguimiento "
        f"de inversiones y facturación CFDI.\n\n"
        f"## Capacidades clave\n\n"
        f"- Registro y conciliación de cuentas (efectivo, débito, ahorro, inversión, crédito y préstamos).\n"
        f"- Lectura automática con IA de tickets de compra, recibos de servicios y tablas de amortización.\n"
        f"- Estado de resultados, balance general, presupuestos recurrentes e historial de portafolio.\n"
        f"- Suscripciones flexibles en pesos mexicanos (MXN) con Mercado Pago.\n\n"
        f"## Planes\n\n{planes_md}\n\n"
        f"## Páginas públicas\n\n"
        f"- [Inicio]({base_url}{reverse('home')}): presentación principal, acceso rápido y formulario de dudas.\n"
        f"- [Acerca de]({base_url}{reverse('about')}): misión, arquitectura contable, seguridad y planes.\n"
        f"- [Contacto]({base_url}{reverse('contact')}): correo directo ({email}) y formulario de soporte.\n"
        f"- [Crear cuenta]({base_url}{reverse('registro_usuarios')}): registro gratuito con correo o Google.\n"
        f"- [Iniciar sesión]({base_url}{reverse('login')}): acceso a cuentas existentes.\n"
        f"- [Política de Privacidad]({base_url}{reverse('privacy_policy')}): uso de datos, Google Drive y eliminación.\n"
        f"- [Condiciones del Servicio]({base_url}{reverse('terms_of_service')}): términos legales de uso.\n\n"
        f"## Contacto y perfiles oficiales\n\n"
        f"- [Soporte por correo](mailto:{email})\n"
        f"{perfiles_md}\n\n"
        f"## Integración con agentes (MCP & Markdown)\n\n"
        f"- [MCP Server Card (SEP-1649)]({base_url}{reverse('mcp_server_card')})\n"
        f"- [Endpoint MCP Streamable HTTP]({base_url}{reverse('mcp_endpoint')})\n"
        f"- Todas las páginas públicas aceptan `Accept: text/markdown` o `?format=md`.\n"
    )
    return HttpResponse(body, content_type='text/plain; charset=utf-8')


def _mcp_tools_spec() -> list[dict]:
    return [
        {
            "name": "get_platform_overview",
            "description": "Obtiene la descripción general, módulos principales y medidas de seguridad de Prisma Vault.",
            "inputSchema": {
                "type": "object",
                "properties": {},
            },
        },
        {
            "name": "get_pricing_plans",
            "description": "Devuelve los planes de suscripción de Prisma Vault en MXN, cuotas de IA y soporte CFDI.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "plan": {
                        "type": "string",
                        "description": "Filtro opcional por clave de plan: gratis, personal o pro.",
                        "enum": ["gratis", "personal", "pro"],
                    }
                },
            },
        },
        {
            "name": "get_contact_info",
            "description": "Devuelve el correo oficial de soporte, enlaces legales y perfiles externos de Prisma Vault.",
            "inputSchema": {
                "type": "object",
                "properties": {},
            },
        },
    ]


def mcp_server_card(request):
    base_url = build_base_url(request)
    endpoint_url = f"{base_url}{reverse('mcp_endpoint')}"
    card = {
        "$schema": "https://static.modelcontextprotocol.io/schemas/v1/server-card.schema.json",
        "name": MCP_SERVER_NAME,
        "title": MCP_SERVER_TITLE,
        "version": MCP_SERVER_VERSION,
        "protocolVersion": MCP_PROTOCOL_VERSION,
        "description": (
            "Servidor MCP público de Prisma Vault para consultar funcionalidades de finanzas "
            "personales con IA, planes en MXN y canales oficiales de soporte."
        ),
        "url": endpoint_url,
        "endpoint": endpoint_url,
        "serverInfo": {
            "name": MCP_SERVER_NAME,
            "title": MCP_SERVER_TITLE,
            "version": MCP_SERVER_VERSION,
        },
        "transport": {
            "type": "streamable-http",
            "url": endpoint_url,
            "endpoint": endpoint_url,
        },
        "remotes": [
            {
                "type": "streamable-http",
                "url": endpoint_url,
            }
        ],
        "capabilities": {
            "tools": {"listChanged": False},
            "resources": {"subscribe": False, "listChanged": False},
            "prompts": {"listChanged": False},
        },
        "tools": _mcp_tools_spec(),
    }
    response = JsonResponse(card)
    response['Access-Control-Allow-Origin'] = '*'
    return response


def _execute_mcp_tool(request, tool_name: str, arguments: dict) -> dict:
    base_url = build_base_url(request)
    email = getattr(settings, 'PUBLIC_CONTACT_EMAIL', 'soporte@prismavault.mx')
    same_as = list(getattr(settings, 'PUBLIC_SAME_AS', ['https://www.tiktok.com/@prismavault6']))

    if tool_name == "get_platform_overview":
        data = {
            "name": "Prisma Vault",
            "url": f"{base_url}/",
            "country": "MX",
            "currency": "MXN",
            "features": [
                "Libro mayor de partida doble para cuentas, tarjetas de crédito y préstamos",
                "Lectura automática con IA desde Google Drive de tickets, facturas, recibos y amortizaciones",
                "Conciliación bancaria e importación de estados de cuenta CSV",
                "Seguimiento de portafolio de inversiones y presupuestos recurrentes",
                "Facturación CFDI automática (plan Pro)",
            ],
        }
    elif tool_name == "get_pricing_plans":
        filtro = (arguments or {}).get("plan")
        items = []
        for clave, info in planes.PLANES.items():
            if filtro and clave != filtro:
                continue
            items.append(
                {
                    "id": clave,
                    "name": info["nombre"],
                    "monthly_mxn": info["mensual"],
                    "annual_mxn": info["anual"],
                    "ai_documents_per_month": info["docs_mes"],
                    "cfdi_invoicing": info["cfdi"],
                    "summary": info["resumen"],
                }
            )
        data = {"currency": "MXN", "plans": items}
    elif tool_name == "get_contact_info":
        data = {
            "email": email,
            "mailto": f"mailto:{email}",
            "contact_url": f"{base_url}{reverse('contact')}",
            "about_url": f"{base_url}{reverse('about')}",
            "privacy_policy_url": f"{base_url}{reverse('privacy_policy')}",
            "terms_of_service_url": f"{base_url}{reverse('terms_of_service')}",
            "sameAs": same_as,
        }
    else:
        raise KeyError(tool_name)

    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(data, ensure_ascii=False),
            }
        ],
        "isError": False,
    }


@csrf_exempt
def mcp_endpoint(request):
    """Endpoint MCP Streamable-HTTP de solo lectura para información pública de Prisma Vault."""
    if request.method == 'OPTIONS':
        response = HttpResponse(status=204)
        response['Access-Control-Allow-Origin'] = '*'
        response['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
        response['Access-Control-Allow-Headers'] = 'Content-Type, Accept, MCP-Protocol-Version'
        return response

    if request.method == 'GET':
        return mcp_server_card(request)

    if request.method != 'POST':
        return JsonResponse({"error": "Method not allowed"}, status=405)

    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse(
            {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
            status=400,
        )

    rpc_id = payload.get("id")
    method = payload.get("method", "")
    params = payload.get("params") or {}

    if method == "notifications/initialized":
        response = HttpResponse(status=202)
        response['Access-Control-Allow-Origin'] = '*'
        return response

    if method == "initialize":
        result = {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "serverInfo": {
                "name": MCP_SERVER_NAME,
                "title": MCP_SERVER_TITLE,
                "version": MCP_SERVER_VERSION,
            },
            "capabilities": {
                "tools": {"listChanged": False},
                "resources": {"subscribe": False, "listChanged": False},
                "prompts": {"listChanged": False},
            },
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": _mcp_tools_spec()}
    elif method == "tools/call":
        tool_name = params.get("name", "")
        arguments = params.get("arguments") or {}
        try:
            result = _execute_mcp_tool(request, tool_name, arguments)
        except KeyError:
            response = JsonResponse(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {"code": -32602, "message": f"Unknown tool: {tool_name}"},
                }
            )
            response['Access-Control-Allow-Origin'] = '*'
            return response
    elif method == "resources/list":
        base_url = build_base_url(request)
        result = {
            "resources": [
                {
                    "uri": f"{base_url}{reverse('llms_txt')}",
                    "name": "Prisma Vault llms.txt",
                    "mimeType": "text/plain",
                }
            ]
        }
    elif method == "prompts/list":
        result = {"prompts": []}
    else:
        response = JsonResponse(
            {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        )
        response['Access-Control-Allow-Origin'] = '*'
        return response

    response = JsonResponse({"jsonrpc": "2.0", "id": rpc_id, "result": result})
    response['Access-Control-Allow-Origin'] = '*'
    return response
