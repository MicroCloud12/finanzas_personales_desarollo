// Pantalla "Conectar banco" con Syncfy (bancos_conectar.html): abre el widget v3 de Syncfy con el token
// de sesión que generó la vista y, cuando la credencial queda sincronizada, manda el id_credential al
// servidor con el formulario oculto. Las credenciales del banco se capturan dentro del widget (en Syncfy):
// aquí nunca se ven. Documentación: https://github.com/paybook/sync-widget
(function () {
    const contenedor = document.getElementById('widget');
    const form = document.getElementById('form-link');
    if (!contenedor || !form) return;
    const mostrar = id => { const el = document.getElementById(id); if (el) el.classList.remove('hidden'); };
    function fallo(error) {
        const detalle = document.getElementById('aviso-error-detalle');
        if (detalle && error) detalle.textContent = error.longMessage || error.message || String(error);
        mostrar('aviso-error');
    }
    // El banco (o su copia en sandbox) no aceptó usuario/contraseña: es cosa de los datos, no del conector.
    function rechazo(credencial, errorJob) {
        const codigo = (credencial && credencial.code) || (errorJob && errorJob.code);
        const texto = errorJob && (errorJob.longMessage || errorJob.message);
        const detalle = document.getElementById('aviso-rechazo-detalle');
        if (detalle) detalle.textContent = (codigo ? 'Código ' + codigo : '') + (texto ? (codigo ? ': ' : '') + texto : '');
        mostrar('aviso-rechazo');
    }
    if (typeof SyncfyWidget === 'undefined') { fallo('No cargó el script del widget de Syncfy.'); return; }

    let institucion = '', institucionNombre = '', enviado = false;
    try {
        const widget = new SyncfyWidget({
            token: contenedor.dataset.token,
            element: '#widget',
            enableTestMode: contenedor.dataset.sandbox === '1',
            config: { locale: 'es', entrypoint: { country: 'MX' } },
        });
        // Para ponerle nombre al banco en "Bancos conectados" (el evento success solo trae el id_credential).
        widget.on('organization-selected', o => { if (o && o.name) institucionNombre = String(o.name); });
        widget.on('organization-site-selected', s => {
            if (!s) return;
            institucion = s.id_site ? String(s.id_site) : institucion;
            if (s.name && s.name !== institucionNombre) institucionNombre = institucionNombre ? institucionNombre + ' · ' + s.name : String(s.name);
        });
        widget.on('success', credencial => {
            if (enviado || !credencial || !credencial.id_credential) return;
            enviado = true;
            form.elements.link_id.value = credencial.id_credential;
            form.elements.institucion.value = institucion.slice(0, 100);
            form.elements.institucion_nombre.value = institucionNombre.slice(0, 100);
            form.submit();
        });
        widget.on('error', rechazo);
        widget.on('api-error', (estado, errorApi) => fallo(errorApi || ('Error ' + estado + ' de Syncfy')));
        widget.on('socket-error', errorSocket => fallo(errorSocket || 'Se perdió la conexión con Syncfy'));
        widget.on('401', () => fallo('La sesión con Syncfy caducó; vuelve a abrir esta pantalla.'));
        widget.on('closed', () => { if (!enviado) mostrar('aviso-salida'); });
        widget.open();
    } catch (e) {
        fallo(e);
    }
})();
