from django.utils.cache import patch_vary_headers

from .context_processors import PUBLIC_MARKDOWN_PATHS


PUBLIC_DISCOVERY_PATHS = PUBLIC_MARKDOWN_PATHS | {
    '/login/',
    '/registrousuarios/',
}

CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://syncfy.com https://*.syncfy.com https://cdn.belvo.io https://*.belvo.io; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://syncfy.com https://*.syncfy.com; "
    "font-src 'self' https://fonts.gstatic.com data:; "
    "img-src 'self' data: https:; "
    "connect-src 'self' https://syncfy.com https://*.syncfy.com wss://*.syncfy.com https://*.belvo.io https://*.belvo.com; "
    "frame-src 'self' https://syncfy.com https://*.syncfy.com https://*.belvo.io https://*.belvo.com; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self' https://www.mercadopago.com.mx https://accounts.google.com"
)


class AgentDiscoveryHeadersMiddleware:
    """Agrega cabeceras de seguridad (CSP, Permissions-Policy) y RFC 8288 Link / Vary en páginas públicas."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)

        if 'Content-Security-Policy' not in response:
            response['Content-Security-Policy'] = CSP_POLICY
        if 'Permissions-Policy' not in response:
            response['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=()'

        if request.path in PUBLIC_MARKDOWN_PATHS:
            patch_vary_headers(response, ['Accept'])

        if request.method in ('GET', 'HEAD') and request.path in PUBLIC_DISCOVERY_PATHS:
            links = [
                '</llms.txt>; rel="llms-txt"; type="text/plain"',
                '</.well-known/mcp/server-card.json>; rel="service-desc"; type="application/json"',
            ]
            if request.path in PUBLIC_MARKDOWN_PATHS:
                links.insert(
                    1,
                    f'<{request.path}?format=md>; rel="alternate"; type="text/markdown"; title="Markdown"',
                )
            existing = response.get('Link')
            link_value = ', '.join(links)
            response['Link'] = f"{existing}, {link_value}" if existing else link_value

        return response
