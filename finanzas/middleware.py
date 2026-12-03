from django.utils.cache import patch_vary_headers

from .context_processors import PUBLIC_MARKDOWN_PATHS


PUBLIC_DISCOVERY_PATHS = PUBLIC_MARKDOWN_PATHS | {
    '/login/',
    '/registrousuarios/',
}


class AgentDiscoveryHeadersMiddleware:
    """Agrega cabeceras RFC 8288 Link y Vary: Accept en las páginas públicas para descubrimiento por agentes."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)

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
