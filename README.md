# Finanzas Personales

Este proyecto es una aplicación web desarrollada en Django para llevar el control de finanzas personales.

## Características principales

- Registro de transacciones en un **libro mayor**: cada movimiento sale de una cuenta y/o entra a otra, y los saldos se derivan de los movimientos (ver [Modelo contable](#modelo-contable-libro-mayor)).
- Administración de inversiones e historial diario del portafolio.
- Integración con Google Drive y Gemini para procesar tickets de compra en imágenes o PDF.
- Tareas asíncronas gestionadas con Celery y Redis.

## Requisitos

- Python 3.11+
- Redis en funcionamiento (por defecto en `redis://localhost:6379/0`).
- Las dependencias listadas en `requirements.txt`.

Instale todo con:

```bash
pip install -r requirements.txt
```

## Ejecución del servidor

Active su entorno virtual e inicie el servidor de desarrollo:

```bash
python manage.py migrate
python manage.py runserver
```

## Worker de Celery

El procesamiento de Drive (tickets, inversiones, amortizaciones, facturas y recibos) corre en Celery:

```bash
celery -A config worker -l info -P gevent -c 4
```

## Precios e historial del portafolio

```bash
python manage.py update_prices              # precio actual de cada inversión (Twelve Data)
python manage.py update_portfolio_history   # recalcula la gráfica de rendimiento diario
```

Para tenerlos al día puede programarlos con cron, por ejemplo cada noche:

```
0 2 * * * cd /ruta/al/proyecto && python manage.py update_prices && python manage.py update_portfolio_history >> cron.log 2>&1
```

#### Accesar a la base de datos en Docker 
1. Ejecutar: docker-compose exec db /bin/bash
2. Después Ejecutar: mysql -u finanzas_user -p finanzas_db
3. Contrasñea: se encuentra dentro del .env

## Modelo contable (libro mayor)

Desde la migración `0024_libro_mayor` el proyecto lleva las finanzas como un libro
mayor sencillo (partida doble simplificada):

- **`Cuenta`** es el único catálogo. Tipos de **activo**: `EFECTIVO`, `DEBITO`, `AHORRO`,
  `INVERSION`. Tipos de **pasivo**: `CREDITO` (tarjeta) y `PRESTAMO`. Cada `Deuda`
  (tasa, plazo, corte, amortización) está ligada 1:1 a su cuenta de pasivo.
- **`registro_transacciones`** es el libro diario. Cada movimiento tiene `origen`
  (cuenta de la que sale el dinero) y/o `destino` (cuenta a la que entra):

  | Tipo | Sale de `origen` | Entra a `destino` | ¿Es gasto? |
  |---|---|---|---|
  | `INGRESO` | — | sí | no (es ingreso) |
  | `GASTO` | sí (débito, efectivo **o tarjeta**) | — | sí |
  | `TRANSFERENCIA` | sí | sí (otra cuenta, **pagar tarjeta**, **ahorrar**) | no |
  | `PAGO_MENSUALIDAD` | `monto` | `monto - monto_interes` al préstamo | solo `monto_interes` |
  | `PAGO_CAPITAL` | `monto` | `monto` al préstamo | no |

- **El saldo nunca se guarda**: `Cuenta.saldo()` = `saldo_inicial` + entradas − salidas
  (para pasivos: `saldo_inicial` − entradas + salidas = lo que se debe). Editar o
  borrar un movimiento corrige el saldo solo; no hay nada que "revertir".
- El dashboard muestra **Ingresos**, **Gastos** (incluye compras con tarjeta e intereses;
  los pagos a tarjeta/abonos a capital no son gasto), **Balance del mes** (ingresos − gastos),
  **Disponible** (saldo de efectivo + débito), **Ahorro** (saldo de cuentas `AHORRO`) y
  **Deuda total** (saldo de cuentas de pasivo).

### Aplicar la migración sobre tu base de datos

```bash
python manage.py migrate finanzas
```

La migración liga cada deuda a su cuenta, convierte los nombres de cuenta en texto a
referencias reales, divide los pagos de préstamo en capital/interés usando la tabla de
amortización y **concilia** los saldos de las deudas contra el valor que tenía el campo
antiguo `saldo_pendiente` (conservado como `saldo_legado`). Al terminar imprime los
nombres de cuenta que no se pudieron reconocer.

### Pantalla "Resumen" (estado de resultados, cuadre y conciliación)

En el menú, **Resumen** muestra para el mes elegido: el estado de resultados contra el mes
anterior con variación $ y % y la bandera **Revisar** (cambio ≥ $500 y ≥ 20 %, umbrales
ajustables en la propia pantalla), el dinero que pasó entre tus cuentas (ahorro, pagos de
deuda, traspasos: no es gasto), el cuadre de cada cuenta (saldo inicial + entradas − salidas
= saldo final) y la **conciliación** contra el banco: capturas el saldo final de cada estado
de cuenta y la página te dice si CUADRA o cuánto falta por registrar. Arriba, en lenguaje
claro, qué cambió y qué conviene revisar.

### Conciliar y revisar (por terminal)

```bash
# Saldos de todas las cuentas según el libro + movimientos sin cuenta
python manage.py conciliar_saldos                      # todos los usuarios
python manage.py conciliar_saldos --usuario <username>  # solo uno

# Ligar movimientos viejos capturados con un nombre que ya no existe
python manage.py conciliar_saldos --usuario <username> --ligar "Efectivo Quincena=Efectivo"

# Fijar el saldo real de hoy (lo que dice el banco / lo que debes) de una cuenta
python manage.py conciliar_saldos --usuario <username> --set "BBVA=12345.67" --set "Tarjeta Nu=2300"

# Lo mismo pero a la fecha de corte del estado de cuenta (lo cargado después no entra al saldo inicial)
python manage.py conciliar_saldos --usuario <username> --set "BANAMEX ORO=8023.56" --al 2026-11-06

# Estado de resultados, flujo de efectivo y balance general del mes
python manage.py estado_financiero --usuario <username> --mes 2026-10
```

## Conexión bancaria (Syncfy o Belvo)

Opción **aparte** de Subir CSV (ese flujo no cambia): en el menú, **Bancos conectados** vincula un banco
a través de un agregador con consentimiento del usuario: las credenciales del banco se capturan en el
widget del proveedor y nunca pasan por la app, que solo recibe un identificador (se guarda cifrado) con el
que pide cuentas y movimientos por API. Lo que llega recorre el mismo camino que un CSV: alias, historial,
detección de duplicados, la pantalla **Revisar antes de guardar** y el mismo botón Guardar
(`confirmar_csv`). El código vive en `finanzas/bancos/` detrás de la interfaz `ProveedorBancario`
(`instituciones`, `crear_token_widget`, `cuentas`, `movimientos`); para agregar otro agregador basta una
clase nueva registrada en `PROVEEDORES`.

Proveedores:

- **Syncfy** (antes Paybook, `finanzas/bancos/syncfy.py`): el recomendado. Agregador mexicano que cubre
  Banamex, Santander, BBVA, Banorte, HSBC, Scotiabank, Inbursa, Hey Banco… para personas
  (lista en https://syncfy.com/coverage/). Nu no está en ningún agregador: sigue por CSV.
- **Belvo** (`finanzas/bancos/belvo.py`): hoy solo documenta datos bancarios de Brasil (para México ofrece
  SAT, nómina y pagos) y su registro pide datos de empresa. Se conserva por si vuelve a cubrir México.

`BANCOS_PROVEEDOR` en `.env` elige cuál usa "Conectar banco" (`syncfy` o `belvo`); si está vacío se usa
el primero que tenga llaves. Las conexiones ya hechas siguen sincronizando con el proveedor con el que se
crearon.

### 1. Llaves de Syncfy (sandbox)

1. Regístrate en https://syncfy.com (solo pide un correo). El panel da una API key de **sandbox** y otra
   de producción; la de sandbox sirve para probar con sitios ficticios sin credenciales reales.
2. En `.env` (con Docker: en el `.env` del servidor y `docker compose up -d web`):

```
BANCOS_PROVEEDOR=syncfy
SYNCFY_API_KEY=<api key de sandbox>
SYNCFY_SANDBOX=1
```

3. Aplica las migraciones (crean `ConexionBancaria`, `CuentaVinculada` y `UsuarioProveedor`):

```bash
python manage.py migrate finanzas
```

Sin llaves, la pantalla lo avisa y Subir CSV sigue funcionando igual. Para bancos reales: API key de
producción y `SYNCFY_SANDBOX=0` (Syncfy pide firmar su contrato de servicio antes de dar acceso a
producción; su prueba gratuita y sus precios se ven en el panel).

Cómo habla la app con Syncfy: la API key es de la app; cada usuario se registra una sola vez como "user"
en Syncfy (`UsuarioProveedor` guarda su `id_user` cifrado; a Syncfy solo va un identificador numérico,
nunca nombre ni correo) y con él se abre un token de sesión que sirve para el widget y para pedir cuentas y
movimientos. El widget devuelve un `id_credential`; el link que se guarda es `id_user:id_credential`, y lo
arma el servidor.

### 2. Probar con los sitios ficticios de Syncfy

1. **Bancos conectados → Conectar banco** abre el widget de Syncfy. Con la llave de sandbox el catálogo
   trae copias simuladas de los bancos mexicanos (Santander México (Sandbox), BBVA México (Sandbox), Banamex
   México (Sandbox), Banorte IXE (Sandbox), HSBC (Sandbox)…) y un "Acme Bank". Todas aceptan únicamente
   usuario `test` y contraseña `test`: los datos reales del banco devuelven "no aceptó los datos" (código
   401 de Syncfy), porque en sandbox nunca se habla con el banco. Las cuentas y movimientos que devuelven
   son ficticios (p. ej. Cuenta de Cheques, Cuenta de Ahorro y Tarjeta de Crédito).
2. Al terminar, el widget regresa la credencial: la app guarda la conexión y trae sus cuentas. En
   **Cuentas** indica a cuál de tus cuentas de Mis Tarjetas corresponde cada una, crea una nueva con ese
   nombre, o déjala en "No importar".
3. **Sincronizar** trae los movimientos desde la última sincronización (90 días la primera vez; la fecha
   se puede cambiar) y los muestra en la pantalla de revisión. Lo que parece ya registrado (mismo monto,
   misma dirección, fecha ±3 días) llega desmarcado, igual que con un CSV. Antes de pedirlos, la app le
   pide a Syncfy que vuelva a entrar al banco (solo en credenciales sin token/2FA; Syncfy limita a un
   pull cada 5 minutos) y espera a que termine (hasta 40 s) para traer lo que el banco muestra ahora; un
   mensaje dice de cuándo es el último dato que Syncfy tiene del banco. Lo que el banco todavía no lista
   (Santander aplica compras y retiros de cajero horas o un día hábil después, aunque el saldo ya los
   descuente) aparece en una sincronización posterior; no es un filtro de la app.
4. Volver a sincronizar no duplica: la pantalla marca los repetidos y `importar` omite lo que ya está.

Por terminal, sin pantalla (guarda solo lo que no parece ya registrado):

```bash
python manage.py sincronizar_bancos --usuario <username>                                 # todas sus conexiones
python manage.py sincronizar_bancos --usuario <username> --desde 2026-11-01 --conexion 3  # una, desde una fecha
python manage.py sincronizar_bancos --usuario <username> --solo-ver                      # muestra sin guardar
```

Cómo se leen los movimientos de Syncfy: el monto viene con signo; negativo es un gasto que sale de la cuenta
ligada y positivo un ingreso a ella, salvo en tarjetas y préstamos, donde es un pago a la tarjeta
(transferencia hacia ella sin origen, para que lo completes en la revisión). Syncfy no categoriza, así que
todo llega con nota "Revisar" salvo lo que el historial o los alias completen; lo que corrijas en pantalla
se aprende como alias, igual que con el CSV. Las fechas son timestamps y se toman en la zona de México.

### 3. Pasar a producción (bancos reales)

1. En el **Escritorio** del panel de Syncfy (https://syncfy.com/w/es/) aparecen dos API keys, una de
   **Producción** ("Usa tu llave de producción y obtén información real") y una de **Sandbox**. En la cuenta
   con la que se probó, producción ya venía disponible sin pedir nada. Si el panel solo muestra Sandbox,
   producción la activa Syncfy: según su documentación hay que aceptar su *Service Agreement*, subir el acta
   constitutiva de la entidad y, al terminar la prueba gratuita, elegir un plan; se les escribe por el chat
   del sitio, el formulario *Contact sales* de syncfy.com o info@paybook.com. La barra superior del panel
   tiene un selector de ambiente (**Sandbox / Producción**; la URL lleva el id del ambiente,
   `574894bf7848066d138b4570` es Sandbox y `574894bf7848066d138b4571` Producción).
2. Copia la llave de **Producción** (el ojo la muestra; fíjate en sus últimos 4 caracteres, el panel los
   enseña aun enmascarada) y ponla en el `.env` que lee el servidor que vas a usar, con el modo de prueba
   apagado. Cada checkout o worktree del repo tiene su propio `.env`: la llave en el `.env` de otra carpeta
   no la ve este servidor.

```
SYNCFY_API_KEY=<api key de producción>
SYNCFY_SANDBOX=0
SYNCFY_ID_PREFIJO=prod
```

   `SYNCFY_ID_PREFIJO` es el prefijo del identificador con que la app registra a cada usuario en Syncfy
   (`<prefijo>-<id>`; por defecto `finanzas`). Como desarrollo y producción usan la misma cuenta de Syncfy,
   cada instalación necesita un prefijo distinto; si no, el usuario 1 de desarrollo y el usuario 1 de
   producción serían el mismo "user" para Syncfy y borrar las credenciales de uno afectaría al otro.

3. Reinicia el servidor: `load_dotenv` solo lee `.env` al arrancar y el autoreload de `runserver` no
   vuelve a leerlo (con Docker, `docker compose up -d web`).
4. `python manage.py syncfy_diagnostico --usuario <tu username>` confirma qué llave quedó: dice en qué 4
   caracteres termina (para compararla con el panel), cuántos sitios ve y si son reales
   (**Ambiente: PRODUCCIÓN**) o solo "(Sandbox)" y "Acme Bank" (**Ambiente: SANDBOX**: se pegó la llave de
   Sandbox, o la cuenta todavía no tiene producción).
5. Los usuarios de Syncfy son por ambiente: la primera vez que alguien abra **Conectar banco** con la nueva
   llave, Syncfy contesta 401 "Invalid user" para el `id_user` que se guardó en sandbox y la app lo
   reinscribe sola con su id externo. Las conexiones hechas en sandbox apuntan a credenciales que no
   existen en producción: desvincúlalas desde **Bancos conectados** (los movimientos ya importados se quedan).
6. En el widget aparecen ya los bancos reales; el usuario entra con las credenciales de su banca en
   línea dentro del widget (esta app nunca las recibe) y, si el banco pide token o código, el widget lo pide ahí.

### 4. Belvo (opcional)

Llaves de **API Keys** del dashboard https://dashboard.belvo.com (el *Secret Password* solo se muestra una
vez) en `.env`: `BELVO_SECRET_ID`, `BELVO_SECRET_PASSWORD` y `BELVO_URL=https://sandbox.belvo.com`
(producción: `https://api.belvo.com`), con `BANCOS_PROVEEDOR=belvo`. `OUTFLOW` es gasto, `INFLOW` ingreso o
pago a tarjeta, y su categoría se traduce con `CATEGORIAS` en `finanzas/bancos/belvo.py`.

Pruebas (HTTP simulado, sin red): `python manage.py test finanzas.tests_bancos --settings=test_settings`.

## Suscripción y cuenta (Mi Perfil)

- **Cancelar suscripción**: `POST /suscripcion/cancelar/` cancela el *preapproval* en Mercado Pago
  (`status: cancelled`) y marca la suscripción como `cancelada`. El usuario conserva Premium hasta
  `fecha_fin` (el periodo ya pagado); si Mercado Pago falla, no se cambia nada localmente. Si el
  webhook no alcanzó a guardar `id_suscripcion_mercadopago`, se busca el preapproval por email.
- **Eliminar cuenta**: `POST /mi_perfil/eliminar/` con `confirmacion=ELIMINAR`. Antes de borrar
  cancela el cobro en Mercado Pago (si falla, aborta) y revoca el token de Google; luego
  `user.delete()` borra en cascada cuentas, transacciones, inversiones, deudas, facturas,
  presupuestos, historial, suscripción y cuentas sociales. Requiere la migración `0029`.

### Pruebas

La cadena de migraciones histórica no corre en una base vacía, así que las pruebas usan
SQLite con tablas generadas desde los modelos:

```bash
python manage.py test finanzas --settings=test_settings
```
