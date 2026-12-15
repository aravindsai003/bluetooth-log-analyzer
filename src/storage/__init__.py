"""Where finished analyses are kept.

``base`` defines what the API needs from a store (no SQL, no framework);
``sqlite_repository`` and ``sqlite_migrations`` hold the SQLite implementation
and all of its SQL. The in-memory and file stores live in ``src/store.py`` and
``src/file_store.py`` and follow the same interface.
"""
