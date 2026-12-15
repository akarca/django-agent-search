import os

SECRET_KEY = "test"
DEBUG = False
ALLOWED_HOSTS = ["*"]
INSTALLED_APPS = ["django.contrib.contenttypes", "django.contrib.auth", "agent_search"]
MIDDLEWARE = ["agent_search.markdown.MarkdownMiddleware", "agent_search.middleware.AgentSearchMetaMiddleware"]
ROOT_URLCONF = "tests.urls"
USE_TZ = True
LANGUAGE_CODE = "en"
if os.environ.get("PG_DATABASE"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ["PG_DATABASE"],
            "HOST": os.environ.get("PG_HOST", ""),
            "USER": os.environ.get("PG_USER", ""),
            "PASSWORD": os.environ.get("PG_PASSWORD", ""),
        }
    }
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
AGENT_SEARCH = {"BASE_URL": "https://example.com", "DELAY": 0, "CACHE_SECONDS": 0}
