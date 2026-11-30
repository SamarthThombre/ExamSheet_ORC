import sys
import pytest
from pathlib import Path
import starlette.testclient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.jobs import job_store
from app.auth import init_auth_db

# Ensure TestClient provides valid default API key unless explicitly overridden (e.g. headers={})
_orig_init = starlette.testclient.TestClient.__init__

def _patched_init(self, app, *args, **kwargs):
    if "headers" not in kwargs or kwargs["headers"] is None:
        kwargs["headers"] = {"X-API-Key": "ep_admin_master_secret_key_deploy2"}
    _orig_init(self, app, *args, **kwargs)

starlette.testclient.TestClient.__init__ = _patched_init


@pytest.fixture(autouse=True)
def reset_server_state():
    """Ensures each test starts with a fresh DB and clean non-shutdown state."""
    init_auth_db()
    job_store.reset_shutdown()
    yield
    job_store.reset_shutdown()


@pytest.fixture(scope="session")
def synthetic_sheet_bytes() -> bytes:
    """In-memory synthetic JPEG sheet for CI-safe upload/auth/queue tests without data/."""
    import cv2
    import numpy as np

    canvas = np.full((1130, 800, 3), 248, dtype=np.uint8)
    cv2.rectangle(canvas, (30, 30), (770, 1100), (200, 200, 220), 2)
    cv2.putText(canvas, "SYNTHETIC EXAM COVER SHEET", (160, 110), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (60, 60, 90), 2)
    ok, enc = cv2.imencode(".jpg", canvas, [cv2.IMWRITE_JPEG_QUALITY, 85])
    assert ok
    return enc.tobytes()
