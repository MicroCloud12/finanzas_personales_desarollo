from datetime import date
from pathlib import Path

from django.conf import settings
from django.contrib.sitemaps import Sitemap
from django.urls import reverse
from django.utils import timezone


TEMPLATE_BY_VIEW = {
    'home': 'index.html',
    'about': 'about.html',
    'contact': 'contact.html',
    'login': 'iniciosesion.html',
    'registro_usuarios': 'registro.html',
    'privacy_policy': 'privacy_policy.html',
    'terms_of_service': 'terms_of_service.html',
}


class StaticViewSitemap(Sitemap):
    priority = 0.8
    changefreq = 'monthly'

    def items(self):
        return [
            'home',
            'about',
            'contact',
            'login',
            'registro_usuarios',
            'privacy_policy',
            'terms_of_service',
        ]

    def location(self, item):
        return reverse(item)

    def lastmod(self, item):
        tpl_name = TEMPLATE_BY_VIEW.get(item)
        if tpl_name:
            tpl_path = Path(settings.BASE_DIR) / 'finanzas' / 'templates' / tpl_name
            if tpl_path.exists():
                return date.fromtimestamp(tpl_path.stat().st_mtime)
        return timezone.localdate()
