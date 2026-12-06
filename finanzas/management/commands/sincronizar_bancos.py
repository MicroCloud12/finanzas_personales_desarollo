"""
Sincroniza las conexiones bancarias (Belvo…) de un usuario sin pasar por la pantalla: trae los
movimientos desde la última sincronización y guarda los que no parecen ya registrados (mismo criterio
que la pantalla de revisión: monto, dirección y fecha ±3 días).

    python manage.py sincronizar_bancos --usuario mauricio
        Todas sus conexiones activas, desde la última sincronización (90 días la primera vez).

    python manage.py sincronizar_bancos --usuario mauricio --desde 2026-11-01
        Desde esa fecha (lo que ya esté registrado no se duplica).

    python manage.py sincronizar_bancos --usuario mauricio --conexion 3
        Solo esa conexión (el número sale en la pantalla Bancos conectados o en este mismo reporte).

    python manage.py sincronizar_bancos --usuario mauricio --solo-ver
        Muestra lo que traería sin guardar nada.

Las llaves del proveedor salen de las variables de entorno (BELVO_SECRET_ID, BELVO_SECRET_PASSWORD).
"""
from datetime import date

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError

from finanzas.bancos import ErrorProveedor, obtener_proveedor
from finanzas.bancos.models import ConexionBancaria
from finanzas.bancos.sincronizacion import importar_nuevos, traer_movimientos


class Command(BaseCommand):
    help = "Trae los movimientos de los bancos conectados de un usuario y guarda los nuevos."

    def add_arguments(self, parser):
        parser.add_argument('--usuario', required=True, help="username del dueño de las conexiones")
        parser.add_argument('--desde', help="AAAA-MM-DD; por defecto, la última sincronización menos 3 días")
        parser.add_argument('--conexion', type=int, help="id de una sola conexión")
        parser.add_argument('--solo-ver', action='store_true', help="no guarda nada, solo muestra qué traería")

    def handle(self, *args, **opts):
        try:
            usuario = User.objects.get(username=opts['usuario'])
        except User.DoesNotExist:
            raise CommandError(f"No existe el usuario {opts['usuario']!r}")
        desde = None
        if opts.get('desde'):
            try:
                desde = date.fromisoformat(opts['desde'])
            except ValueError:
                raise CommandError("--desde debe ser AAAA-MM-DD")

        conexiones = ConexionBancaria.objects.filter(propietario=usuario)
        if opts.get('conexion'):
            conexiones = conexiones.filter(id=opts['conexion'])
        conexiones = list(conexiones)
        if not conexiones:
            raise CommandError(f"{usuario.username} no tiene bancos conectados" +
                               (f" con id {opts['conexion']}" if opts.get('conexion') else "") +
                               ". Vincula uno en la pantalla Bancos conectados.")

        total = 0
        for c in conexiones:
            if not c.cuentas_mapeadas():
                self.stdout.write(self.style.WARNING(f"[{c.id}] {c.nombre_banco}: sin cuentas ligadas; ligarlas en la pantalla."))
                continue
            proveedor = obtener_proveedor(c.proveedor)
            try:
                if opts['solo_ver']:
                    filas, iguales, d = traer_movimientos(c, desde, proveedor=proveedor)
                    nuevas = [f for f, igual in zip(filas, iguales) if igual is None]
                    self.stdout.write(f"[{c.id}] {c.nombre_banco} desde {d}: {len(filas)} movimientos, "
                                      f"{len(filas) - len(nuevas)} parecen ya registrados, {len(nuevas)} nuevos (no se guardó nada):")
                    for f in nuevas:
                        self._fila(f)
                else:
                    r = importar_nuevos(c, desde, proveedor=proveedor)
                    total += r['insertados']
                    texto = (f"[{c.id}] {c.nombre_banco} desde {r['desde']}: {r['traidos']} movimientos, "
                             f"{r['repetidos']} parecen ya registrados, {r['insertados']} guardados")
                    if r['omitidos']:
                        texto += f", {r['omitidos']} ya estaban"
                    self.stdout.write(self.style.SUCCESS(texto))
                    for nombre, n in r['sin_cuenta'].items():
                        self.stdout.write(self.style.WARNING(f"    la cuenta '{nombre}' ({n}) no existe: quedaron sin cuenta"))
                    for f in r['filas']:
                        self._fila(f)
                if proveedor.aviso:
                    self.stdout.write(f"    {proveedor.aviso}")
            except ErrorProveedor as e:
                self.stdout.write(self.style.ERROR(f"[{c.id}] {c.nombre_banco}: {e}"))
        if not opts['solo_ver']:
            self.stdout.write(f"Total guardados: {total}")

    def _fila(self, f):
        cuenta = f['destino'] or f['origen'] if f['tipo'] == 'INGRESO' else (f"{f['origen']} -> {f['destino']}" if f['tipo'] == 'TRANSFERENCIA' else f['origen'])
        nota = f"  [{f['nota']}]" if f['nota'] else ""
        self.stdout.write(f"    {f['fecha']}  {f['tipo']:<13} {f['monto']:>12}  {f['descripcion']} ({f['categoria']}) · {cuenta}{nota}")
