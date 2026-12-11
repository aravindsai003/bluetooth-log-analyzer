"""HTTP layer for the Bluetooth Log Analyzer.

Only :mod:`src.web.app` and :mod:`src.web.main` need FastAPI. The helpers in
:mod:`src.web.limits` and :mod:`src.web.errors` are plain Python/ASGI, so the
command-line tool and the analysis engine never depend on a web framework.
"""
