"""Database sessions for the dedicated, RLS-constrained upload scanner role."""
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.core.config import settings


if not settings.UPLOAD_SCAN_DATABASE_URL:
    raise RuntimeError("UPLOAD_SCAN_DATABASE_URL must configure the dedicated scanner database role")

_worker_url = make_url(settings.UPLOAD_SCAN_DATABASE_URL)
if _worker_url.username != "upload_scan_worker":
    raise RuntimeError("UPLOAD_SCAN_DATABASE_URL must use the upload_scan_worker database role")

_worker_engine = create_engine(settings.UPLOAD_SCAN_DATABASE_URL, pool_pre_ping=True)
ScanWorkerSessionLocal = sessionmaker(
    bind=_worker_engine,
    autoflush=False,
    autocommit=False,
)
