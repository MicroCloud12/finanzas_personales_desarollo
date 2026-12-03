import json
from django.conf import settings
from django.templatetags.static import static
from django.urls import reverse

from . import planes


PUBLIC_MARKDOWN_PATHS = {
    '/',
    '/about/',
    '/contact/',
    '/privacy-policy/',
    '/terms-of-service/',
}

JSON_LD_PATHS = {
    '/',
    '/about/',
    '/contact/',
    '/privacy-policy/',
    '/terms-of-service/',
    '/login/',
    '/registrousuarios/',
}


def build_base_url(request) -> str:
    return f"{request.scheme}://{request.get_host()}"


def build_structured_data(request) -> str:
    base_url = build_base_url(request)
    canonical_url = f"{base_url}{request.path}"
    contact_email = getattr(settings, 'PUBLIC_CONTACT_EMAIL', 'soporte@prismavault.mx')
    same_as = list(getattr(settings, 'PUBLIC_SAME_AS', ['https://www.tiktok.com/@prismavault6']))
    site_name = getattr(settings, 'PUBLIC_SITE_NAME', 'Prisma Vault')

    logo_url = f"{base_url}{static('img/Prisma2.svg')}"
    hero_url = f"{base_url}{static('img/hero-background.jpg')}"
    contact_url = f"{base_url}{reverse('contact')}"

    org_id = f"{base_url}/#organization"
    website_id = f"{base_url}/#website"
    app_id = f"{base_url}/#application"
    webpage_id = f"{canonical_url}#webpage"

    organization_node = {
        "@type": "Organization",
        "@id": org_id,
        "name": site_name,
        "legalName": site_name,
        "url": f"{base_url}/",
        "logo": {
            "@type": "ImageObject",
            "url": logo_url,
            "width": 160,
            "height": 48,
        },
        "image": hero_url,
        "description": (
            "Plataforma web mexicana de finanzas personales y empresariales con libro mayor, "
            "lectura automática de tickets, recibos y facturas con IA, inversiones y facturación CFDI."
        ),
        "email": contact_email,
        "address": {
            "@type": "PostalAddress",
            "addressCountry": "MX",
        },
        "areaServed": {
            "@type": "Country",
            "name": "México",
            "identifier": "MX",
        },
        "contactPoint": [
            {
                "@type": "ContactPoint",
                "contactType": "customer support",
                "email": contact_email,
                "url": contact_url,
                "availableLanguage": ["es", "en"],
                "areaServed": "MX",
            }
        ],
        "sameAs": same_as,
    }

    website_node = {
        "@type": "WebSite",
        "@id": website_id,
        "name": site_name,
        "url": f"{base_url}/",
        "inLanguage": "es-MX",
        "publisher": {"@id": org_id},
    }

    page_type = "WebPage"
    page_name = f"{site_name} | Controla tus Finanzas Personales e Inversiones con IA"
    if request.path == '/about/':
        page_type = "AboutPage"
        page_name = f"Acerca de {site_name}"
    elif request.path == '/contact/':
        page_type = "ContactPage"
        page_name = f"Contacto | {site_name}"

    webpage_node = {
        "@type": page_type,
        "@id": webpage_id,
        "url": canonical_url,
        "name": page_name,
        "isPartOf": {"@id": website_id},
        "about": {"@id": org_id},
        "inLanguage": "es-MX",
    }

    offers = []
    for clave, info in planes.PLANES.items():
        offers.append(
            {
                "@type": "Offer",
                "name": f"Plan {info['nombre']}",
                "description": f"{info['resumen']} ({info['docs_mes']} documentos con IA al mes).",
                "price": str(info['mensual']),
                "priceCurrency": "MXN",
                "url": f"{base_url}{reverse('registro_usuarios')}",
                "availability": "https://schema.org/InStock",
            }
        )

    software_node = {
        "@type": "SoftwareApplication",
        "@id": app_id,
        "name": site_name,
        "applicationCategory": "FinanceApplication",
        "operatingSystem": "Web",
        "url": f"{base_url}/",
        "inLanguage": "es-MX",
        "provider": {"@id": org_id},
        "description": (
            "Aplicación web para controlar gastos, ingresos, deudas, presupuestos, inversiones "
            "y facturación CFDI con lectura automática por inteligencia artificial."
        ),
        "offers": offers,
    }

    graph = [organization_node, website_node, webpage_node, software_node]

    if request.path == '/':
        graph.append(
            {
                "@type": "FAQPage",
                "@id": f"{base_url}/#faq",
                "mainEntity": [
                    {
                        "@type": "Question",
                        "name": "¿Cómo funciona la lectura automática de tickets y recibos con IA?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": (
                                "Conectas tu carpeta de Google Drive en modo de solo lectura o subes tus estados "
                                "de cuenta CSV; la IA extrae montos, fechas, categorías y tablas de amortización "
                                "sin almacenar tus archivos permanentemente."
                            ),
                        },
                    },
                    {
                        "@type": "Question",
                        "name": "¿Qué planes ofrece Prisma Vault?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": (
                                "Ofrece un plan Gratis ($0 MXN/mes con 10 documentos con IA al mes), "
                                "plan Personal ($99 MXN/mes con 150 documentos con IA) y plan Pro "
                                "($199 MXN/mes con 600 documentos con IA y facturación CFDI)."
                            ),
                        },
                    },
                    {
                        "@type": "Question",
                        "name": "¿Cómo protege Prisma Vault mi información financiera?",
                        "acceptedAnswer": {
                            "@type": "Answer",
                            "text": (
                                "Toda la comunicación viaja por HTTPS, los datos financieros sensibles se cifran "
                                "por usuario y puedes exportar o eliminar definitivamente tu cuenta y tus datos "
                                "en cualquier momento."
                            ),
                        },
                    },
                ],
            }
        )

    payload = {
        "@context": "https://schema.org",
        "@graph": graph,
    }
    return json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")


def seo_and_agent_metadata(request):
    base_url = build_base_url(request)
    canonical_url = f"{base_url}{request.path}"
    contact_email = getattr(settings, 'PUBLIC_CONTACT_EMAIL', 'soporte@prismavault.mx')
    same_as = list(getattr(settings, 'PUBLIC_SAME_AS', ['https://www.tiktok.com/@prismavault6']))
    site_name = getattr(settings, 'PUBLIC_SITE_NAME', 'Prisma Vault')

    markdown_alternate_url = (
        f"{canonical_url}?format=md" if request.path in PUBLIC_MARKDOWN_PATHS else ""
    )
    structured_data_json = (
        build_structured_data(request) if request.path in JSON_LD_PATHS else ""
    )

    webmcp_plans = [
        {
            "id": clave,
            "name": info["nombre"],
            "monthly_mxn": info["mensual"],
            "annual_mxn": info["anual"],
            "ai_documents_per_month": info["docs_mes"],
            "cfdi_invoicing": info["cfdi"],
            "summary": info["resumen"],
        }
        for clave, info in planes.PLANES.items()
    ]

    return {
        "site_name": site_name,
        "base_url": base_url,
        "canonical_url": canonical_url,
        "public_contact_email": contact_email,
        "public_same_as": same_as,
        "markdown_alternate_url": markdown_alternate_url,
        "structured_data_json": structured_data_json,
        "webmcp_plans_json": json.dumps(webmcp_plans, ensure_ascii=False).replace("</", "<\\/"),
    }
