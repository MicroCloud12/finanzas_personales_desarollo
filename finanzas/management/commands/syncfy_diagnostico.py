"""
Dice qué ve la SYNCFY_API_KEY del .env: si Syncfy la acepta y si es del ambiente de sandbox (bancos
simulados, usuario test / contraseña test) o de producción (bancos reales).

    python manage.py syncfy_diagnostico
        Usuarios registrados con esa llave, catálogo y ambiente.

    python manage.py syncfy_diagnostico --usuario mauricio
        Además registra (o reinscribe) a ese usuario en Syncfy antes de revisar, como lo haría
        Conectar banco; útil con una llave nueva que todavía no tiene usuarios.
"""
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError

from finanzas.bancos import ErrorProveedor, obtener_proveedor


class Command(BaseCommand):
    help = "Revisa la SYNCFY_API_KEY del .env: si Syncfy la acepta y si es de sandbox o de producción."

    def add_arguments(self, parser):
        parser.add_argument('--usuario', help="username que registrar en Syncfy antes de revisar")

    def handle(self, *args, **opts):
        proveedor = obtener_proveedor('syncfy')
        self.stdout.write(f"URL: {proveedor.url}")
        # Solo los últimos 4 caracteres, igual que los enmascara el panel de Syncfy, para saber cuál llave se pegó.
        self.stdout.write("SYNCFY_API_KEY: " + (
            f"configurada ({len(proveedor.api_key)} caracteres, termina en {proveedor.api_key[-4:]}; compárala con la del panel)"
            if proveedor.configurado else "FALTA"))
        self.stdout.write(f"SYNCFY_SANDBOX: {'1 (widget en modo de prueba)' if proveedor.es_sandbox else '0'}")
        if not proveedor.configurado:
            raise CommandError("Pon SYNCFY_API_KEY en el .env (ver README, sección 'Conexión bancaria').")
        try:
            if opts.get('usuario'):
                try:
                    usuario = User.objects.get(username=opts['usuario'])
                except User.DoesNotExist:
                    raise CommandError(f"No existe el usuario {opts['usuario']!r}")
                proveedor.crear_token_widget(usuario)
                self.stdout.write(f"Usuario {usuario.username!r} registrado en Syncfy con esta llave.")
            info = proveedor.diagnostico()
        except ErrorProveedor as e:
            raise CommandError(str(e))

        self.stdout.write(f"Usuarios registrados en este ambiente: {info['usuarios']}")
        self.stdout.write(f"Sitios en el catálogo: {info['sitios']} (reales: {len(info['sitios_reales'])})")
        for nombre in info['sitios_reales'][:10]:
            self.stdout.write(f"  - {nombre}")
        if info['ambiente'] == 'sandbox':
            self.stdout.write(self.style.WARNING(
                "Ambiente: SANDBOX. Esta llave solo ve bancos simulados (usuario test / contraseña test). Para bancos "
                "reales pega la llave de PRODUCCIÓN que muestra el Escritorio del panel de Syncfy (si el panel solo "
                "muestra Sandbox, hay que pedir producción a Syncfy; README, 'Pasar a producción')."))
            if not proveedor.es_sandbox:
                self.stdout.write(self.style.WARNING("SYNCFY_SANDBOX=0 con una llave de sandbox: deja SYNCFY_SANDBOX=1 mientras tanto."))
        elif info['ambiente'] == 'produccion':
            self.stdout.write(self.style.SUCCESS("Ambiente: PRODUCCIÓN. Esta llave ve bancos reales."))
            if proveedor.es_sandbox:
                self.stdout.write(self.style.WARNING("SYNCFY_SANDBOX=1 con una llave de producción: pon SYNCFY_SANDBOX=0 y reinicia el servidor."))
        else:
            self.stdout.write("Ambiente: sin datos para saberlo (no hay usuarios registrados con esta llave). "
                              "Corre de nuevo con --usuario <tu username>.")
