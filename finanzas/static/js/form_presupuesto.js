/* Formulario de presupuesto (form_presupuesto.html): modo fijo/variable con día de pago, pago único o
   recurrente, y el resumen en vivo del gasto compartido (precio real / personas = tu parte). Los ids de
   los campos de Django vienen en los data-id-* de <form id="form-presupuesto">. */
(function () {
  const form = document.getElementById('form-presupuesto');
  if (!form) return;
  const campo = clave => document.getElementById(form.dataset[clave] || '');

  const chkFijo = campo('idFijo');
  const inputDia = campo('idDia');
  const bloqueDia = document.getElementById('bloque-dia-pago');
  const btnFijo = document.getElementById('btn-modo-fijo');
  const btnVar = document.getElementById('btn-modo-variable');
  const checkFijo = document.getElementById('check-fijo');
  const checkVar = document.getElementById('check-variable');

  const chkRecurrente = campo('idRecurrente');
  const bloqueUnico = document.getElementById('bloque-pago-unico');

  function pintarBoton(btn, badge, activo) {
    btn.className = 'text-left p-4 rounded-xl border-2 transition-all focus:outline-none ' +
      (activo ? 'border-indigo-600 bg-indigo-50/60 shadow-sm' : 'border-gray-200 bg-white hover:border-gray-300');
    badge.className = 'h-5 w-5 rounded-full flex items-center justify-center text-xs font-bold ' +
      (activo ? 'bg-indigo-600 text-white' : 'bg-gray-100 text-transparent');
  }

  // Lo usan los botones "Fijo" / "Variable" con onclick="seleccionarModo(true|false)"
  window.seleccionarModo = function (esFijo) {
    chkFijo.checked = esFijo;
    pintarBoton(btnFijo, checkFijo, esFijo);
    pintarBoton(btnVar, checkVar, !esFijo);
    bloqueDia.classList.toggle('hidden', !esFijo);
    if (!esFijo && inputDia) {
      inputDia.value = '';
    }
  };

  function actualizarRecurrente() {
    bloqueUnico.classList.toggle('hidden', chkRecurrente.checked);
  }

  seleccionarModo(Boolean(chkFijo.checked || (inputDia && inputDia.value)));
  actualizarRecurrente();
  chkRecurrente.addEventListener('change', actualizarRecurrente);

  // Gasto compartido: primero la pregunta sí/no; si se comparte, entre cuántos y con quién, con el resumen
  // en vivo (precio real / personas = tu parte). "No" deja personas en 1, que es lo que el servidor guarda.
  const selPersonas = campo('idPersonas');
  const inputMonto = campo('idMonto');
  const bloqueCompartido = document.getElementById('bloque-compartido');
  const btnSolo = document.getElementById('btn-solo-yo');
  const btnComp = document.getElementById('btn-compartido');
  const checkSolo = document.getElementById('check-solo-yo');
  const checkComp = document.getElementById('check-compartido');
  const resumenParte = document.getElementById('resumen-parte');
  const opcionSoloYo = selPersonas.querySelector('option[value="1"]');
  const pesos = n => '$' + n.toLocaleString('es-MX', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const personas = () => parseInt(selPersonas.value, 10) || 1;

  function actualizarParte() {
    const n = personas();
    const real = parseFloat(inputMonto.value) || 0;
    resumenParte.classList.toggle('hidden', n <= 1);
    document.getElementById('parte-real').textContent = pesos(real);
    document.getElementById('parte-n').textContent = n;
    document.getElementById('parte-mia').textContent = pesos(Math.round(real / n * 100) / 100);
  }

  // Lo usan los botones "No, lo pago yo" / "Sí, lo compartimos" con onclick="seleccionarCompartido(true|false)"
  window.seleccionarCompartido = function (si) {
    pintarBoton(btnComp, checkComp, si);
    pintarBoton(btnSolo, checkSolo, !si);
    bloqueCompartido.classList.toggle('hidden', !si);
    if (opcionSoloYo) opcionSoloYo.hidden = si;     // dentro de "sí" no tiene sentido "Solo yo"
    if (!si) selPersonas.value = '1';
    else if (personas() <= 1) selPersonas.value = '2';
    actualizarParte();
  };

  seleccionarCompartido(personas() > 1);
  selPersonas.addEventListener('change', actualizarParte);
  inputMonto.addEventListener('input', actualizarParte);
})();
