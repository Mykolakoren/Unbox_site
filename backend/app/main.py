import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware
from slowapi.errors import RateLimitExceeded
from slowapi import _rate_limit_exceeded_handler
from sqlalchemy import text
from sqlmodel import Session
from .db.session import init_db, engine
from .db.init_data import init_data
from .core.config import settings
from .core.rate_limit import limiter
from .api.v1 import api_router

logger = logging.getLogger(__name__)

# ── Sentry (§5#5) — опт-ин трекинг ошибок бэкенда. Полный no-op, если пакет
# не установлен ИЛИ не задан SENTRY_DSN. Чтобы включить на проде:
#   venv/bin/pip install "sentry-sdk[fastapi]"  +  SENTRY_DSN=... в .env
import os as _os
_sentry_dsn = _os.getenv("SENTRY_DSN") or getattr(settings, "SENTRY_DSN", None)
if _sentry_dsn:
    try:
        import sentry_sdk
        sentry_sdk.init(
            dsn=_sentry_dsn,
            environment=_os.getenv("ENVIRONMENT", "production"),
            traces_sample_rate=0.0,   # только ошибки, без перф-трейсов
            send_default_pii=False,
        )
    except Exception:  # пакет не установлен / кривой DSN — не роняем старт
        import logging as _logging
        _logging.getLogger(__name__).warning("Sentry init skipped", exc_info=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    init_data()
    yield

app = FastAPI(
    title=settings.PROJECT_NAME,
    description="Backend API for Unbox Coworking Booking System",
    version="0.1.0",
    lifespan=lifespan,
    openapi_url=f"{settings.API_V1_STR}/openapi.json"
)

# Rate limiting — wire the shared limiter + default 429 handler. Individual
# endpoints opt-in via @limiter.limit("...") decorators in their router files.
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

from fastapi.staticfiles import StaticFiles
import os

# Ensure uploads directory exists
UPLOAD_DIR = os.path.join(os.path.dirname(__file__), "..", "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

# Mount static files
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")


@app.middleware("http")
async def _uploads_nosniff(request, call_next):
    """25.10 (аудит): браузер не «угадывает» тип загруженного файла — картинка
    остаётся картинкой, даже если внутри что-то похожее на страницу."""
    response = await call_next(request)
    if request.url.path.startswith("/uploads/"):
        response.headers["X-Content-Type-Options"] = "nosniff"
    return response

# 07.12: надзор за действиями «сверх прав администратора» — запись в историю
# клиента и сообщение владельцу после успешного запроса (services/senior_watch.py).
from .services import senior_watch as _senior_watch  # noqa: E402
app.middleware("http")(_senior_watch.http_middleware)

# CORS Middleware (Allow Frontend to connect)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.BACKEND_CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Турникет «кто из администраторов что может менять» (переезд 21.11.2026) —
# один на весь API, см. services/staff_scope.py.
from fastapi import Depends as _Depends  # noqa: E402
from .api.staff_guard import enforce_staff_scope  # noqa: E402
app.include_router(api_router, prefix=settings.API_V1_STR,
                   dependencies=[_Depends(enforce_staff_scope)])

# Per-post SEO (root-level /news/{slug}, /articles/{slug}) — nginx проксирует
# только эти паттерны сюда, отдаём index.html с per-post og-мета (см. app/seo.py).
from app.seo import router as seo_router  # noqa: E402
app.include_router(seo_router)



@app.get("/")
def read_root():
    return {"message": "Welcome to Unbox Booking API"}

@app.get("/health")
def health_check(response: Response):
    """Liveness + DB readiness.

    Used as the deploy health-gate and by external uptime monitoring, so it has
    to fail when the DB is gone. The droplet has 458 MB RAM for nginx + uvicorn
    + Postgres: on OOM the kernel kills Postgres (the fattest process) while
    uvicorn survives — a constant {"status":"ok"} kept the monitoring green
    while every real request returned 500.
    """
    try:
        with Session(engine) as session:
            session.exec(text("SELECT 1")).one()
    except Exception as exc:
        logger.exception("[health] database check failed")
        response.status_code = 503
        return {"status": "error", "database": "down", "detail": str(exc)[:200]}
    return {"status": "ok", "database": "ok"}
