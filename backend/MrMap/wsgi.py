"""
WSGI config for MrMap project.
It exposes the WSGI callable as a module-level variable named ``application``.
For more information on this file, see
https://docs.djangoproject.com/en/2.1/howto/deployment/wsgi/
"""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "MrMap.settings")

# Before the application, and therefore before Django builds its middleware
# chain: the upstream Django instrumentor of setup_telemetry() is a middleware
# and only reaches a request which is built after it was inserted. This is also
# why the HTTP server of this deployment must not preload (see
# .bash_scripts/process_defaults.sh) - imported by a preloading master, this
# module would install the providers and their exporter threads there, where a
# forked worker cannot use them.
from system.telemetry import setup_telemetry  # noqa: E402

setup_telemetry("http")

application = get_wsgi_application()
