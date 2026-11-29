import os

# Isolate pytest runs from the production SQLite database
os.environ.setdefault("SEISMIC_ORACLE_DB_PATH", ":memory:")
