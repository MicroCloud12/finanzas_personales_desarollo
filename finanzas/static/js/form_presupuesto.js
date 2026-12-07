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

  // Gasto compartido: muestra en vivo el precio real y la parte propia (precio real / personas)
  const selPersonas = campo('idPersonas');
  const inputMonto = campo('idMonto');
  const bloqueCon = document.getElementById('bloque-compartido-con');
  const resumenParte = document.getElementById('resumen-parte');
  const pesos = n => '$' + n.toLocaleString('es-MX', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  function actualizarParte() {
    const n = parseInt(selPersonas.value, 10) || 1;
    const real = parseFloat(inputMonto.value) || 0;
    bloqueCon.classList.toggle('hidden', n <= 1);
    resumenParte.classList.toggle('hidden', n <= 1);
    document.getElementById('parte-real').textContent = pesos(real);
    document.getElementById('parte-n').textContent = n;
    document.getElementById('parte-mia').textContent = pesos(Math.round(real / n * 100) / 100);
  }

  actualizarParte();
  selPersonas.addEventListener('change', actualizarParte);
  inputMonto.addEventListener('input', actualizarParte);
})();
