# Lista lo que la app tiene en NU (Debito) para cuadrarlo contra los estados de Nu.
# En el servidor:  docker compose exec -T web python manage.py shell < listar_nu.py
from calendar import monthrange
from datetime import date

from django.contrib.auth.models import User
from finanzas.models import Cuenta, registro_transacciones

USUARIO = 'mauricio'
CUENTA = 'NU (Debito)'
DESDE, HASTA = date(2026, 5, 1), date(2026, 7, 31)

u = User.objects.get(username=USUARIO)
c = Cuenta.objects.por_nombre(u, CUENTA)
if c is None:
    raise SystemExit(f"No existe la cuenta {CUENTA!r}")

print(f"{c.nombre}: saldo inicial {c.saldo_inicial:,.2f}")
print("Saldo según libro al cierre de cada mes (compáralo con disponible + cajitas del estado de Nu):")
for m in range(4, 12):
    fin = date(2026, m, monthrange(2026, m)[1])
    print(f"  {fin:%d/%m/%Y}: {c.saldo(hasta=fin):>12,.2f}")

print()
print(f"Movimientos de {c.nombre} del {DESDE:%d/%m} al {HASTA:%d/%m/%Y}  (- sale de Nu, + entra a Nu):")
qs = (registro_transacciones.objects
      .filter(propietario=u, fecha__range=(DESDE, HASTA))
      .select_related('origen', 'destino').order_by('fecha', 'id'))
salidas = entradas = 0
for t in qs:
    if c.id not in (t.origen_id, t.destino_id):
        continue
    sale = t.origen_id == c.id
    signo = '-' if sale else '+'
    if sale:
        salidas += t.monto
    else:
        entradas += t.monto
    origen = t.origen.nombre if t.origen else (t.cuenta_origen or '')
    destino = t.destino.nombre if t.destino else (t.cuenta_destino or '')
    print(f"  id {t.id:>6}  {t.fecha:%d/%m}  {t.tipo:<14} {signo}{t.monto:>10,.2f}  {t.descripcion[:38]:<38}  {origen} -> {destino}")
print(f"  Entradas {entradas:,.2f}   Salidas {salidas:,.2f}")
