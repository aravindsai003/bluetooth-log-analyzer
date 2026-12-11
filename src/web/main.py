"""ASGI entry point: ``uvicorn src.web.main:app``.

Settings come from ``BTLA_*`` environment variables (see docs/api-contract.md).
"""

from src.web.app import create_app

app = create_app()
