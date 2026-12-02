"""Database sessions for the dedicated, RLS-constrained upload scanner role."""
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.core.config import settings


if settings.UPLOAD_SCAN_DATABASE_URL:
    _worker_url = make_url(settings.UPLOAD_SCAN_DATABASE_URL)
    _expected_username = "upload_scan_worker"
    # Validate that the database URL uses the dedicated upload_scan_worker role.
    # Accepted forms:
    #   - upload_scan_worker                                    (direct connection)
    #   - upload_scan_worker.<SUPABASE_PROJECT_ID>              (Supabase pooler)
    # The expected project ID comes from trusted configuration, never from the
    # supplied URL itself. Empty suffixes, arbitrary suffixes, and unrelated roles
    # are rejected.
    if _worker_url.username == _expected_username:
        pass  # Direct connection form - always accepted
    elif settings.SUPABASE_PROJECT_ID and _worker_url.username == f"{_expected_username}.{settings.SUPABASE_PROJECT_ID}":
        pass  # Supabase pooler project-qualified form - validated against trusted config
    else:
        raise RuntimeError(
            "UPLOAD_SCAN_DATABASE_URL must use the upload_scan_worker database role "
            "(optionally project-qualified as upload_scan_worker.<SUPABASE_PROJECT_ID>)"
        )

    # Scan worker uses a smaller pool since it's a single-threaded process.
    # Total connections = main_pool (10) + scan_pool (3) + overflow (5+2) = 20 max.
    # Well within typical provider limits (100-500).
    _worker_engine = create_engine(
        settings.UPLOAD_SCAN_DATABASE_URL,
        pool_pre_ping=True,
        pool_size=3,
        max_overflow=2,
        pool_timeout=30,
        pool_recycle=300,
    )
else:
    _worker_engine = None

ScanWorkerSessionLocal = sessionmaker(
    bind=_worker_engine,
    autoflush=False,
    autocommit=False) if _worker_engine else None
