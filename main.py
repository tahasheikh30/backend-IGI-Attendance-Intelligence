"""
ASGI entrypoint: ``uvicorn main:app``.

Kept at the repository root so the start commands in Procfile, render.yaml and railway.json do not
change. All the real code lives in the ``app`` package; see ``app/factory.py`` for how the
application is assembled.
"""

from app.core.logging import configure_logging
from app.factory import create_app

configure_logging()
app = create_app()
