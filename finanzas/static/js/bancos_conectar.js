// Pantalla "Conectar banco" (bancos_conectar.html): abre el Belvo Connect Widget con el token de corta vida
// que generó la vista y, cuando el usuario termina, manda el link_id al servidor con el formulario oculto.
// Las credenciales del banco se capturan dentro del widget (en Belvo): aquí nunca se ven.
(function () {
    const contenedor = document.getElementById('belvo');
    const form = document.getElementById('form-link');
    if (!contenedor || !form) return;
    const mostrar = id => { const el = document.getElementById(id); if (el) el.classList.remove('hidden'); };
    // El SDK no cargó (sin internet, bloqueado) o rechazó el token: se avisa en la página, no solo en consola.
    function fallo(error) {
        const detalle = document.getElementById('aviso-error-detalle');
        if (detalle && error) detalle.textContent = error.message || String(error);
        mostrar('aviso-error');
    }
    if (typeof belvoSDK === 'undefined') { fallo(); return; }
    // El SDK valida el token por su cuenta y, si no sirve, lo reporta como una promesa rechazada sin
    // devolverla, así que se escucha el rechazo global además de los eventos de error del widget.
    window.addEventListener('unhandledrejection', function (e) {
        const texto = e.reason && e.reason.message ? e.reason.message : String(e.reason || '');
        if (/token|belvo|widget/i.test(texto)) { e.preventDefault(); fallo(texto); }
    });

    try {
        belvoSDK.createWidget(contenedor.dataset.token, {
            locale: 'es',
            country_codes: ['MX'],
            callback: function (link, institution) {
                form.elements.link_id.value = link;
                form.elements.institucion.value = institution || '';
                form.submit();
            },
            onExit: function () { mostrar('aviso-salida'); },
            onEvent: function (data) {
                if (data && data.eventName === 'ERROR') {
                    fallo((data.meta_data && (data.meta_data.error_message || data.meta_data.error_code)) || 'Error del widget');
                }
            },
        }).build();
    } catch (e) {
        fallo(e);
    }
})();
