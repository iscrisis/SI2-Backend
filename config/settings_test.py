import os

# Única excepción a "solo PostgreSQL": permite importar la configuración base
# sin DATABASE_URL. La base se reemplaza por SQLite en memoria justo debajo.
os.environ["TAJI_TEST_SETTINGS"] = "1"

from .settings import *  # noqa: E402,F403


DATABASES = {  # noqa: F405
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
