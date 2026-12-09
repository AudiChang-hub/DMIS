import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured


BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-change-me")
RESTORE_DRILL_STATUS_PATH = os.environ.get("RESTORE_DRILL_STATUS_PATH", "")
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
IS_PRODUCTION = os.environ.get("DJANGO_ENV", "development") == "production"
if (not DEBUG or IS_PRODUCTION) and SECRET_KEY == "dev-only-change-me":
    raise ImproperlyConfigured("正式環境必須設定 DJANGO_SECRET_KEY。")
if IS_PRODUCTION and DEBUG:
    raise ImproperlyConfigured("正式環境不可啟用 DJANGO_DEBUG。")
ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if host.strip()
]
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]

INSTALLED_APPS = [
    "daphne",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django_rq",
    "sales",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "config.middleware.RequestIdMiddleware",
    "config.middleware.DownloadStartedMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "sales.reporting.classification.ClassificationSnapshotMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "config.middleware.ForcePasswordChangeMiddleware",
    "sales.access.middleware.ScreenAccessMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "standard": {
            "format": "{asctime} {levelname} {name} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "standard",
        },
    },
    # 正式站 DEBUG=0 時 Django 預設只把錯誤寄給 ADMINS（目前為空），500 的 traceback 會遺失；
    # 一律輸出到 console（容器 log），sales.* 等 INFO 訊息也經 root 留下。
    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        # 只留 5xx（含 traceback）；4xx 的 WARNING 不輸出，避免掃描流量洗版。
        "django.request": {
            "handlers": ["console"],
            "level": "ERROR",
            "propagate": False,
        },
        # 訂單篩選的日期格式錯誤用 SuspiciousOperation 回 400（sales/services/order_filters.py），
        # 是使用者輸入問題，不印 traceback；DisallowedHost 等其他 django.security.* 照常記錄。
        "django.security.SuspiciousOperation": {
            "handlers": [],
            "level": "CRITICAL",
            "propagate": False,
        },
        "dmis.request": {
            "handlers": ["console"],
            "level": "ERROR",
            "propagate": False,
        },
        "dmis.security": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
    },
}

ROOT_URLCONF = "config.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "config.context_processors.app_version",
            ],
        },
    }
]
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

REDIS_URL = os.environ.get("REDIS_URL")
CACHES = {
    "default": (
        {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": REDIS_URL,
            "KEY_PREFIX": "dmis-cache",
        }
        if REDIS_URL
        else {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
    )
}
RQ_QUEUES = {
    "ocr": {
        "URL": REDIS_URL or "redis://localhost:6379/0",
        "DEFAULT_TIMEOUT": 45,
    },
    "search": {
        "URL": REDIS_URL or "redis://localhost:6379/0",
        "DEFAULT_TIMEOUT": 90,
    },
    "imports": {
        "URL": REDIS_URL or "redis://localhost:6379/0",
        "DEFAULT_TIMEOUT": 3600,
    },
    "notifications": {
        "URL": REDIS_URL or "redis://localhost:6379/0",
        "DEFAULT_TIMEOUT": 60,
    },
    "archive": {
        "URL": REDIS_URL or "redis://localhost:6379/0",
        "DEFAULT_TIMEOUT": 600,
    },
    # T-506：簽署後在背景把凍結的 HTML 快照轉成存檔 PDF；由 ocr-worker 執行（轉檔上限 45 秒）。
    "documents": {
        "URL": REDIS_URL or "redis://localhost:6379/0",
        "DEFAULT_TIMEOUT": 90,
    },
}
# 訂單檔案同步到 NAS 的根目錄（容器內路徑）；留空則不同步（services/order_archive.py）。
ORDER_ARCHIVE_DIR = os.environ.get("DMIS_ORDER_ARCHIVE_DIR", "")
# T-489：訂購單、個資同意書簽署存檔的 PDF 產生方式。html＝網頁版面經 headless Chromium 轉 PDF（預設）；
# reportlab＝過渡期退路，簽署頁、列印與存檔整套切回原本的 reportlab PDF 版面。轉檔逾時秒數見 sales/services/html_pdf.py。
DMIS_DOCUMENT_PDF_ENGINE = os.environ.get("DMIS_DOCUMENT_PDF_ENGINE", "html")
DMIS_HTML_PDF_TIMEOUT = float(os.environ.get("DMIS_HTML_PDF_TIMEOUT", "15"))
# T-506：簽署當下只凍結 HTML 快照（含 SHA-256），存檔 PDF 改在背景產生（預設開）；設 0 回到 T-489 的同步轉檔。
DMIS_SIGNED_PDF_BACKGROUND = os.environ.get("DMIS_SIGNED_PDF_BACKGROUND", "1").strip().lower() not in ("0", "false", "no", "off")
# 台鈴官方零件圖冊（目前為測試網址）；官方換網域時只改環境變數。
SUZUKI_PARTS_MANUAL_URL = os.environ.get("SUZUKI_PARTS_MANUAL_URL", "https://suzukimanual-rko4frxn.manus.space/")
CHANNEL_LAYERS = {
    "default": (
        {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {"hosts": [REDIS_URL]},
        }
        if REDIS_URL
        else {"BACKEND": "channels.layers.InMemoryChannelLayer"}
    )
}

_database_user = os.environ.get("DJANGO_DB_USER") or os.environ.get("POSTGRES_USER", "dmis")
_database_password = os.environ.get("DJANGO_DB_PASSWORD") or os.environ.get(
    "POSTGRES_PASSWORD", "dmis"
)

if os.environ.get("POSTGRES_HOST"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("POSTGRES_DB", "dmis"),
            "USER": _database_user,
            "PASSWORD": _database_password,
            "HOST": os.environ["POSTGRES_HOST"],
            "PORT": os.environ.get("POSTGRES_PORT", "5432"),
        }
    }
    # T-484：交易中兩個查詢之間閒置超過這個秒數，PostgreSQL 就關掉連線，忘了結束的交易不會一直佔住連線和鎖。
    # 設了 options 後 libpq 會忽略環境變數 PGOPTIONS，所以要併進來（部署跑 migration 靠它設 lock_timeout）。
    _idle_in_transaction = os.environ.get("DJANGO_DB_IDLE_IN_TRANSACTION_TIMEOUT", "").strip()
    if _idle_in_transaction:
        if not (_idle_in_transaction.isascii() and _idle_in_transaction.isdigit()):
            raise ImproperlyConfigured("DJANGO_DB_IDLE_IN_TRANSACTION_TIMEOUT 必須是 0 以上的整數秒數（0＝不設定）。")
        if int(_idle_in_transaction):
            _pg_options = os.environ.get("PGOPTIONS", "").strip()
            DATABASES["default"]["OPTIONS"] = {
                "options": f"{_pg_options} -c idle_in_transaction_session_timeout={int(_idle_in_transaction)}s".strip()
            }
    # T-477：daphne（ASGI）每個請求換執行緒，CONN_MAX_AGE 無法重用連線還會累積，改用 Django 內建連線池。
    # 只在設定 DJANGO_DB_POOL_MAX_SIZE 的程序啟用（正式站只有 web-blue／web-green）；CONN_MAX_AGE 必須維持 0。
    if os.environ.get("DJANGO_DB_POOL_MAX_SIZE"):
        try:
            _pool = {
                "min_size": int(os.environ.get("DJANGO_DB_POOL_MIN_SIZE", "2")),
                "max_size": int(os.environ["DJANGO_DB_POOL_MAX_SIZE"]),
                "timeout": float(os.environ.get("DJANGO_DB_POOL_TIMEOUT", "10")),
            }
        except ValueError as error:
            raise ImproperlyConfigured("DJANGO_DB_POOL_* 必須是數字。") from error
        if not 0 <= _pool["min_size"] <= _pool["max_size"] or _pool["max_size"] < 1 or _pool["timeout"] <= 0:
            raise ImproperlyConfigured("連線池設定不合理：需 0 ≤ 最小 ≤ 最大、最大 ≥ 1、等待秒數 > 0。")
        DATABASES["default"].update({"CONN_MAX_AGE": 0, "CONN_HEALTH_CHECKS": True})
        DATABASES["default"].setdefault("OPTIONS", {})["pool"] = _pool
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

if IS_PRODUCTION:
    if not os.environ.get("POSTGRES_HOST"):
        raise ImproperlyConfigured("正式環境必須使用 PostgreSQL。")
    if not os.environ.get("DJANGO_DB_USER") or not os.environ.get("DJANGO_DB_PASSWORD"):
        raise ImproperlyConfigured("正式環境必須設定獨立的 DJANGO_DB_USER 與 DJANGO_DB_PASSWORD。")
    if os.environ.get("DJANGO_DB_USER") == os.environ.get("POSTGRES_USER"):
        raise ImproperlyConfigured("Django runtime 不可使用 PostgreSQL 管理角色。")
    if (
        not _database_password
        or _database_password == "dmis"
        or _database_password.startswith("請替換")
    ):
        raise ImproperlyConfigured("正式環境必須設定非預設資料庫密碼。")
    if not ALLOWED_HOSTS or ALLOWED_HOSTS == ["*"]:
        raise ImproperlyConfigured("正式環境必須明確設定 DJANGO_ALLOWED_HOSTS。")

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 8},
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]
LANGUAGE_CODE = "zh-hant"
TIME_ZONE = "Asia/Taipei"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
# WhiteNoise 預設未登錄 PWA manifest 的 MIME。
WHITENOISE_MIMETYPES = {".webmanifest": "application/manifest+json"}
STORAGES = {
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if DEBUG
            # 雜湊檔名＋gzip，另在發布時去掉自家 CSS 的註解與多餘空白（T-478）。
            else "config.storage.MinifiedCompressedManifestStaticFilesStorage"
        ),
    },
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
}
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
FILE_UPLOAD_PERMISSIONS = 0o600
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 30 * 1024 * 1024
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = int(os.environ.get("DJANGO_SESSION_COOKIE_AGE", "43200"))
SESSION_SAVE_EVERY_REQUEST = False
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_FAILURE_VIEW = "sales.views.csrf_failure"  # 表單過期時顯示中文說明頁（T-202）
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"

if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = os.environ.get("DJANGO_SECURE_SSL_REDIRECT", "1") == "1"
    SESSION_COOKIE_SECURE = (
        os.environ.get(
            "DJANGO_SESSION_COOKIE_SECURE",
            "1" if SECURE_SSL_REDIRECT else "0",
        )
        == "1"
    )
    CSRF_COOKIE_SECURE = (
        os.environ.get(
            "DJANGO_CSRF_COOKIE_SECURE",
            "1" if SECURE_SSL_REDIRECT else "0",
        )
        == "1"
    )
    SECURE_HSTS_SECONDS = int(os.environ.get("DJANGO_SECURE_HSTS_SECONDS", "31536000"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    X_FRAME_OPTIONS = "DENY"
