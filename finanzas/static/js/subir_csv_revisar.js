// Pantalla "Revisar antes de guardar" (subir_csv_revisar.html): contador de marcados y marcar/desmarcar todos.
(function () {
    const cajas = document.querySelectorAll('input.fila');
    const contador = document.getElementById('n-marcados');
    const todos = document.getElementById('marcar-todos');
    if (!contador || !todos) return;

    function actualizar() {
        contador.textContent = [...cajas].filter(c => c.checked).length;
    }
    cajas.forEach(c => c.addEventListener('change', actualizar));
    // "Convertir el que ya tienes": el movimiento ya existe, así que la fila no se guarda además.
    document.querySelectorAll('input[name="ajustar"]').forEach(a => a.addEventListener('change', e => {
        const fila = e.target.closest('tr').querySelector('input.fila');
        if (e.target.checked && fila) { fila.checked = false; actualizar(); }
    }));
    // "Otra categoría…": el combo se vuelve un campo de texto (mismo name, así el servidor no cambia);
    // sin JavaScript esa opción vale "" y el servidor conserva la categoría que traía la fila.
    document.querySelectorAll('select.categoria').forEach(sel => sel.addEventListener('change', e => {
        const opcion = e.target.selectedOptions[0];
        if (!opcion || !opcion.hasAttribute('data-otra')) return;
        const caja = document.createElement('input');
        caja.type = 'text';
        caja.name = sel.name;
        caja.className = sel.className;
        caja.style.minWidth = sel.style.minWidth;
        caja.placeholder = 'Escribe la categoría';
        caja.setAttribute('list', 'categorias');
        caja.maxLength = 100;
        sel.replaceWith(caja);
        caja.focus();
    }));
    todos.addEventListener('change', e => {
        cajas.forEach(c => { c.checked = e.target.checked; });
        actualizar();
    });
})();
