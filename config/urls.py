from django.contrib import admin
from django.urls import path, include
from django.contrib.sitemaps.views import sitemap
from django.views.generic import TemplateView
from finanzas import views as finanzas_views
from finanzas.sitemaps import StaticViewSitemap

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', include('finanzas.urls')),
    path('accounts/', include('allauth.urls')),
    path('robots.txt', TemplateView.as_view(template_name='robots.txt', content_type='text/plain'), name='robots'),
    path('llms.txt', finanzas_views.llms_txt, name='llms_txt'),
    path('.well-known/mcp/server-card.json', finanzas_views.mcp_server_card, name='mcp_server_card'),
    path('.well-known/mcp.json', finanzas_views.mcp_server_card, name='mcp_json'),
    path('mcp/', finanzas_views.mcp_endpoint, name='mcp_endpoint'),
    path('sitemap.xml', sitemap, {'sitemaps': {'static': StaticViewSitemap}}, name='django.contrib.sitemaps.views.sitemap'),
]
