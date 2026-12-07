import json
import re
import xml.etree.ElementTree as ET

from django.test import TestCase


class AgentReadinessTest(TestCase):
    """Verifica los 14 criterios de preparación para agentes de IA en las páginas públicas."""

    def test_01_robots_txt_declares_content_signal(self):
        res = self.client.get('/robots.txt')
        self.assertEqual(res.status_code, 200)
        body = res.content.decode('utf-8')
        self.assertIn('Content-Signal:', body)
        self.assertIn('search=yes', body)
        self.assertIn('ai-train=no', body)

    def test_02_sitemap_includes_lastmod_for_all_urls(self):
        res = self.client.get('/sitemap.xml')
        self.assertEqual(res.status_code, 200)
        root = ET.fromstring(res.content)
        ns = {'sm': 'http://www.sitemaps.org/schemas/sitemap/0.9'}
        urls = root.findall('sm:url', ns)
        self.assertGreaterEqual(len(urls), 7)
        locs = set()
        for url_el in urls:
            loc = url_el.find('sm:loc', ns)
            lastmod = url_el.find('sm:lastmod', ns)
            self.assertIsNotNone(loc)
            self.assertIsNotNone(lastmod, f"Falta <lastmod> para {loc.text}")
            self.assertRegex(lastmod.text.strip(), r'^\d{4}-\d{2}-\d{2}$')
            locs.add(loc.text)
        self.assertTrue(any(u.endswith('/about/') for u in locs))
        self.assertTrue(any(u.endswith('/contact/') for u in locs))

    def test_03_homepage_has_title_description_and_canonical(self):
        res = self.client.get('/')
        self.assertEqual(res.status_code, 200)
        html = res.content.decode('utf-8')
        self.assertRegex(html, r'<title>[^<]+</title>')
        self.assertRegex(html, r'<meta\s+name="description"\s+content="[^"]+"')
        self.assertIn('<link rel="canonical" href="http://testserver/">', html)

    def test_04_to_07_json_ld_organization_sameas_and_multiple_types(self):
        res = self.client.get('/')
        html = res.content.decode('utf-8')
        matches = re.findall(
            r'<script\s+type="application/ld\+json">(.*?)</script>',
            html,
            flags=re.DOTALL,
        )
        self.assertGreaterEqual(len(matches), 1)
        data = json.loads(matches[0])
        self.assertEqual(data.get('@context'), 'https://schema.org')
        graph = data.get('@graph', [])
        types = {node.get('@type') for node in graph}
        self.assertTrue(
            {'Organization', 'WebSite', 'WebPage', 'SoftwareApplication', 'FAQPage'}.issubset(types)
        )

        org = next(node for node in graph if node.get('@type') == 'Organization')
        self.assertEqual(org['name'], 'Prisma Vault')
        self.assertTrue(org['url'])
        self.assertTrue(org['logo']['url'])
        self.assertTrue(org['description'])
        self.assertEqual(org['email'], 'soporte@prismavault.mx')
        self.assertTrue(org['contactPoint'])
        self.assertIn('https://www.tiktok.com/@prismavault6', org['sameAs'])

    def test_08_and_09_about_contact_legal_links_and_mailto_on_homepage(self):
        res = self.client.get('/')
        html = res.content.decode('utf-8')
        for href in ('/about/', '/contact/', '/privacy-policy/', '/terms-of-service/'):
            self.assertIn(f'href="{href}"', html)
            page_res = self.client.get(href)
            self.assertEqual(page_res.status_code, 200)
        self.assertIn('href="mailto:soporte@prismavault.mx"', html)

    def test_10_llms_txt_is_served(self):
        res = self.client.get('/llms.txt')
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res['Content-Type'].startswith('text/plain'))
        body = res.content.decode('utf-8')
        self.assertTrue(body.startswith('# Prisma Vault'))
        self.assertIn('/about/', body)
        self.assertIn('/contact/', body)
        self.assertIn('/.well-known/mcp/server-card.json', body)

    def test_11_markdown_content_negotiation(self):
        md_res = self.client.get('/', HTTP_ACCEPT='text/markdown')
        self.assertEqual(md_res.status_code, 200)
        self.assertEqual(md_res['Content-Type'], 'text/markdown; charset=utf-8')
        self.assertIn('Accept', md_res.get('Vary', ''))
        self.assertIn('# Prisma Vault', md_res.content.decode('utf-8'))

        # Los navegadores convencionales siguen recibiendo HTML
        html_res = self.client.get(
            '/',
            HTTP_ACCEPT='text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        )
        self.assertEqual(html_res.status_code, 200)
        self.assertTrue(html_res['Content-Type'].startswith('text/html'))

        # También funciona mediante ?format=md en páginas públicas
        about_md = self.client.get('/about/?format=md')
        self.assertEqual(about_md.status_code, 200)
        self.assertEqual(about_md['Content-Type'], 'text/markdown; charset=utf-8')

    def test_12_homepage_emits_rfc8288_link_headers(self):
        res = self.client.get('/')
        link_header = res.get('Link', '')
        self.assertIn('</llms.txt>; rel="llms-txt"', link_header)
        self.assertIn('rel="alternate"; type="text/markdown"', link_header)
        self.assertIn('</.well-known/mcp/server-card.json>; rel="service-desc"', link_header)

    def test_13_webmcp_tools_registered_on_page_load(self):
        from django.contrib.staticfiles import finders
        res = self.client.get('/')
        html = res.content.decode('utf-8')
        # El registro de herramientas vive en static/js/webmcp.js; la página solo le deja los datos en #webmcp-data
        self.assertIn('js/webmcp.js', html)
        datos = json.loads(re.search(r'<script id="webmcp-data" type="application/json">(.*?)</script>', html, re.S).group(1))
        self.assertEqual(set(datos), {'plans', 'organization', 'email', 'urls'})
        self.assertEqual({p['id'] for p in datos['plans']}, {'gratis', 'personal', 'pro'})
        self.assertEqual(set(datos['urls']), {'home', 'about', 'contact', 'register', 'login', 'privacy', 'terms', 'llms_txt', 'mcp_server_card'})
        with open(finders.find('js/webmcp.js'), encoding='utf-8') as f:
            js = f.read()
        self.assertIn('navigator.modelContext', js)
        self.assertIn('registerTool', js)
        self.assertIn('inputSchema', js)
        self.assertIn('execute', js)
        self.assertIn('webmcp-data', js)
        self.assertIn('toolname="send_contact_question"', html)
        self.assertIn('tooldescription="', html)

    def test_14_mcp_server_card_and_endpoint(self):
        res = self.client.get('/.well-known/mcp/server-card.json')
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res['Content-Type'].startswith('application/json'))
        card = res.json()
        self.assertEqual(card['name'], 'mx.prismavault/mcp')
        self.assertEqual(card['version'], '1.0.0')
        self.assertTrue(card['endpoint'].endswith('/mcp/'))
        self.assertIn('tools', card['capabilities'])
        self.assertGreaterEqual(len(card['remotes']), 1)

        # Verifica handshake JSON-RPC real en /mcp/
        init_res = self.client.post(
            '/mcp/',
            data=json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}}),
            content_type='application/json',
        )
        self.assertEqual(init_res.status_code, 200)
        init_payload = init_res.json()
        self.assertEqual(init_payload['result']['serverInfo']['name'], 'mx.prismavault/mcp')

        call_res = self.client.post(
            '/mcp/',
            data=json.dumps({
                'jsonrpc': '2.0',
                'id': 2,
                'method': 'tools/call',
                'params': {'name': 'get_pricing_plans', 'arguments': {'plan': 'pro'}},
            }),
            content_type='application/json',
        )
        self.assertEqual(call_res.status_code, 200)
        tool_text = call_res.json()['result']['content'][0]['text']
        self.assertIn('"pro"', tool_text)
