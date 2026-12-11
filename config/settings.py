from pathlib import Path
from dotenv import load_dotenv
from django.core.exceptions import ImproperlyConfigured
import os
import sys

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv()
NPM_BIN_PATH = r"C:\Program Files\nodejs\npm.cmd"

_RUNNING_TESTS = "test" in sys.argv
_BUILD_CMDS = {"collectstatic", "generar_llave_cifrado", "crear_planes_mp", "help", "check"}

SECRET_KEY = (os.getenv("SECRET_KEY") or "").strip()
DEBUG = os.getenv("DEBUG", "False").lower() == "true"
if not SECRET_KEY:
    if _RUNNING_TESTS or (_BUILD_CMDS & set(sys.argv[1:])):
        SECRET_KEY = "django-test-or-build-ephemeral-key-do-not-use-in-prod"
    else:
        raise ImproperlyConfigured("Falta SECRET_KEY en las variables de entorno.")

ALLOWED_HOSTS = [h.strip() for h in os.getenv("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]

# Llave maestra para desenvolver las llaves de cifrado por usuario (MultiFernet: soporta rotación con comas).
DATA_ENCRYPTION_KEY = os.getenv("DATA_ENCRYPTION_KEY", "").strip()
if not DATA_ENCRYPTION_KEY and _RUNNING_TESTS:
    # Llave determinista exclusiva para pruebas automatizadas cuando no viene en entorno.
    DATA_ENCRYPTION_KEY = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
elif not DATA_ENCRYPTION_KEY and not DEBUG and not (_BUILD_CMDS & set(sys.argv[1:])):
    raise ImproperlyConfigured(
        "Falta DATA_ENCRYPTION_KEY en las variables de entorno. "
        "Genera una con: python manage.py generar_llave_cifrado"
    )

# ngrok (u otro proxy) recibe HTTPS y reenvía en HTTP con X-Forwarded-Proto: https.
# Sin esto Django cree que la petición es http y allauth manda a Google un
# redirect_uri "http://..." que no coincide con el registrado (redirect_uri_mismatch).
# El acceso directo por http://localhost:8000 sigue funcionando igual.
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

INSTALLED_APPS = [
    'tailwind',
    'theme',
    'finanzas',
    'allauth',
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.humanize',
    'django.contrib.sitemaps',  # plantilla de /sitemap.xml
    'django.contrib.sites', # Requerido por allauth
    'allauth.account',
    'allauth.socialaccount',
    # Proveedor específico de Google
    'allauth.socialaccount.providers.google',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django_session_timeout.middleware.SessionTimeoutMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.middleware.common.CommonMiddleware',
    'finanzas.middleware.AgentDiscoveryHeadersMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'allauth.account.middleware.AccountMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'finanzas.context_processors.seo_and_agent_metadata',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

if _RUNNING_TESTS and os.getenv("USE_SQLITE_TESTS") == "1":
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': ':memory:',
        }
    }
    MIGRATION_MODULES = {'finanzas': None}
    PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.mysql',
            'NAME': os.getenv("DB_NAME"),
            'USER': os.getenv("DB_USER"),
            'PASSWORD': os.getenv("DB_PASSWORD"),
            'HOST': os.getenv("DB_HOST"),
            'PORT': os.getenv("DB_PORT"),
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'      # destino de collectstatic
STATICFILES_DIRS = [BASE_DIR / 'static']

# WhiteNoise: archivos comprimidos y con hash en el nombre (caché larga).
STORAGES = {
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if _RUNNING_TESTS
            else "whitenoise.storage.CompressedManifestStaticFilesStorage"
        ),
    },
}

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

LOGIN_REDIRECT_URL = 'dashboard'
LOGOUT_REDIRECT_URL = 'home'
TAILWIND_APP_NAME = 'theme'

# --- CELERY ---
# En Docker, docker-compose define CELERY_BROKER_URL=redis://redis:6379/0
CELERY_BROKER_URL = os.getenv('CELERY_BROKER_URL', 'redis://localhost:6379/0')
CELERY_RESULT_BACKEND = os.getenv('CELERY_RESULT_BACKEND', CELERY_BROKER_URL)
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'


SITE_ID = 1
# Allauth Settings
ACCOUNT_EMAIL_VERIFICATION = 'optional' # Protegido en pre_social_login contra pre-account takeover
ACCOUNT_LOGOUT_ON_GET = False # Cerrar sesión requiere POST con token CSRF

# Permiso para leer Drive. Google lo clasifica como "restringido" (verificación con auditoría de
# seguridad), así que NO va en el login: se pide aparte, solo a quien pulse "Conectar Google Drive"
# (ver url_conectar_drive en finanzas/templatetags/drive_tags.py y la vista drive_conectado).
GOOGLE_DRIVE_SCOPE = 'https://www.googleapis.com/auth/drive.readonly'

SOCIALACCOUNT_PROVIDERS = {
    'google': {
        # Solo identidad: no sensible para Google, sin pantalla de "app no verificada".
        'SCOPE': ['profile', 'email'],
        'OAUTH_PKCE_ENABLED': True,
        # Si Google confirma (email verificado) un correo que ya pertenece a un
        # usuario local, inicia sesión en ese usuario en vez de mandar al
        # formulario de registro. Solo para Google, que verifica los correos.
        'EMAIL_AUTHENTICATION': True,
    }
}

# Al entrar por correo, vincula la cuenta de Google al usuario existente para
# guardar sus tokens (los necesita el acceso a Drive).
SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT = True
SOCIALACCOUNT_AUTO_SIGNUP = True
SOCIALACCOUNT_STORE_TOKENS = True
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
MERCADOPAGO_WEBHOOK_SECRET = os.getenv("MERCADOPAGO_WEBHOOK_SECRET", "").strip()
CSRF_TRUSTED_ORIGINS = [
    origin.strip() for origin in os.getenv("CSRF_TRUSTED_ORIGINS", "").split(",") if origin.strip()
]

X_FRAME_OPTIONS = 'DENY'
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = 'strict-origin-when-cross-origin'
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'

if not DEBUG and not _RUNNING_TESTS:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = os.getenv("SECURE_SSL_REDIRECT", "True").lower() == "true"
    SECURE_HSTS_SECONDS = int(os.getenv("SECURE_HSTS_SECONDS", "31536000"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = False

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {module} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'verbose',
        },
        'file': {
            'level': 'INFO',
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': BASE_DIR / 'debug.log',
            'maxBytes': 5 * 1024 * 1024,
            'backupCount': 3,
            'encoding': 'utf-8',
            'formatter': 'verbose',
        },
    },
    'loggers': {
        'django': {
            'handlers': ['console'],
            'level': 'INFO',
            'propagate': True,
        },
        'finanzas': {
            'handlers': ['console', 'file'],
            'level': 'DEBUG' if DEBUG else 'INFO',
            'propagate': False,
        },
    },
}


# Email configuration
EMAIL_BACKEND = os.getenv('EMAIL_BACKEND')
EMAIL_HOST = os.getenv('EMAIL_HOST')
EMAIL_PORT = int(os.getenv('EMAIL_PORT', 587))
EMAIL_USE_TLS = os.getenv('EMAIL_USE_TLS') == 'True'
EMAIL_HOST_USER = os.getenv('EMAIL_HOST_USER')
EMAIL_HOST_PASSWORD = os.getenv('EMAIL_HOST_PASSWORD')
DEFAULT_FROM_EMAIL = EMAIL_HOST_USER

# --- DJANGO SESSION TIMEOUT SETTINGS ---
# Tiempo en segundos que una sesión puede estar inactiva. 
# Después de este tiempo, el usuario tendrá que volver a iniciar sesión.
SESSION_EXPIRE_SECONDS = 1800  # 30 minutos (30 * 60)

# Si es True, la sesión expira después del tiempo definido en SESSION_EXPIRE_SECONDS
# desde la última actividad del usuario. Si es False, expira desde el inicio de sesión.
SESSION_EXPIRE_AFTER_LAST_ACTIVITY = True

# URL a la que se redirige al usuario cuando su sesión expira.
SESSION_TIMEOUT_REDIRECT = 'login' 

# --- Metadatos públicos y descubrimiento para agentes (SEO / JSON-LD / MCP) ---
PUBLIC_SITE_NAME = os.getenv("PUBLIC_SITE_NAME", "Prisma Vault")
PUBLIC_CONTACT_EMAIL = os.getenv("PUBLIC_CONTACT_EMAIL", "soporte@prismavault.mx")
PUBLIC_SAME_AS = [
    url.strip()
    for url in os.getenv("PUBLIC_SAME_AS", "https://www.tiktok.com/@prismavault6").split(",")
    if url.strip()
]
