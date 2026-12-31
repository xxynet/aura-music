import os
import tempfile

# Isolate persistence before the FastAPI app module binds DATA_DIR.
_DATA_DIR = tempfile.mkdtemp(prefix="aura-music-test-")
os.environ["AURA_DATA_DIR"] = _DATA_DIR
os.environ.setdefault("AURA_JWT_SECRET", "aura-test-secret")
