"""
Pruebas de la conexión bancaria (finanzas/bancos, las vistas "Bancos conectados" y el command
sincronizar_bancos) con HTTP simulado: nunca se habla con Belvo ni con Syncfy.

Correr:  python manage.py test finanzas.tests_bancos --settings=test_settings
"""
import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.contrib.messages import get_messages
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import TestCase
from django.urls import reverse

from . import bancos
from .bancos import Belvo, ErrorProveedor, ProveedorNoConfigurado, Syncfy, normalizar_movimiento, obtener_proveedor
from .bancos.base import NOTA_PAGO_TARJETA, NOTA_SIN_CATEGORIA, NOTA_TRANSFERENCIA
from .bancos.models import ConexionBancaria, CuentaVinculada, UsuarioProveedor
from .bancos.sincronizacion import fecha_desde, importar_nuevos, registrar_cuentas, traer_movimientos
from .bancos.syncfy import AMBIENTE_PRODUCCION, AMBIENTE_SANDBOX, ZONA_BANCOS, _fecha_hora
from .importacion import leer_csv
from .models import AliasComercio, Cuenta, Deuda, registro_transacciones

D = Decimal
LINK = 'link-abc-123'
HOY = date.today()


def hace(dias):
    return HOY - timedelta(days=dias)


# ---------------------------------------------------------------- HTTP simulado
class RespuestaFalsa:
    def __init__(self, status, datos=None):
        self.status_code = status
        self._datos = datos
        self.content = b'' if datos is None else json.dumps(datos).encode()
        self.text = self.content.decode()

    def json(self):
        if self._datos is None:
            raise ValueError('sin json')
        return self._datos


class SesionFalsa:
    """Hace de requests.Session: responde según (método, ruta) y recuerda lo que se le pidió.
    Una respuesta puede ser: datos (200), (status, datos) o una función (url, kwargs) -> cualquiera de los dos."""

    def __init__(self, respuestas, host='belvo.com'):
        self.respuestas = respuestas
        self.host = host
        self.llamadas = []

    def request(self, metodo, url, **kwargs):
        ruta = url.split(self.host, 1)[-1].split('?')[0]
        self.llamadas.append((metodo, ruta, kwargs))
        resp = self.respuestas.get((metodo, ruta))
        if resp is None:
            return RespuestaFalsa(404, [{'code': 'not_found', 'message': f'sin respuesta para {metodo} {ruta}'}])
        if callable(resp):
            resp = resp(url, kwargs)
        return RespuestaFalsa(*resp) if isinstance(resp, tuple) else RespuestaFalsa(200, resp)

    def rutas(self, metodo=None):
        return [(m, r) for m, r, _ in self.llamadas if metodo is None or m == metodo]


CUENTAS_BELVO = [
    {'id': 'acc-cheques', 'name': 'Cuenta de cheques', 'number': '****1234', 'category': 'CHECKING_ACCOUNT',
     'currency': 'MXN', 'balance': {'current': 4018.18, 'available': 4018.18},
     'institution': {'name': 'erebor_mx_retail', 'type': 'bank'}, 'type': 'Cheques'},
    {'id': 'acc-oro', 'name': 'Tarjeta Oro', 'number': '****9876', 'category': 'CREDIT_CARD',
     'currency': 'MXN', 'balance': {'current': -1500.0}, 'institution': {'name': 'erebor_mx_retail', 'type': 'bank'}},
    {'id': 'acc-ahorro', 'name': 'Ahorro', 'number': '****5555', 'category': 'SAVINGS_ACCOUNT', 'currency': 'MXN', 'balance': {}},
]


def tx(id, cuenta, fecha, monto, tipo, descripcion, categoria=None, comercio=None, status='PROCESSED', saldo=None):
    return {'id': id, 'account': {'id': cuenta, 'name': 'x'}, 'value_date': fecha.isoformat(),
            'accounted_date': f'{fecha.isoformat()}T10:00:00Z', 'amount': monto, 'currency': 'MXN',
            'description': descripcion, 'type': tipo, 'status': status, 'category': categoria,
            'merchant': {'name': comercio} if comercio else None, 'balance': saldo}


MOVIMIENTOS_BELVO = [
    tx('t1', 'acc-cheques', hace(2), 168.88, 'OUTFLOW', 'DLO*UBER RIDE    CIUDAD DE MEX', 'Transport & Travel', 'Uber', saldo=4965.09),
    tx('t2', 'acc-cheques', hace(5), 23827.49, 'INFLOW', 'ABONO NOMINA EMPRESA SA', 'Income & Payments', saldo=9000),
    tx('t3', 'acc-cheques', hace(4), 4888, 'OUTFLOW', 'TRANSFERENCIA A MAURICIO NU', 'Transfers', saldo=4112),
    tx('t4', 'acc-oro', hace(3), 350.5, 'OUTFLOW', 'AMAZON MX', 'Personal Shopping', 'Amazon'),
    tx('t5', 'acc-oro', hace(1), 1000, 'INFLOW', 'PAGO TARJETA', 'Credits & Loans'),
    tx('t6', 'acc-ahorro', hace(1), 50, 'INFLOW', 'INTERESES', 'Deposits'),             # cuenta no ligada: se omite
    tx('t7', 'acc-cheques', hace(1), 99.5, 'OUTFLOW', 'TIENDA RARA', None, status='PENDING'),
]
N_IMPORTABLES = 6   # todos menos t6


def respuestas_belvo(movimientos=None, cuentas=None, cuentas_por_get=True):
    movimientos = MOVIMIENTOS_BELVO if movimientos is None else movimientos
    cuentas = CUENTAS_BELVO if cuentas is None else cuentas
    return {
        ('POST', '/api/token/'): (201, {'access': 'tok-widget', 'refresh': 'tok-refresh'}),
        ('GET', '/api/institutions/'): {'count': 2, 'next': None, 'results': [
            {'name': 'erebor_mx_retail', 'display_name': 'Erebor', 'type': 'bank', 'country_codes': ['MX']},
            {'name': 'gringotts_mx_retail', 'display_name': 'Gringotts', 'type': 'bank', 'country_codes': ['MX']}]},
        ('GET', '/api/accounts/'): ({'count': len(cuentas), 'next': None, 'results': cuentas} if cuentas_por_get
                                    else {'count': 0, 'next': None, 'results': []}),
        ('POST', '/api/accounts/'): (201, cuentas),
        ('GET', '/api/transactions/'): {'count': len(movimientos), 'next': None, 'results': movimientos},
        ('POST', '/api/transactions/'): (201, movimientos),
        ('DELETE', f'/api/links/{LINK}/'): (204, None),
    }


def belvo_falso(sesion):
    """Clase proveedor con llaves de prueba y la sesión simulada, para meterla en bancos.PROVEEDORES."""
    class BelvoFalso(Belvo):
        def __init__(self, **kwargs):
            super().__init__(secret_id='id-prueba', secret_password='pw-prueba', url='https://sandbox.belvo.com', session=sesion)
    return BelvoFalso


class BaseBancos(TestCase):
    """Usuario con dos cuentas ligadas a las del banco ficticio y el proveedor simulado activo."""

    def setUp(self):
        self.user = User.objects.create_user('mau', password='x')
        self.cheques = Cuenta.objects.create(propietario=self.user, nombre='Erebor Cheques', tipo='DEBITO', saldo_inicial=D('10000'))
        self.oro = Cuenta.objects.create(propietario=self.user, nombre='Erebor Oro', tipo='CREDITO')
        self.conexion = ConexionBancaria.objects.create(propietario=self.user, link_id=LINK,
                                                        institucion='erebor_mx_retail', institucion_nombre='Erebor')
        CuentaVinculada.objects.create(conexion=self.conexion, id_externo='acc-cheques', nombre='Cuenta de cheques',
                                       numero='****1234', categoria='CHECKING_ACCOUNT', cuenta=self.cheques)
        CuentaVinculada.objects.create(conexion=self.conexion, id_externo='acc-oro', nombre='Tarjeta Oro',
                                       numero='****9876', categoria='CREDIT_CARD', cuenta=self.oro)
        CuentaVinculada.objects.create(conexion=self.conexion, id_externo='acc-ahorro', nombre='Ahorro', categoria='SAVINGS_ACCOUNT')
        self.sesion = SesionFalsa(respuestas_belvo())
        for parche in (patch.dict(bancos.PROVEEDORES, {'belvo': belvo_falso(self.sesion)}),
                       patch.object(bancos, 'PROVEEDOR_POR_DEFECTO', 'belvo')):
            parche.start()
            self.addCleanup(parche.stop)
        self.belvo = obtener_proveedor()


# ---------------------------------------------------------------- normalización
class NormalizarMovimientoTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('mau', password='x')
        self.debito = Cuenta.objects.create(propietario=self.user, nombre='Santander', tipo='DEBITO')
        self.tarjeta = Cuenta.objects.create(propietario=self.user, nombre='BANAMEX ORO', tipo='CREDITO')

    def test_misma_forma_que_una_fila_de_csv(self):
        fila_csv, _ = leer_csv("Fecha,Descripcion,Categoria,Monto,Tipo,Cuenta de origen,Cuenta de destino\n"
                               "01/11/2026,UBER,Transporte,100,gasto,Santander,\n")
        fila = normalizar_movimiento(date(2026, 11, 1), 'Uber', '168.88', False, self.debito, categoria='Transporte')
        self.assertEqual(set(fila), set(fila_csv[0]))
        self.assertEqual((fila['fecha'], fila['descripcion'], fila['categoria'], fila['monto'], fila['tipo'], fila['origen'], fila['destino'], fila['nota']),
                         (date(2026, 11, 1), 'Uber', 'Transporte', D('168.88'), 'GASTO', 'Santander', '', ''))
        self.assertEqual(fila['banco'], 'Uber')
        self.assertIs(fila['entra'], False)

    def test_ingreso_a_debito_y_pago_a_tarjeta(self):
        ingreso = normalizar_movimiento(HOY, 'ABONO NOMINA', -23827.49, True, self.debito, categoria='Nomina')
        self.assertEqual((ingreso['tipo'], ingreso['origen'], ingreso['destino'], ingreso['monto']), ('INGRESO', '', 'Santander', D('23827.49')))
        pago = normalizar_movimiento(HOY, 'PAGO TARJETA', 1000, True, self.tarjeta)
        # Un abono a la tarjeta es un pago: transferencia hacia ella; el origen lo completa el usuario
        self.assertEqual((pago['tipo'], pago['origen'], pago['destino'], pago['categoria'], pago['nota']),
                         ('TRANSFERENCIA', '', 'BANAMEX ORO', 'Deudas', NOTA_PAGO_TARJETA))

    def test_sin_categoria_y_transferencias_llevan_nota_para_revisar(self):
        sin = normalizar_movimiento(HOY, 'TIENDA RARA', 99.5, False, self.debito)
        self.assertEqual((sin['categoria'], sin['nota']), ('Gastos varios', NOTA_SIN_CATEGORIA))
        traspaso = normalizar_movimiento(HOY, 'SPEI A NU', 4888, False, self.debito, es_transferencia=True)
        self.assertEqual((traspaso['tipo'], traspaso['categoria'], traspaso['nota']), ('GASTO', 'Transferencia', NOTA_TRANSFERENCIA))

    def test_descripcion_se_limpia_y_el_texto_del_banco_se_conserva(self):
        fila = normalizar_movimiento(HOY, 'Uber', 10, False, self.debito, banco='DLO*UBER RIDE    CIUDAD DE MEX   9848768')
        self.assertEqual((fila['descripcion'], fila['banco']), ('Uber', 'DLO*UBER RIDE CIUDAD DE MEX 9848768'))


# ---------------------------------------------------------------- cliente Belvo
class BelvoClienteTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('mau', password='x')
        self.cheques = Cuenta.objects.create(propietario=self.user, nombre='Erebor Cheques', tipo='DEBITO')
        self.oro = Cuenta.objects.create(propietario=self.user, nombre='Erebor Oro', tipo='CREDITO')
        self.mapeo = {'acc-cheques': self.cheques, 'acc-oro': self.oro}

    def belvo(self, respuestas=None, **kw):
        sesion = SesionFalsa(respuestas if respuestas is not None else respuestas_belvo())
        return Belvo(secret_id='id', secret_password='pw', session=sesion, **kw), sesion

    def test_sin_llaves_no_sale_a_la_red(self):
        with patch.dict('os.environ', {'BELVO_SECRET_ID': '', 'BELVO_SECRET_PASSWORD': ''}):
            b = Belvo(session=SesionFalsa({}))
        self.assertFalse(b.configurado)
        with self.assertRaises(ProveedorNoConfigurado):
            b.instituciones()
        self.assertEqual(b.session.llamadas, [])

    def test_llaves_y_url_salen_del_entorno(self):
        with patch.dict('os.environ', {'BELVO_SECRET_ID': 'abc', 'BELVO_SECRET_PASSWORD': 'xyz', 'BELVO_URL': 'https://api.belvo.com/'}):
            b = Belvo(session=SesionFalsa({}))
        self.assertEqual((b.secret_id, b.secret_password, b.url, b.es_sandbox), ('abc', 'xyz', 'https://api.belvo.com', False))
        self.assertTrue(Belvo(secret_id='a', secret_password='b', session=SesionFalsa({})).es_sandbox)

    def test_token_del_widget_e_instituciones(self):
        b, sesion = self.belvo()
        self.assertEqual(b.crear_token_widget(self.user)['access'], 'tok-widget')
        metodo, ruta, kwargs = sesion.llamadas[0]
        self.assertEqual((metodo, ruta, kwargs['auth']), ('POST', '/api/token/', ('id', 'pw')))
        self.assertEqual(kwargs['json']['id'], 'id')
        self.assertIn('write_links', kwargs['json']['scopes'])
        instituciones = b.instituciones()
        self.assertEqual([(i.id, i.nombre) for i in instituciones], [('erebor_mx_retail', 'Erebor'), ('gringotts_mx_retail', 'Gringotts')])

    def test_cuentas_se_normalizan_y_si_no_hay_guardadas_se_piden_al_banco(self):
        b, sesion = self.belvo(respuestas_belvo(cuentas_por_get=False))
        cuentas = b.cuentas(LINK)
        self.assertEqual(sesion.rutas(), [('GET', '/api/accounts/'), ('POST', '/api/accounts/')])
        self.assertEqual(sesion.llamadas[1][2]['json']['link'], LINK)
        self.assertEqual([(c.id, c.nombre, c.numero, c.categoria, c.tipo_cuenta) for c in cuentas], [
            ('acc-cheques', 'Cuenta de cheques', '****1234', 'CHECKING_ACCOUNT', 'DEBITO'),
            ('acc-oro', 'Tarjeta Oro', '****9876', 'CREDIT_CARD', 'CREDITO'),
            ('acc-ahorro', 'Ahorro', '****5555', 'SAVINGS_ACCOUNT', 'AHORRO')])
        self.assertEqual(cuentas[0].saldo, D('4018.18'))
        self.assertIsNone(cuentas[2].saldo)
        b2, sesion2 = self.belvo()
        self.assertEqual(len(b2.cuentas(LINK)), 3)
        self.assertEqual(sesion2.rutas(), [('GET', '/api/accounts/')])    # ya había: no hace POST

    def test_movimientos_se_normalizan_filtran_y_ordenan(self):
        b, sesion = self.belvo()
        filas = b.movimientos(LINK, hace(10), self.mapeo)
        params = sesion.llamadas[0][2]['params']
        self.assertEqual((params['link'], params['value_date__gte'], params['value_date__lte']), (LINK, hace(10).isoformat(), HOY.isoformat()))
        self.assertEqual(len(filas), N_IMPORTABLES)                       # t6 es de una cuenta no ligada
        self.assertEqual([f['fecha'] for f in filas], sorted(f['fecha'] for f in filas))
        por_desc = {f['descripcion']: f for f in filas}
        uber = por_desc['Uber']
        self.assertEqual((uber['tipo'], uber['origen'], uber['categoria'], uber['monto'], uber['banco'], uber['saldo'], uber['entra']),
                         ('GASTO', 'Erebor Cheques', 'Transporte', D('168.88'), 'DLO*UBER RIDE CIUDAD DE MEX', D('4965.09'), False))
        nomina = por_desc['ABONO NOMINA EMPRESA SA']
        self.assertEqual((nomina['tipo'], nomina['destino'], nomina['categoria'], nomina['nota']), ('INGRESO', 'Erebor Cheques', 'Nomina', ''))
        nu = por_desc['TRANSFERENCIA A MAURICIO NU']
        self.assertEqual((nu['tipo'], nu['categoria'], nu['nota']), ('GASTO', 'Transferencia', NOTA_TRANSFERENCIA))
        pago = por_desc['PAGO TARJETA']
        self.assertEqual((pago['tipo'], pago['origen'], pago['destino']), ('TRANSFERENCIA', '', 'Erebor Oro'))
        rara = por_desc['TIENDA RARA']
        self.assertEqual(rara['categoria'], 'Gastos varios')
        self.assertIn('pendiente', rara['nota'])
        self.assertNotIn('_orden', rara)

    def test_movimientos_siguen_la_paginacion_y_respetan_el_rango(self):
        pagina1 = {'count': 2, 'next': f'https://sandbox.belvo.com/api/transactions/?link={LINK}&page=2', 'results': [MOVIMIENTOS_BELVO[0]]}
        pagina2 = {'count': 2, 'next': None, 'results': [MOVIMIENTOS_BELVO[1], tx('viejo', 'acc-cheques', hace(40), 5, 'OUTFLOW', 'VIEJO')]}
        respuestas = respuestas_belvo()
        respuestas[('GET', '/api/transactions/')] = lambda url, kw: pagina2 if 'page=2' in url else pagina1
        b, sesion = self.belvo(respuestas)
        filas = b.movimientos(LINK, hace(10), self.mapeo)
        self.assertEqual(sesion.rutas(), [('GET', '/api/transactions/'), ('GET', '/api/transactions/')])
        self.assertEqual([f['descripcion'] for f in filas], ['ABONO NOMINA EMPRESA SA', 'Uber'])   # 'VIEJO' queda fuera del rango

    def test_sin_movimientos_guardados_los_pide_al_banco(self):
        respuestas = respuestas_belvo()
        respuestas[('GET', '/api/transactions/')] = {'count': 0, 'next': None, 'results': []}
        b, sesion = self.belvo(respuestas)
        filas = b.movimientos(LINK, hace(10), self.mapeo)
        self.assertEqual(sesion.rutas(), [('GET', '/api/transactions/'), ('POST', '/api/transactions/')])
        cuerpo = sesion.llamadas[1][2]['json']
        self.assertEqual((cuerpo['link'], cuerpo['date_from'], cuerpo['date_to']), (LINK, hace(10).isoformat(), HOY.isoformat()))
        self.assertEqual(len(filas), N_IMPORTABLES)

    def test_errores_de_belvo_se_traducen(self):
        b, _ = self.belvo({('GET', '/api/accounts/'): (401, [{'code': 'authentication_failed', 'message': 'Invalid credentials'}])})
        with self.assertRaisesMessage(ErrorProveedor, 'rechazó las llaves'):
            b.cuentas(LINK)
        b, _ = self.belvo({('GET', '/api/accounts/'): (500, [{'code': 'unexpected_error', 'message': 'se cayó'}])})
        with self.assertRaisesMessage(ErrorProveedor, 'unexpected_error: se cayó'):
            b.cuentas(LINK)
        b, _ = self.belvo()
        b.eliminar_link(LINK)
        self.assertEqual(b.session.rutas(), [('DELETE', f'/api/links/{LINK}/')])


# ---------------------------------------------------------------- modelos y sincronización
class ModelosYSincronizacionTest(BaseBancos):

    def test_link_id_queda_cifrado_en_la_base(self):
        with connection.cursor() as cur:
            cur.execute("SELECT link_id FROM finanzas_conexionbancaria WHERE id = %s", [self.conexion.id])
            crudo = cur.fetchone()[0]
            cur.execute("SELECT nombre FROM finanzas_cuentavinculada WHERE id_externo = %s", ['acc-oro'])
            nombre_crudo = cur.fetchone()[0]
        self.assertTrue(crudo.startswith('enc:v1:'))
        self.assertNotIn(LINK, crudo)
        self.assertTrue(nombre_crudo.startswith('enc:v1:'))
        self.assertEqual(ConexionBancaria.objects.get(id=self.conexion.id).link_id, LINK)
        self.assertEqual(CuentaVinculada.objects.get(id_externo='acc-oro').nombre, 'Tarjeta Oro')

    def test_mapeo_de_cuentas(self):
        self.assertEqual(self.conexion.cuentas_mapeadas(), {'acc-cheques': self.cheques, 'acc-oro': self.oro})
        self.assertEqual(str(self.conexion), 'Erebor (belvo)')
        self.assertEqual(self.conexion.etiqueta_proveedor, 'Belvo')

    def test_registrar_cuentas_crea_y_conserva_el_mapeo(self):
        self.conexion.cuentas.all().delete()
        creadas = registrar_cuentas(self.conexion)
        self.assertEqual([(c.id_externo, c.nombre, c.categoria, c.tipo_sugerido) for c in creadas], [
            ('acc-cheques', 'Cuenta de cheques', 'CHECKING_ACCOUNT', 'DEBITO'),
            ('acc-oro', 'Tarjeta Oro', 'CREDIT_CARD', 'CREDITO'),
            ('acc-ahorro', 'Ahorro', 'SAVINGS_ACCOUNT', 'AHORRO')])
        cv = CuentaVinculada.objects.get(conexion=self.conexion, id_externo='acc-oro')
        cv.cuenta = self.oro
        cv.save()
        registrar_cuentas(self.conexion)                     # volver a traerlas no borra lo que el usuario ligó
        self.assertEqual(self.conexion.cuentas.count(), 3)
        self.assertEqual(CuentaVinculada.objects.get(conexion=self.conexion, id_externo='acc-oro').cuenta, self.oro)

    def test_fecha_desde(self):
        self.assertEqual(fecha_desde(self.conexion), hace(90))
        self.assertEqual(fecha_desde(self.conexion, date(2026, 11, 1)), date(2026, 11, 1))
        from django.utils import timezone
        self.conexion.ultima_sincronizacion = timezone.now()
        self.assertEqual(fecha_desde(self.conexion), hace(3))

    def test_traer_movimientos_aplica_alias_historial_y_coincidencias(self):
        AliasComercio.objects.create(propietario=self.user, texto_banco='DLO*UBER RIDE CIUDAD DE MEX', descripcion='UBER VIAJE', categoria='Transporte')
        registro_transacciones.objects.create(propietario=self.user, fecha=hace(1), descripcion='TIENDA RARA', categoria='Comida',
                                              monto=D('99.5'), tipo='GASTO', origen=self.cheques)
        filas, iguales, desde = traer_movimientos(self.conexion)
        self.assertEqual(desde, hace(90))
        self.assertEqual(len(filas), N_IMPORTABLES)
        por_desc = {f['descripcion']: f for f in filas}
        self.assertEqual(por_desc['UBER VIAJE']['categoria'], 'Transporte')              # alias aprendido antes
        self.assertEqual((por_desc['TIENDA RARA']['categoria'], por_desc['TIENDA RARA']['nota']), ('Comida', ''))   # historial
        self.assertEqual([i is not None for i in iguales], [f['descripcion'] == 'TIENDA RARA' for f in filas])   # ya registrado
        self.conexion.refresh_from_db()
        self.assertIsNotNone(self.conexion.ultima_sincronizacion)
        self.assertEqual(self.conexion.estado, 'ACTIVA')

    def test_error_del_proveedor_marca_la_conexion(self):
        self.sesion.respuestas[('GET', '/api/transactions/')] = (500, [{'code': 'x', 'message': 'banco caído'}])
        with self.assertRaises(ErrorProveedor):
            traer_movimientos(self.conexion)
        self.conexion.refresh_from_db()
        self.assertEqual(self.conexion.estado, 'ERROR')
        self.assertIn('banco caído', self.conexion.ultimo_error)

    def test_importar_nuevos_no_duplica_al_repetir(self):
        r = importar_nuevos(self.conexion)
        self.assertEqual((r['traidos'], r['repetidos'], r['insertados'], r['omitidos'], r['sin_cuenta']), (N_IMPORTABLES, 0, N_IMPORTABLES, 0, {}))
        self.assertEqual(registro_transacciones.objects.filter(propietario=self.user).count(), N_IMPORTABLES)
        self.assertEqual(self.cheques.saldo(), D('10000') + D('23827.49') - D('168.88') - D('4888') - D('99.5'))
        pago = registro_transacciones.objects.get(descripcion='PAGO TARJETA')
        self.assertEqual((pago.tipo, pago.origen, pago.destino), ('TRANSFERENCIA', None, self.oro))
        # Segunda vez: por defecto se pide desde la última sincronización menos 3 días (4 de los 6 movimientos)
        r = importar_nuevos(self.conexion)
        self.assertEqual((r['desde'], r['traidos'], r['repetidos'], r['insertados']), (hace(3), 4, 4, 0))
        # Y aunque se pida todo el periodo otra vez, todo parece ya registrado: nada se duplica
        r = importar_nuevos(self.conexion, desde=hace(30))
        self.assertEqual((r['traidos'], r['repetidos'], r['insertados']), (N_IMPORTABLES, N_IMPORTABLES, 0))
        self.assertEqual(registro_transacciones.objects.filter(propietario=self.user).count(), N_IMPORTABLES)

    def test_sin_cuentas_ligadas_no_pide_nada(self):
        self.conexion.cuentas.update(cuenta=None)
        self.assertEqual(traer_movimientos(self.conexion)[:2], ([], []))
        self.assertEqual(self.sesion.llamadas, [])


# ---------------------------------------------------------------- vistas
class VistasBancosTest(BaseBancos):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def mensajes(self, respuesta):
        return [m.message for m in get_messages(respuesta.wsgi_request)]

    def test_pantalla_de_bancos_conectados(self):
        r = self.client.get(reverse('bancos_conectados'))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'Erebor')
        self.assertContains(r, 'Tarjeta Oro')
        self.assertContains(r, 'sin ligar')          # la cuenta Ahorro no está ligada
        self.assertContains(r, 'Modo sandbox')
        self.assertContains(r, reverse('conectar_banco'))

    def test_sin_llaves_la_pantalla_avisa_y_no_abre_el_widget(self):
        sesion = SesionFalsa({})

        class SinLlaves(Belvo):
            def __init__(self, **kwargs):
                super().__init__(secret_id=None, secret_password=None, session=sesion)
                self.secret_id = self.secret_password = ''

        with patch.dict(bancos.PROVEEDORES, {'belvo': SinLlaves}):
            r = self.client.get(reverse('bancos_conectados'))
            self.assertContains(r, 'Falta configurar')
            self.assertNotContains(r, reverse('conectar_banco'))
            r = self.client.get(reverse('conectar_banco'))
        self.assertRedirects(r, reverse('bancos_conectados'))
        self.assertIn('BELVO_SECRET_ID', self.mensajes(r)[0])
        self.assertEqual(sesion.llamadas, [])

    def test_conectar_abre_el_widget_y_recibe_el_link(self):
        r = self.client.get(reverse('conectar_banco'))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'data-token="tok-widget"')
        self.assertContains(r, 'belvo-widget')
        self.assertNotContains(r, 'id-prueba')        # las llaves nunca llegan al navegador

        # Antes de guardar el link, la vista le pregunta a Belvo de quién es: debe traer el external_id de este usuario
        self.sesion.respuestas[('GET', '/api/links/link-nuevo/')] = {'id': 'link-nuevo', 'external_id': f'pv-{self.user.pk}'}
        r = self.client.post(reverse('conectar_banco'), {'link_id': 'link-nuevo', 'institucion': 'gringotts_mx_retail'})
        nueva = ConexionBancaria.objects.get(propietario=self.user, institucion='gringotts_mx_retail')
        self.assertRedirects(r, reverse('mapear_cuentas_banco', args=[nueva.id]))
        self.assertEqual((nueva.link_id, nueva.institucion_nombre, nueva.proveedor, nueva.estado), ('link-nuevo', 'Gringotts', 'belvo', 'ACTIVA'))
        self.assertEqual(list(nueva.cuentas.values_list('id_externo', flat=True)), ['acc-cheques', 'acc-oro', 'acc-ahorro'])
        self.assertTrue(all(cv.cuenta_id is None for cv in nueva.cuentas.all()))   # todavía sin ligar
        self.assertIn('3 cuentas', self.mensajes(r)[0])

    def test_conectar_sin_link_no_crea_nada(self):
        r = self.client.post(reverse('conectar_banco'), {'link_id': ''})
        self.assertRedirects(r, reverse('bancos_conectados'))
        self.assertEqual(ConexionBancaria.objects.filter(propietario=self.user).count(), 1)

    def test_mapear_cuentas(self):
        url = reverse('mapear_cuentas_banco', args=[self.conexion.id])
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'Cuenta de cheques')
        self.assertContains(r, 'Erebor Cheques')
        por_externo = {cv.id_externo: cv for cv in self.conexion.cuentas.all()}
        r = self.client.post(url, {
            f"cuenta_{por_externo['acc-cheques'].id}": str(self.cheques.id),
            f"cuenta_{por_externo['acc-oro'].id}": '',            # dejar de importar la tarjeta
            f"cuenta_{por_externo['acc-ahorro'].id}": 'nueva',    # crear cuenta nueva con el nombre del banco
        })
        self.assertRedirects(r, reverse('bancos_conectados'))
        mapeo = self.conexion.cuentas_mapeadas()
        self.assertEqual(mapeo['acc-cheques'], self.cheques)
        self.assertNotIn('acc-oro', mapeo)
        nueva = mapeo['acc-ahorro']
        self.assertEqual((nueva.nombre, nueva.tipo, nueva.propietario), ('Ahorro', 'AHORRO', self.user))

    def test_cuenta_nueva_de_tarjeta_crea_su_deuda_y_no_repite_nombres(self):
        cv = self.conexion.cuentas.get(id_externo='acc-oro')
        cv.nombre, cv.cuenta = 'Oro Nueva', None
        cv.save()
        url = reverse('mapear_cuentas_banco', args=[self.conexion.id])
        self.client.post(url, {f'cuenta_{cv.id}': 'nueva'})
        cuenta = Cuenta.objects.por_nombre(self.user, 'Oro Nueva')
        self.assertEqual((cuenta.tipo, cuenta.terminacion), ('CREDITO', '9876'))
        self.assertTrue(Deuda.objects.filter(cuenta=cuenta, tipo_deuda='TARJETA_CREDITO').exists())
        cv.nombre = 'Erebor Cheques'                          # ya existe una cuenta con ese nombre: se reutiliza
        cv.save()
        self.client.post(url, {f'cuenta_{cv.id}': 'nueva'})
        self.assertEqual(self.conexion.cuentas.get(id_externo='acc-oro').cuenta, self.cheques)

    def test_actualizar_cuentas_desde_el_banco(self):
        self.conexion.cuentas.filter(id_externo='acc-ahorro').delete()
        r = self.client.post(reverse('mapear_cuentas_banco', args=[self.conexion.id]), {'accion': 'actualizar'})
        self.assertRedirects(r, reverse('mapear_cuentas_banco', args=[self.conexion.id]))
        self.assertEqual(self.conexion.cuentas.count(), 3)
        self.assertEqual(self.conexion.cuentas.get(id_externo='acc-oro').cuenta, self.oro)

    def test_sincronizar_lleva_a_la_revision_del_csv_y_guardar_importa(self):
        r = self.client.post(reverse('sincronizar_banco', args=[self.conexion.id]))
        self.assertEqual(r.status_code, 200)
        self.assertTemplateUsed(r, 'subir_csv_revisar.html')
        self.assertEqual((r.context['nuevos'], r.context['repetidos'], r.context['es_santander']), (N_IMPORTABLES, 0, False))
        self.assertContains(r, 'Erebor vía Belvo')
        self.assertContains(r, reverse('confirmar_csv'))
        pendiente = self.client.session['csv_pendiente']
        self.assertEqual(len(pendiente['filas']), N_IMPORTABLES)
        self.assertEqual(pendiente['iguales'], [None] * N_IMPORTABLES)

        # Guardar es el mismo confirmar_csv del CSV: todos marcados, con una corrección en pantalla
        datos = {'fila': [str(i) for i in range(N_IMPORTABLES)]}
        for i, f in enumerate(pendiente['filas']):
            datos[f'desc_{i}'], datos[f'cat_{i}'] = f['descripcion'], f['categoria']
            if f['descripcion'] == 'TIENDA RARA':
                datos[f'desc_{i}'], datos[f'cat_{i}'] = 'TIENDA DE LA ESQUINA', 'Comida'
        r = self.client.post(reverse('confirmar_csv'), datos)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(registro_transacciones.objects.filter(propietario=self.user).count(), N_IMPORTABLES)
        uber = registro_transacciones.objects.get(descripcion='Uber')
        self.assertEqual((uber.tipo, uber.origen, uber.categoria, uber.monto), ('GASTO', self.cheques, 'Transporte', D('168.88')))
        self.assertTrue(registro_transacciones.objects.filter(descripcion='TIENDA DE LA ESQUINA', categoria='Comida').exists())
        self.assertTrue(AliasComercio.objects.filter(propietario=self.user, texto_banco='TIENDA RARA', descripcion='TIENDA DE LA ESQUINA').exists())
        self.assertEqual(self.cheques.saldo(), D('10000') + D('23827.49') - D('168.88') - D('4888') - D('99.5'))

    def test_sincronizar_de_nuevo_marca_todo_como_repetido_y_no_duplica(self):
        importar_nuevos(self.conexion)
        r = self.client.post(reverse('sincronizar_banco', args=[self.conexion.id]), {'desde': hace(20).isoformat()})
        self.assertEqual((r.context['nuevos'], r.context['repetidos']), (0, N_IMPORTABLES))
        self.assertTrue(all(not reng['marcar'] for reng in r.context['renglones']))
        self.assertIn(hace(20).strftime('%d/%m/%Y'), r.context['nombre'])
        # Aunque el usuario marque todo y guarde, importar omite lo que ya está
        datos = {'fila': [str(i) for i in range(N_IMPORTABLES)]}
        self.client.post(reverse('confirmar_csv'), datos)
        self.assertEqual(registro_transacciones.objects.filter(propietario=self.user).count(), N_IMPORTABLES)

    def test_sincronizar_sin_cuentas_ligadas_manda_a_ligarlas(self):
        self.conexion.cuentas.update(cuenta=None)
        r = self.client.post(reverse('sincronizar_banco', args=[self.conexion.id]))
        self.assertRedirects(r, reverse('mapear_cuentas_banco', args=[self.conexion.id]))
        self.assertEqual(self.sesion.llamadas, [])

    def test_sincronizar_sin_movimientos_o_con_error_informa(self):
        self.sesion.respuestas[('GET', '/api/transactions/')] = {'count': 0, 'next': None, 'results': []}
        self.sesion.respuestas[('POST', '/api/transactions/')] = (201, [])
        r = self.client.post(reverse('sincronizar_banco', args=[self.conexion.id]))
        self.assertRedirects(r, reverse('bancos_conectados'))
        self.assertIn('no reporta movimientos nuevos', self.mensajes(r)[0])
        self.sesion.respuestas[('GET', '/api/transactions/')] = (500, [{'code': 'x', 'message': 'banco caído'}])
        r = self.client.post(reverse('sincronizar_banco', args=[self.conexion.id]))
        self.assertRedirects(r, reverse('bancos_conectados'))
        self.assertIn('banco caído', self.mensajes(r)[0])
        self.assertEqual(ConexionBancaria.objects.get(id=self.conexion.id).estado, 'ERROR')

    def test_desvincular_borra_la_conexion_y_el_link(self):
        r = self.client.post(reverse('desvincular_banco', args=[self.conexion.id]))
        self.assertRedirects(r, reverse('bancos_conectados'))
        self.assertFalse(ConexionBancaria.objects.filter(id=self.conexion.id).exists())
        self.assertEqual(self.sesion.rutas(), [('DELETE', f'/api/links/{LINK}/')])

    def test_las_conexiones_de_otro_usuario_no_se_ven(self):
        otro = User.objects.create_user('otro', password='x')
        self.client.force_login(otro)
        self.assertEqual(self.client.get(reverse('mapear_cuentas_banco', args=[self.conexion.id])).status_code, 404)
        self.assertEqual(self.client.post(reverse('sincronizar_banco', args=[self.conexion.id])).status_code, 404)
        self.assertEqual(self.client.post(reverse('desvincular_banco', args=[self.conexion.id])).status_code, 404)
        r = self.client.get(reverse('bancos_conectados'))
        self.assertNotContains(r, 'Tarjeta Oro')
        self.assertNotContains(r, 'vía Belvo')
        self.assertContains(r, 'Todavía no tienes bancos conectados')


# ---------------------------------------------------------------- command
class CommandSincronizarBancosTest(BaseBancos):

    def correr(self, *args):
        out = StringIO()
        call_command('sincronizar_bancos', *args, stdout=out)
        return out.getvalue()

    def test_importa_y_al_repetir_no_duplica(self):
        salida = self.correr('--usuario', 'mau')
        self.assertIn(f'{N_IMPORTABLES} movimientos, 0 parecen ya registrados, {N_IMPORTABLES} guardados', salida)
        self.assertIn(f'Total guardados: {N_IMPORTABLES}', salida)
        self.assertIn('Uber', salida)
        self.assertEqual(registro_transacciones.objects.filter(propietario=self.user).count(), N_IMPORTABLES)
        salida = self.correr('--usuario', 'mau', '--desde', hace(30).isoformat())
        self.assertIn(f'{N_IMPORTABLES} parecen ya registrados, 0 guardados', salida)
        self.assertIn(f'desde {hace(30)}', salida)
        self.assertEqual(registro_transacciones.objects.filter(propietario=self.user).count(), N_IMPORTABLES)

    def test_solo_ver_no_guarda_y_conexion_filtra(self):
        salida = self.correr('--usuario', 'mau', '--solo-ver', '--conexion', str(self.conexion.id))
        self.assertIn('no se guardó nada', salida)
        self.assertIn('PAGO TARJETA', salida)
        self.assertEqual(registro_transacciones.objects.count(), 0)
        with self.assertRaisesMessage(CommandError, 'no tiene bancos conectados'):
            self.correr('--usuario', 'mau', '--conexion', str(self.conexion.id + 99))

    def test_errores_de_uso(self):
        with self.assertRaisesMessage(CommandError, 'No existe el usuario'):
            self.correr('--usuario', 'nadie')
        with self.assertRaisesMessage(CommandError, 'AAAA-MM-DD'):
            self.correr('--usuario', 'mau', '--desde', '01/11/2026')
        self.conexion.cuentas.update(cuenta=None)
        self.assertIn('sin cuentas ligadas', self.correr('--usuario', 'mau'))

    def test_error_del_proveedor_se_reporta_y_sigue(self):
        self.sesion.respuestas[('GET', '/api/transactions/')] = (500, [{'code': 'x', 'message': 'banco caído'}])
        salida = self.correr('--usuario', 'mau')
        self.assertIn('banco caído', salida)
        self.assertIn('Total guardados: 0', salida)


# ================================================================ Syncfy
ID_USER = '5dde750d8c91e77a123e7013'
ID_CRED = '5e727097db79ef1a0b3193a2'
LINK_SYNCFY = f'{ID_USER}:{ID_CRED}'
TIPO_BANCO = '56cf4f5b784806cf028b4568'


def sobre(respuesta, code=200):
    """El sobre con el que Syncfy envuelve toda respuesta."""
    return {'rid': 'rid-1', 'code': code, 'errors': None, 'status': True, 'message': None, 'response': respuesta}


def ts_sf(dia, hora=12):
    return int(datetime.combine(dia, time(hora), tzinfo=ZONA_BANCOS).timestamp())


CUENTAS_SYNCFY = [
    {'id_account': 'sf-cheques', 'name': 'ACME Checking', 'number': '00001234', 'balance': 1099, 'currency': 'MXN',
     'account_type': 'Checking', 'is_disable': 0, 'id_site': 'site-normal', 'site': {'name': 'Normal', 'organization': 'Acme Bank'}},
    {'id_account': 'sf-oro', 'name': 'ACME Credit Card', 'number': '****9876', 'balance': -1500, 'currency': 'MXN',
     'account_type': 'Credit Card', 'is_disable': 0, 'site': {'name': 'Normal', 'organization': 'Acme Bank'}},
    {'id_account': 'sf-ahorro', 'name': 'ACME Savings', 'number': '5555', 'balance': 10, 'currency': 'MXN',
     'account_type': 'Savings', 'is_disable': 0},
    {'id_account': 'sf-vieja', 'name': 'Cerrada', 'account_type': 'Checking', 'is_disable': 1},
]


def txs(id, cuenta, fecha, monto, descripcion, pendiente=0, borrada=0):
    return {'id_transaction': id, 'id_account': cuenta, 'id_credential': ID_CRED, 'description': descripcion,
            'amount': monto, 'currency': 'MXN', 'dt_transaction': ts_sf(fecha), 'is_pending': pendiente,
            'is_deleted': borrada, 'is_disable': 0}


MOVIMIENTOS_SYNCFY = [
    txs('s1', 'sf-cheques', hace(2), -168.88, 'DLO*UBER RIDE    CIUDAD DE MEX'),
    txs('s2', 'sf-cheques', hace(5), 23827.49, 'ABONO NOMINA EMPRESA SA'),
    txs('s3', 'sf-oro', hace(3), -350.5, 'AMAZON MX'),
    txs('s4', 'sf-oro', hace(1), 1000, 'PAGO TARJETA'),
    txs('s5', 'sf-ahorro', hace(1), 50, 'INTERESES'),               # cuenta no ligada: se omite
    txs('s6', 'sf-cheques', hace(1), -99.5, 'TIENDA RARA', pendiente=1),
    txs('s7', 'sf-cheques', hace(4), -10, 'BORRADA', borrada=1),     # borrada en el banco: se omite
    txs('s8', 'sf-cheques', hace(200), -5, 'VIEJA'),                 # fuera del periodo: se omite
]
N_SYNCFY = 5   # s1, s2, s3, s4, s6


DT_REFRESH = ts_sf(hace(1), 23)   # Syncfy entró al banco anoche a las 23:00


def credencial_syncfy(twofa=0, ambiente=AMBIENTE_SANDBOX, code=200, can_sync=1, dt_refresh=DT_REFRESH):
    return {'id_credential': ID_CRED, 'is_twofa': twofa, 'can_sync': can_sync, 'code': code, 'id_environment': ambiente,
            'dt_refresh': dt_refresh, 'is_authorized': 1, 'ready_in': 0 if can_sync else 240}


def respuestas_syncfy(movimientos=None, cuentas=None, usuario_existente=False, twofa=0, ambiente=AMBIENTE_SANDBOX):
    movimientos = MOVIMIENTOS_SYNCFY if movimientos is None else movimientos
    cuentas = CUENTAS_SYNCFY if cuentas is None else cuentas

    def usuarios(url, kwargs):
        params = kwargs.get('params') or {}
        if params.get('id_external') and not usuario_existente:
            return sobre([])
        return sobre([{'id_user': ID_USER, 'id_external': params.get('id_external') or 'finanzas-1', 'name': 'finanzas-1'}])

    def transacciones(url, kwargs):
        params = kwargs.get('params') or {}
        skip, limit = int(params.get('skip', 0)), int(params.get('limit', 500))
        return sobre(movimientos[skip:skip + limit])

    return {
        ('GET', '/v1/users'): usuarios,
        ('POST', '/v1/users'): sobre({'id_user': ID_USER, 'id_external': 'finanzas-1', 'name': 'finanzas-1'}),
        ('POST', '/v1/sessions'): sobre({'token': 'tok-sesion'}),
        ('GET', '/v1/accounts'): sobre(cuentas),
        ('GET', '/v1/credentials'): sobre([credencial_syncfy(twofa=twofa, ambiente=ambiente)]),
        ('PUT', f'/v1/credentials/{ID_CRED}/pulls'): sobre({'id_credential': ID_CRED, 'id_job': 'job-1',
                                                           'status': f'https://sync.paybook.com/v1/jobs/job-1/status'}),
        ('GET', '/v1/jobs/job-1/status'): sobre([{'code': 100}, {'code': 102}, {'code': 200}]),
        ('GET', '/v1/transactions'): transacciones,
        ('DELETE', f'/v1/credentials/{ID_CRED}'): sobre(True),
        ('GET', '/v1/catalogues/organizations/sites'): sobre([
            {'id_site_organization': 'org-acme', 'id_site_organization_type': TIPO_BANCO, 'name': 'Acme Bank',
             'avatar': '/assets/acme', 'sites': [{'id_site': 'site-normal', 'name': 'Normal'}, {'id_site': 'site-token', 'name': 'Token'}]},
            {'id_site_organization': 'org-sat', 'id_site_organization_type': 'otro-tipo', 'name': 'SAT',
             'sites': [{'id_site': 'site-sat', 'name': 'SAT'}]},
        ]),
    }


def syncfy_falso(sesion, api_key='key-prueba', sandbox=True):
    class SyncfyFalso(Syncfy):
        def __init__(self, **kwargs):
            super().__init__(api_key=api_key, sandbox=sandbox, session=sesion)
    return SyncfyFalso


class BaseSyncfy(TestCase):
    """Usuario con dos cuentas y Syncfy simulado como proveedor por defecto."""

    def setUp(self):
        self.user = User.objects.create_user('mau', password='x')
        self.cheques = Cuenta.objects.create(propietario=self.user, nombre='Acme Cheques', tipo='DEBITO', saldo_inicial=D('10000'))
        self.oro = Cuenta.objects.create(propietario=self.user, nombre='Acme Oro', tipo='CREDITO')
        self.sesion = SesionFalsa(respuestas_syncfy(), host='syncfy.com')
        for parche in (patch.dict(bancos.PROVEEDORES, {'syncfy': syncfy_falso(self.sesion)}),
                       patch.object(bancos, 'PROVEEDOR_POR_DEFECTO', 'syncfy')):
            parche.start()
            self.addCleanup(parche.stop)
        self.syncfy = obtener_proveedor()
        self.mapeo = {'sf-cheques': self.cheques, 'sf-oro': self.oro}

    def conexion_lista(self):
        conexion = ConexionBancaria.objects.create(propietario=self.user, proveedor='syncfy', link_id=LINK_SYNCFY,
                                                   institucion='site-normal', institucion_nombre='Acme Bank · Normal')
        CuentaVinculada.objects.create(conexion=conexion, id_externo='sf-cheques', nombre='ACME Checking',
                                       numero='00001234', categoria='CHECKING_ACCOUNT', cuenta=self.cheques)
        CuentaVinculada.objects.create(conexion=conexion, id_externo='sf-oro', nombre='ACME Credit Card',
                                       numero='****9876', categoria='CREDIT_CARD', cuenta=self.oro)
        CuentaVinculada.objects.create(conexion=conexion, id_externo='sf-ahorro', nombre='ACME Savings', categoria='SAVINGS_ACCOUNT')
        return conexion


class SyncfyClienteTest(BaseSyncfy):
    def test_llaves_del_entorno_y_sin_llaves_no_sale_a_la_red(self):
        with patch.dict('os.environ', {'SYNCFY_API_KEY': '', 'SYNCFY_SANDBOX': '', 'SYNCFY_URL': ''}):
            s = Syncfy(session=self.sesion)
            self.assertFalse(s.configurado)
            self.assertTrue(s.es_sandbox)
            with self.assertRaises(ProveedorNoConfigurado):
                s.crear_token_widget(self.user)
        self.assertEqual(self.sesion.llamadas, [])
        with patch.dict('os.environ', {'SYNCFY_API_KEY': ' abc ', 'SYNCFY_SANDBOX': '0', 'SYNCFY_URL': 'https://opendata-api.syncfy.com/'}):
            s = Syncfy(session=self.sesion)
            self.assertEqual((s.configurado, s.es_sandbox, s.url, s.api_key), (True, False, 'https://opendata-api.syncfy.com', 'abc'))

    def test_proveedor_por_defecto(self):
        with patch.object(bancos, 'PROVEEDOR_POR_DEFECTO', None):
            with patch.dict('os.environ', {'BANCOS_PROVEEDOR': 'belvo'}):
                self.assertEqual(bancos.proveedor_por_defecto(), 'belvo')
            with patch.dict('os.environ', {'BANCOS_PROVEEDOR': 'inventado'}):
                self.assertEqual(bancos.proveedor_por_defecto(), 'syncfy')     # el primero con llaves (el falso)
                self.assertIsInstance(obtener_proveedor(), Syncfy)
        self.assertIsInstance(obtener_proveedor('belvo'), Belvo)               # las conexiones viejas siguen con Belvo
        with self.assertRaises(ErrorProveedor):
            obtener_proveedor('inventado')

    def test_el_usuario_se_registra_una_vez_y_queda_cifrado(self):
        token = self.syncfy.crear_token_widget(self.user)
        self.assertEqual(token, {'access': 'tok-sesion', 'id_user': ID_USER})
        self.assertEqual(self.sesion.rutas(), [('GET', '/v1/users'), ('POST', '/v1/users'), ('POST', '/v1/sessions')])
        _, _, kwargs = self.sesion.llamadas[1]
        self.assertEqual(kwargs['json'], {'id_external': f'finanzas-{self.user.pk}', 'name': f'finanzas-{self.user.pk}'})  # ni nombre ni correo
        self.assertEqual(kwargs['headers']['Authorization'], 'api_key api_key=key-prueba')
        registro = UsuarioProveedor.objects.get(propietario=self.user, proveedor='syncfy')
        self.assertEqual(registro.id_externo, ID_USER)
        with connection.cursor() as cur:
            cur.execute('SELECT id_externo FROM finanzas_usuarioproveedor WHERE id = %s', [registro.id])
            self.assertTrue(cur.fetchone()[0].startswith('enc:v1:'))
        # La segunda vez ya no crea el usuario en Syncfy
        self.syncfy.crear_token_widget(self.user)
        self.assertEqual(self.sesion.rutas('POST').count(('POST', '/v1/users')), 1)
        self.assertEqual(UsuarioProveedor.objects.count(), 1)

    def test_el_prefijo_del_id_externo_se_configura_por_instalacion(self):
        # Desarrollo y producción comparten la cuenta de Syncfy: cada instalación lleva su prefijo.
        with patch.dict('os.environ', {'SYNCFY_ID_PREFIJO': ' prod '}):
            self.assertEqual(Syncfy(api_key='x')._id_externo(self.user), f'prod-{self.user.pk}')
        with patch.dict('os.environ', {'SYNCFY_ID_PREFIJO': ''}):
            self.assertEqual(Syncfy(api_key='x')._id_externo(self.user), f'finanzas-{self.user.pk}')
        self.assertEqual(Syncfy(api_key='x', prefijo='vps')._id_externo(self.user), f'vps-{self.user.pk}')

    def test_reutiliza_el_usuario_que_ya_existe_en_syncfy(self):
        sesion = SesionFalsa(respuestas_syncfy(usuario_existente=True), host='syncfy.com')
        s = syncfy_falso(sesion)()
        self.assertEqual(s.id_usuario(self.user), ID_USER)
        self.assertEqual(sesion.rutas(), [('GET', '/v1/users')])
        self.assertEqual(UsuarioProveedor.objects.get().id_externo, ID_USER)

    def test_si_el_usuario_guardado_es_de_otro_ambiente_lo_reinscribe(self):
        """Al pasar de la API key de sandbox a la de producción, Syncfy contesta 401 "Invalid user" para el
        id_user guardado: se vuelve a resolver por el id externo y se actualiza el registro."""
        UsuarioProveedor.objects.create(propietario=self.user, proveedor='syncfy', id_externo='id-sandbox-viejo')
        respuestas = respuestas_syncfy()
        respuestas[('POST', '/v1/sessions')] = lambda url, kwargs: (
            (401, {'code': 401, 'status': False, 'message': 'Invalid user', 'errors': None, 'response': None})
            if kwargs['json']['id_user'] == 'id-sandbox-viejo' else sobre({'token': 'tok-prod'}))
        sesion = SesionFalsa(respuestas, host='syncfy.com')
        token = syncfy_falso(sesion)().crear_token_widget(self.user)
        self.assertEqual(token, {'access': 'tok-prod', 'id_user': ID_USER})
        self.assertEqual(sesion.rutas(), [('POST', '/v1/sessions'), ('GET', '/v1/users'), ('POST', '/v1/users'), ('POST', '/v1/sessions')])
        self.assertEqual(UsuarioProveedor.objects.get(propietario=self.user, proveedor='syncfy').id_externo, ID_USER)
        self.assertEqual(UsuarioProveedor.objects.count(), 1)
        # Cualquier otro 401 sin token sigue siendo la API key
        respuestas[('POST', '/v1/sessions')] = (401, {'code': 401, 'status': False, 'message': 'Unauthorized'})
        with self.assertRaisesMessage(ErrorProveedor, 'SYNCFY_API_KEY'):
            syncfy_falso(sesion)().crear_token_widget(self.user)

    def test_diagnostico_distingue_sandbox_de_produccion(self):
        info = self.syncfy.diagnostico()
        self.assertEqual((info['usuarios'], info['sitios'], info['sitios_reales'], info['ambiente']), (1, 3, ['SAT'], 'sandbox'))
        self.assertEqual(info['ambientes'], {AMBIENTE_SANDBOX})
        sesion = SesionFalsa(respuestas_syncfy(ambiente=AMBIENTE_PRODUCCION), host='syncfy.com')
        self.assertEqual(syncfy_falso(sesion)().diagnostico()['ambiente'], 'produccion')
        sesion = SesionFalsa({('GET', '/v1/users'): sobre([])}, host='syncfy.com')      # llave nueva sin usuarios
        info = syncfy_falso(sesion)().diagnostico()
        self.assertEqual((info['usuarios'], info['ambiente']), (0, None))
        self.assertEqual(sesion.rutas(), [('GET', '/v1/users')])

    def test_command_syncfy_diagnostico(self):
        salida = StringIO()
        call_command('syncfy_diagnostico', '--usuario', 'mau', stdout=salida)
        texto = salida.getvalue()
        self.assertIn(f"configurada (10 caracteres, termina en {self.syncfy.api_key[-4:]}", texto)
        self.assertNotIn(self.syncfy.api_key, texto)  # la llave completa nunca se imprime
        self.assertIn("registrado en Syncfy", texto)
        self.assertIn("Ambiente: SANDBOX", texto)
        self.assertIn(('POST', '/v1/users'), self.sesion.rutas())
        with self.assertRaisesMessage(CommandError, "No existe el usuario"):
            call_command('syncfy_diagnostico', '--usuario', 'nadie', stdout=StringIO())
        sesion = SesionFalsa({}, host='syncfy.com')
        with patch.dict('os.environ', {'SYNCFY_API_KEY': ''}), \
             patch.dict(bancos.PROVEEDORES, {'syncfy': syncfy_falso(sesion, api_key='')}):
            with self.assertRaisesMessage(CommandError, "SYNCFY_API_KEY"):
                call_command('syncfy_diagnostico', stdout=StringIO())
        self.assertEqual(sesion.llamadas, [])

    def test_link_desde_widget_lo_arma_el_servidor(self):
        self.assertEqual(self.syncfy.link_desde_widget(ID_CRED, self.user), LINK_SYNCFY)
        self.assertEqual(self.syncfy.link_desde_widget(f'otro-usuario:{ID_CRED}', self.user), LINK_SYNCFY)   # no se cuela otro id_user
        with self.assertRaises(ErrorProveedor):
            self.syncfy.link_desde_widget('', self.user)
        with self.assertRaises(ErrorProveedor):
            self.syncfy.cuentas('sin-dos-puntos')

    def test_cuentas_con_sesion_bearer_y_tipos(self):
        cuentas = self.syncfy.cuentas(LINK_SYNCFY)
        self.assertEqual([c.id for c in cuentas], ['sf-cheques', 'sf-oro', 'sf-ahorro'])      # la deshabilitada no
        self.assertEqual([c.categoria for c in cuentas], ['CHECKING_ACCOUNT', 'CREDIT_CARD', 'SAVINGS_ACCOUNT'])
        self.assertEqual([c.tipo_cuenta for c in cuentas], ['DEBITO', 'CREDITO', 'AHORRO'])
        self.assertEqual((cuentas[0].nombre, cuentas[0].numero, cuentas[0].saldo, cuentas[0].institucion),
                         ('ACME Checking', '00001234', D('1099'), 'Acme Bank'))
        self.assertEqual(self.sesion.rutas(), [('POST', '/v1/sessions'), ('GET', '/v1/accounts')])   # sin tocar /users: el id_user viene en el link
        _, _, kwargs = self.sesion.llamadas[-1]
        self.assertEqual(kwargs['headers']['Authorization'], 'Bearer tok-sesion')
        self.assertEqual(kwargs['params']['id_credential'], ID_CRED)

    def test_movimientos_signo_fechas_pendientes_y_borrados(self):
        filas = self.syncfy.movimientos(LINK_SYNCFY, hace(30), self.mapeo)
        self.assertEqual(len(filas), N_SYNCFY)
        self.assertEqual([f['fecha'] for f in filas], sorted(f['fecha'] for f in filas))
        por_banco = {f['banco']: f for f in filas}
        uber = por_banco['DLO*UBER RIDE CIUDAD DE MEX']
        self.assertEqual((uber['tipo'], uber['origen'], uber['categoria'], uber['monto'], uber['entra'], uber['nota'], uber['fecha']),
                         ('GASTO', 'Acme Cheques', 'Gastos varios', D('168.88'), False, NOTA_SIN_CATEGORIA, hace(2)))
        nomina = por_banco['ABONO NOMINA EMPRESA SA']
        self.assertEqual((nomina['tipo'], nomina['destino'], nomina['monto']), ('INGRESO', 'Acme Cheques', D('23827.49')))
        pago = por_banco['PAGO TARJETA']
        self.assertEqual((pago['tipo'], pago['origen'], pago['destino'], pago['categoria'], pago['nota']),
                         ('TRANSFERENCIA', '', 'Acme Oro', 'Deudas', NOTA_PAGO_TARJETA))
        rara = por_banco['TIENDA RARA']
        self.assertIn('pendiente', rara['nota'])
        self.assertNotIn('_orden', rara)
        self.assertNotIn('INTERESES', por_banco)
        self.assertNotIn('BORRADA', por_banco)
        self.assertNotIn('VIEJA', por_banco)
        # Pidió refrescar la credencial (sin 2FA), esperó a que el job terminara, releyó la credencial y pidió
        # las transacciones del periodo, todo con la sesión del usuario
        self.assertEqual(self.sesion.rutas(), [('POST', '/v1/sessions'), ('GET', '/v1/credentials'),
                                               ('PUT', f'/v1/credentials/{ID_CRED}/pulls'), ('GET', '/v1/jobs/job-1/status'),
                                               ('GET', '/v1/credentials'), ('GET', '/v1/transactions')])
        self.assertIn(f'acaba de revisar el banco (último dato del banco en Syncfy: {_fecha_hora(DT_REFRESH)})', self.syncfy.aviso)
        params = self.sesion.llamadas[-1][2]['params']
        self.assertEqual((params['id_credential'], params['dt_transaction_from'], params['skip']), (ID_CRED, ts_sf(hace(30), 0), 0))
        self.assertEqual(datetime.fromtimestamp(params['dt_transaction_to'], tz=ZONA_BANCOS).date(), HOY)

    def test_pagina_y_no_refresca_credenciales_con_token(self):
        with patch('finanzas.bancos.syncfy.POR_PAGINA', 3):
            filas = self.syncfy.movimientos(LINK_SYNCFY, hace(30), self.mapeo)
        self.assertEqual(len(filas), N_SYNCFY)
        self.assertEqual(self.sesion.rutas().count(('GET', '/v1/transactions')), 3)     # 8 movimientos de 3 en 3
        sesion = SesionFalsa(respuestas_syncfy(twofa=1), host='syncfy.com')
        syncfy_falso(sesion)().movimientos(LINK_SYNCFY, hace(30), self.mapeo)
        self.assertNotIn(('PUT', f'/v1/credentials/{ID_CRED}/pulls'), sesion.rutas())

    def test_espera_a_que_termine_el_refresco_antes_de_leer(self):
        """El pull de Syncfy tarda 30-60 s: se consulta el job hasta que sale de 1xx y solo entonces se leen
        las transacciones (antes se leían 2 s después de pedirlo y lo nuevo salía hasta la siguiente vez)."""
        pasos = [[{'code': 100}], [{'code': 100}, {'code': 101}], [{'code': 100}, {'code': 101}, {'code': 102}],
                 [{'code': 100}, {'code': 101}, {'code': 102}, {'code': 200}]]
        consultas = []

        def estado_job(url, kwargs):
            consultas.append(url)
            return sobre(pasos[min(len(consultas), len(pasos)) - 1])

        self.sesion.respuestas[('GET', '/v1/jobs/job-1/status')] = estado_job
        with patch('finanzas.bancos.syncfy.INTERVALO_REFRESCO', 0):
            filas = self.syncfy.movimientos(LINK_SYNCFY, hace(30), self.mapeo)
        self.assertEqual(len(filas), N_SYNCFY)
        self.assertEqual(len(consultas), 4)                                    # 100, 101, 102 y por fin 200
        rutas = self.sesion.rutas()
        self.assertLess(rutas.index(('GET', '/v1/jobs/job-1/status')), rutas.index(('GET', '/v1/transactions')))
        self.assertIn('acaba de revisar el banco', self.syncfy.aviso)

    def test_si_el_refresco_no_termina_a_tiempo_lee_lo_que_hay_y_avisa(self):
        self.sesion.respuestas[('GET', '/v1/jobs/job-1/status')] = sobre([{'code': 100}])
        lecturas = []

        def credencial(url, kwargs):
            lecturas.append(url)
            return sobre([credencial_syncfy(code=200 if len(lecturas) == 1 else 102, can_sync=1 if len(lecturas) == 1 else 0)])

        self.sesion.respuestas[('GET', '/v1/credentials')] = credencial
        with patch('finanzas.bancos.syncfy.ESPERA_REFRESCO', 0):
            filas = self.syncfy.movimientos(LINK_SYNCFY, hace(30), self.mapeo)
        self.assertEqual(len(filas), N_SYNCFY)                                 # lo que Syncfy ya tenía
        self.assertEqual(self.sesion.rutas().count(('GET', '/v1/jobs/job-1/status')), 1)
        self.assertIn('sigue revisando el banco', self.syncfy.aviso)
        self.assertIn('vuelve a sincronizar en un minuto', self.syncfy.aviso)

    def test_si_hace_poco_se_refresco_no_pide_otro_pull(self):
        # can_sync 0 y ya terminado: Syncfy no deja otro pull en 5 minutos; se lee lo que hay
        self.sesion.respuestas[('GET', '/v1/credentials')] = sobre([credencial_syncfy(can_sync=0, code=200)])
        self.assertEqual(len(self.syncfy.movimientos(LINK_SYNCFY, hace(30), self.mapeo)), N_SYNCFY)
        self.assertNotIn(('PUT', f'/v1/credentials/{ID_CRED}/pulls'), self.sesion.rutas())
        self.assertIn('hace menos de 5 minutos', self.syncfy.aviso)
        # can_sync 0 y en curso (otro refresco corriendo): se espera a que la credencial salga de 1xx
        lecturas = []

        def credencial(url, kwargs):
            lecturas.append(url)
            return sobre([credencial_syncfy(can_sync=0, code=102 if len(lecturas) < 3 else 200)])

        sesion = SesionFalsa(respuestas_syncfy(), host='syncfy.com')
        sesion.respuestas[('GET', '/v1/credentials')] = credencial
        s = syncfy_falso(sesion)()
        with patch('finanzas.bancos.syncfy.INTERVALO_REFRESCO', 0):
            self.assertEqual(len(s.movimientos(LINK_SYNCFY, hace(30), self.mapeo)), N_SYNCFY)
        self.assertNotIn(('PUT', f'/v1/credentials/{ID_CRED}/pulls'), sesion.rutas())
        self.assertGreaterEqual(len(lecturas), 3)
        self.assertIn('hace menos de 5 minutos', s.aviso)

    def test_si_el_banco_rechaza_el_refresco_avisa_y_lee_lo_que_hay(self):
        lecturas = []

        def credencial(url, kwargs):
            lecturas.append(url)
            return sobre([credencial_syncfy(code=200 if len(lecturas) == 1 else 401)])

        self.sesion.respuestas[('GET', '/v1/credentials')] = credencial
        self.sesion.respuestas[('GET', '/v1/jobs/job-1/status')] = sobre([{'code': 100}, {'code': 401}])
        self.assertEqual(len(self.syncfy.movimientos(LINK_SYNCFY, hace(30), self.mapeo)), N_SYNCFY)
        self.assertIn('no pudo actualizar el banco (código 401', self.syncfy.aviso)
        # Credencial con 2FA: ni pull ni aviso
        sesion = SesionFalsa(respuestas_syncfy(twofa=1), host='syncfy.com')
        s = syncfy_falso(sesion)()
        s.movimientos(LINK_SYNCFY, hace(30), self.mapeo)
        self.assertEqual(s.aviso, '')

    def test_si_la_sesion_caduca_abre_otra_y_reintenta(self):
        intentos = []

        def cuentas(url, kwargs):
            intentos.append(kwargs['headers']['Authorization'])
            if len(intentos) == 1:
                return (401, {'code': 401, 'status': False, 'message': 'Unauthorized', 'errors': None, 'response': None})
            return sobre(CUENTAS_SYNCFY)

        respuestas = respuestas_syncfy()
        respuestas[('GET', '/v1/accounts')] = cuentas
        sesion = SesionFalsa(respuestas, host='syncfy.com')
        self.assertEqual(len(syncfy_falso(sesion)().cuentas(LINK_SYNCFY)), 3)
        self.assertEqual(sesion.rutas(), [('POST', '/v1/sessions'), ('GET', '/v1/accounts'), ('POST', '/v1/sessions'), ('GET', '/v1/accounts')])

    def test_errores_de_syncfy_se_traducen_y_refrescar_no_detiene(self):
        respuestas = respuestas_syncfy()
        respuestas[('GET', '/v1/credentials')] = (500, {'code': 500, 'status': False, 'message': 'Internal Server Error'})
        respuestas[('GET', '/v1/accounts')] = (200, {'code': 400, 'status': False, 'message': 'Bad Request',
                                                     'errors': [{'message': 'id_credential inválido'}], 'response': None})
        sesion = SesionFalsa(respuestas, host='syncfy.com')
        s = syncfy_falso(sesion)()
        self.assertEqual(len(s.movimientos(LINK_SYNCFY, hace(30), self.mapeo)), N_SYNCFY)    # el refresco falló y siguió
        with self.assertRaisesMessage(ErrorProveedor, 'id_credential inválido'):
            s.cuentas(LINK_SYNCFY)
        respuestas[('POST', '/v1/sessions')] = (401, {'code': 401, 'status': False, 'message': 'Unauthorized'})
        with self.assertRaisesMessage(ErrorProveedor, 'SYNCFY_API_KEY'):
            syncfy_falso(sesion)().cuentas(LINK_SYNCFY)
        respuestas[('POST', '/v1/sessions')] = (402, {'code': 402, 'status': False, 'message': 'Payment Required'})
        with self.assertRaisesMessage(ErrorProveedor, '402'):
            syncfy_falso(sesion)().cuentas(LINK_SYNCFY)

    def test_instituciones_y_eliminar_link(self):
        instituciones = self.syncfy.instituciones()
        self.assertEqual([(i.id, i.nombre, i.tipo) for i in instituciones],
                         [('site-normal', 'Acme Bank · Normal', 'bank'), ('site-token', 'Acme Bank · Token', 'bank'), ('site-sat', 'SAT', 'other')])
        self.syncfy.eliminar_link(LINK_SYNCFY)
        self.assertEqual(self.sesion.rutas()[-1], ('DELETE', f'/v1/credentials/{ID_CRED}'))
        self.assertEqual(self.sesion.llamadas[-1][2]['headers']['Authorization'], 'Bearer tok-sesion')
        sesion = SesionFalsa({('GET', '/v1/users'): sobre([])}, host='syncfy.com')
        self.assertEqual(syncfy_falso(sesion)().instituciones(), [])                      # sin usuarios no hay sesión para el catálogo


class VistasSyncfyTest(BaseSyncfy):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def test_conectar_abre_el_widget_de_syncfy(self):
        r = self.client.get(reverse('conectar_banco'))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'id="widget"')
        self.assertContains(r, 'data-token="tok-sesion"')
        self.assertContains(r, 'data-sandbox="1"')
        self.assertContains(r, 'syncfy-authentication-widget.js')
        self.assertContains(r, 'bancos_conectar_syncfy.js')
        self.assertContains(r, 'name="institucion_nombre"')
        self.assertContains(r, '(Sandbox)')                         # cómo se reconocen los bancos simulados
        self.assertContains(r, 'id="aviso-rechazo"')
        self.assertContains(r, 'solo acepta usuario <span class="font-mono">test</span>')
        self.assertNotContains(r, 'belvo-widget')

    def test_post_del_widget_crea_la_conexion_con_el_link_compuesto(self):
        r = self.client.post(reverse('conectar_banco'), {'link_id': ID_CRED, 'institucion': 'site-normal',
                                                         'institucion_nombre': 'Acme Bank · Normal'})
        conexion = ConexionBancaria.objects.get(propietario=self.user)
        self.assertRedirects(r, reverse('mapear_cuentas_banco', args=[conexion.id]))
        self.assertEqual((conexion.proveedor, conexion.link_id, conexion.institucion, conexion.institucion_nombre),
                         ('syncfy', LINK_SYNCFY, 'site-normal', 'Acme Bank · Normal'))
        self.assertEqual(conexion.cuentas.count(), 3)
        self.assertNotIn(('GET', '/v1/catalogues/organizations/sites'), self.sesion.rutas())   # el nombre vino del widget

    def test_post_sin_nombre_lo_busca_en_el_catalogo(self):
        self.client.post(reverse('conectar_banco'), {'link_id': ID_CRED, 'institucion': 'site-token'})
        self.assertEqual(ConexionBancaria.objects.get().institucion_nombre, 'Acme Bank · Token')

    def test_bancos_conectados_avisa_sandbox_o_variables(self):
        r = self.client.get(reverse('bancos_conectados'))
        self.assertContains(r, 'Modo sandbox de Syncfy')
        sesion = SesionFalsa({}, host='syncfy.com')
        with patch.dict('os.environ', {'SYNCFY_API_KEY': ''}), \
             patch.dict(bancos.PROVEEDORES, {'syncfy': syncfy_falso(sesion, api_key='')}):   # sin llave ni en .env
            r = self.client.get(reverse('bancos_conectados'))
            self.assertContains(r, 'Falta configurar')
            self.assertContains(r, 'SYNCFY_API_KEY')
            self.assertNotContains(r, reverse('conectar_banco'))
            r = self.client.get(reverse('conectar_banco'))
            self.assertRedirects(r, reverse('bancos_conectados'))
        self.assertEqual(sesion.llamadas, [])

    def test_sincronizar_revisar_guardar_y_repetir(self):
        conexion = self.conexion_lista()
        r = self.client.post(reverse('sincronizar_banco', args=[conexion.id]))
        self.assertEqual(r.status_code, 200)
        self.assertTemplateUsed(r, 'subir_csv_revisar.html')
        self.assertContains(r, 'Acme Bank · Normal vía Syncfy')
        self.assertIn(f'último dato del banco en Syncfy: {_fecha_hora(DT_REFRESH)}',
                      [str(m) for m in get_messages(r.wsgi_request)][0])
        self.assertEqual((r.context['nuevos'], r.context['repetidos'], r.context['por_revisar']), (N_SYNCFY, 0, N_SYNCFY))
        pendiente = self.client.session['csv_pendiente']
        datos = {'fila': [str(i) for i in range(N_SYNCFY)]}
        for i, f in enumerate(pendiente['filas']):
            datos[f'desc_{i}'], datos[f'cat_{i}'] = f['descripcion'], f['categoria']
            if f['descripcion'] == 'DLO*UBER RIDE CIUDAD DE MEX':
                datos[f'desc_{i}'], datos[f'cat_{i}'] = 'Uber', 'Transporte'
        r = self.client.post(reverse('confirmar_csv'), datos)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(registro_transacciones.objects.filter(propietario=self.user).count(), N_SYNCFY)
        uber = registro_transacciones.objects.get(descripcion='Uber')
        self.assertEqual((uber.tipo, uber.origen, uber.categoria, uber.monto), ('GASTO', self.cheques, 'Transporte', D('168.88')))
        self.assertTrue(AliasComercio.objects.filter(propietario=self.user, texto_banco='DLO*UBER RIDE CIUDAD DE MEX', descripcion='Uber').exists())
        self.assertEqual(self.cheques.saldo(), D('10000') + D('23827.49') - D('168.88') - D('99.5'))
        conexion.refresh_from_db()
        self.assertIsNotNone(conexion.ultima_sincronizacion)
        # Otra vez: todo repetido y desmarcado; aunque se guarde, no duplica
        r = self.client.post(reverse('sincronizar_banco', args=[conexion.id]), {'desde': hace(30).isoformat()})
        self.assertEqual((r.context['nuevos'], r.context['repetidos']), (0, N_SYNCFY))
        self.assertTrue(all(not reng['marcar'] for reng in r.context['renglones']))
        self.client.post(reverse('confirmar_csv'), {'fila': [str(i) for i in range(N_SYNCFY)]})
        self.assertEqual(registro_transacciones.objects.filter(propietario=self.user).count(), N_SYNCFY)

    def test_desvincular_borra_la_credencial_en_syncfy(self):
        conexion = self.conexion_lista()
        r = self.client.post(reverse('desvincular_banco', args=[conexion.id]))
        self.assertRedirects(r, reverse('bancos_conectados'))
        self.assertFalse(ConexionBancaria.objects.filter(id=conexion.id).exists())
        self.assertEqual(self.sesion.rutas()[-1], ('DELETE', f'/v1/credentials/{ID_CRED}'))

    def test_command_sincronizar_bancos_con_syncfy(self):
        self.conexion_lista()
        salida = StringIO()
        call_command('sincronizar_bancos', '--usuario', 'mau', stdout=salida)
        self.assertIn(f'Total guardados: {N_SYNCFY}', salida.getvalue())
        self.assertIn(f'último dato del banco en Syncfy: {_fecha_hora(DT_REFRESH)}', salida.getvalue())
        self.assertEqual(registro_transacciones.objects.filter(propietario=self.user).count(), N_SYNCFY)
        call_command('sincronizar_bancos', '--usuario', 'mau', '--desde', hace(30).isoformat(), stdout=salida)
        self.assertIn('Total guardados: 0', salida.getvalue())
        self.assertEqual(registro_transacciones.objects.filter(propietario=self.user).count(), N_SYNCFY)
