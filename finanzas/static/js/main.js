function fadeFlashMessage() {
    const toasts = document.querySelectorAll('.toast-message');
    toasts.forEach((toast, index) => {
        // Mostrar los toasts escalonadamente
        setTimeout(() => {
            toast.classList.remove('translate-x-full', 'opacity-0');
        }, 100 * (index + 1));

        // Ocultarlos automáticamente después de 8 segundos
        setTimeout(() => {
            toast.classList.add('translate-x-full', 'opacity-0');
            setTimeout(() => toast.remove(), 300); // Dar tiempo a la animación para terminar
        }, 8000);
    });
}

function setupProfileMenu() {
    const menuButton = document.getElementById('profile-menu-button');
    const dropdownMenu = document.getElementById('profile-menu');

    if (menuButton && dropdownMenu) {
        menuButton.addEventListener('click', function(event) {
            event.stopPropagation();
            dropdownMenu.classList.toggle('hidden');
        });

        window.addEventListener('click', function(event) {
            if (!dropdownMenu.classList.contains('hidden') && !menuButton.contains(event.target)) {
                dropdownMenu.classList.add('hidden');
            }
        });

        document.addEventListener('keydown', function(event) {
            if (event.key === 'Escape' && !dropdownMenu.classList.contains('hidden')) {
                dropdownMenu.classList.add('hidden');
            }
        });
    }
}

function initScrollAnimations() {
    const scrollElements = document.querySelectorAll('.js-scroll');
    if (!scrollElements.length) return;

    const observer = new IntersectionObserver((entries) => {
        entries.forEach(entry => {
            if (entry.isIntersecting) {
                entry.target.classList.add('is-visible');
                observer.unobserve(entry.target);
            }
        });
    }, { threshold: 0.1 });

    scrollElements.forEach(el => observer.observe(el));
}

function setupMobileMenu() {
    const menuButton = document.getElementById('mobile-menu-button');
    const sidebar = document.getElementById('app-sidebar');
    const backdrop = document.getElementById('sidebar-backdrop');
    const closeBtn = document.getElementById('close-sidebar-btn');

    if (!menuButton || !sidebar) return;

    const abrir = () => {
        sidebar.classList.remove('-translate-x-full');
        if (backdrop) backdrop.classList.remove('hidden');
        menuButton.setAttribute('aria-expanded', 'true');
    };

    const cerrar = () => {
        sidebar.classList.add('-translate-x-full');
        if (backdrop) backdrop.classList.add('hidden');
        menuButton.setAttribute('aria-expanded', 'false');
    };

    menuButton.addEventListener('click', () => {
        const abierto = !sidebar.classList.contains('-translate-x-full');
        abierto ? cerrar() : abrir();
    });

    if (backdrop) backdrop.addEventListener('click', cerrar);
    if (closeBtn) closeBtn.addEventListener('click', cerrar);
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') cerrar();
    });
}

// Portada (index.html): el encabezado va transparente sobre la foto del hero y, en cuanto se baja
// (lo que hace scroll es <main>, no la ventana), se vuelve blanco con letras oscuras para que
// "Acerca de" / "Contacto" se lean sobre el contenido claro en vez de perderse en gris claro.
function setupLandingHeader() {
    const header = document.getElementById('landing-header');
    if (!header) return;
    const main = document.querySelector('main');
    const barra = document.getElementById('landing-header-bar');
    const enlaces = header.querySelectorAll('.landing-link');
    const botones = header.querySelectorAll('.landing-boton');
    const cambiar = (el, clasesClaro, clasesOscuro, bajo) => {
        clasesClaro.forEach(c => el.classList.toggle(c, !bajo));
        clasesOscuro.forEach(c => el.classList.toggle(c, bajo));
    };
    let solido = null;
    const aplicar = () => {
        const bajo = (main ? main.scrollTop : window.scrollY) > 24;
        if (bajo === solido) return;
        solido = bajo;
        cambiar(header, ['text-white'], ['bg-white/90', 'backdrop-blur-md', 'shadow-sm', 'text-gray-900'], bajo);
        if (barra) cambiar(barra, ['border-white/20'], ['border-gray-100'], bajo);
        enlaces.forEach(a => cambiar(a, ['text-gray-200', 'hover:text-white'], ['text-gray-700', 'hover:text-indigo-600'], bajo));
        botones.forEach(b => cambiar(b, ['bg-white/90', 'text-gray-900', 'hover:bg-white'], ['bg-indigo-600', 'text-white', 'hover:bg-indigo-700'], bajo));
    };
    (main || window).addEventListener('scroll', aplicar, { passive: true });
    aplicar();
}

document.addEventListener('DOMContentLoaded', () => {
    if (typeof window.registerPrismaWebMCP === 'function') {
        window.registerPrismaWebMCP();
    }
    fadeFlashMessage();
    setupProfileMenu();
    initScrollAnimations();
    setupMobileMenu();
    setupLandingHeader();
});