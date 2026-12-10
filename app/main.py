from contextlib import asynccontextmanager
import hmac
import logging
from pathlib import Path
import time
import uuid

from fastapi import APIRouter, FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException
import uvicorn

from app.core.config import settings
from app.core.database import (
    SessionLocal,
    check_database_connection,
    init_db,
)
from app.core.exceptions import AppException, DatabaseConnectionError
from app.core.security import hash_password
from app.models.auth import AuthAccount, Workspace, WorkspaceMember
from app.routers import (
    auth,
    finance_v2,
    health,
    installments,
    loan_requests,
    loans,
    payments,
    sharing,
    users,
    workspace_entities,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

HTTP_STATUS_CODE_MAP = {
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "RESOURCE_NOT_FOUND",
    409: "RESOURCE_CONFLICT",
    422: "VALIDATION_ERROR",
    503: "DATABASE_UNAVAILABLE",
}


def _error_response(
    *,
    status_code: int,
    code: str,
    message: str,
    details: object = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "code": code,
                "message": message,
                "details": details,
            }
        },
    )


def _bootstrap_global_admin() -> None:
    email = settings.BOOTSTRAP_ADMIN_EMAIL.strip().lower()
    password = settings.BOOTSTRAP_ADMIN_PASSWORD
    if not email or not password:
        logger.info(
            "Bootstrap de admin global ignorado (variáveis não definidas)."
        )
        return
    db = SessionLocal()
    try:
        from sqlalchemy import func
        from app.core.security import verify_password

        existing_by_email = db.scalar(
            select(AuthAccount).where(func.lower(AuthAccount.email) == email)
        )
        if existing_by_email is not None:
            changed = False
            if not existing_by_email.is_global_admin:
                existing_by_email.is_global_admin = True
                changed = True
            if existing_by_email.role != "admin":
                existing_by_email.role = "admin"
                changed = True
            if existing_by_email.status != "active":
                existing_by_email.status = "active"
                changed = True
            if not verify_password(password, existing_by_email.password_hash):
                existing_by_email.password_hash = hash_password(password)
                changed = True
            if changed:
                db.commit()
                logger.info("Admin global sincronizado: %s", email)
            else:
                logger.info("Admin global verificado e ativo: %s", email)
            return

        existing_global = db.scalar(
            select(AuthAccount.id)
            .where(AuthAccount.is_global_admin.is_(True))
            .limit(1)
        )
        if existing_global is not None:
            return
        name = settings.BOOTSTRAP_ADMIN_NAME.strip() or "Administrador"
        ws = Workspace(name=f"Espaço de {name}")
        db.add(ws)
        db.flush()
        acc = AuthAccount(
            name=name,
            email=email,
            phone="",
            password_hash=hash_password(password),
            role="admin",
            is_global_admin=True,
            workspace_id=ws.id,
            status="active",
        )
        db.add(acc)
        db.flush()
        ws.owner_account_id = acc.id
        db.add(
            WorkspaceMember(
                workspace_id=ws.id,
                name=name,
                email=email,
                role="admin",
                status="active",
            )
        )
        db.commit()
        logger.info("Admin global inicial criado: %s", email)
    except IntegrityError:
        db.rollback()
    finally:
        db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        check_database_connection()
        init_db()
        _bootstrap_global_admin()
        logger.info("Conexão com o banco de dados estabelecida com sucesso!")
    except DatabaseConnectionError as exc:
        logger.error(
            "Não foi possível conectar ao banco na inicialização: %s",
            exc.message,
        )
    yield


app = FastAPI(
    title=settings.APP_NAME,
    debug=settings.DEBUG,
    lifespan=lifespan,
)


@app.middleware("http")
async def request_context_middleware(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
    start_time = time.perf_counter()

    if (
        settings.API_CLIENT_KEY
        and request.method != "OPTIONS"
        and request.url.path.startswith("/api")
        and request.url.path != "/api/health"
    ):
        provided = request.headers.get("X-Client-Key", "")
        if not hmac.compare_digest(provided, settings.API_CLIENT_KEY):
            response = _error_response(
                status_code=403,
                code="INVALID_CLIENT_KEY",
                message="Acesso permitido apenas via frontend ou Postman.",
            )
            response.headers["X-Request-ID"] = request_id
            return response

    response = await call_next(request)
    duration_ms = (time.perf_counter() - start_time) * 1000
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Process-Time"] = f"{duration_ms:.2f}ms"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    logger.info(
        "[%s] %s %s -> %s (%.2fms)",
        request_id,
        request.method,
        request.url.path,
        response.status_code,
        duration_ms,
    )
    return response


@app.exception_handler(AppException)
async def app_exception_handler(
    request: Request, exc: AppException
) -> JSONResponse:
    return _error_response(
        status_code=exc.status_code,
        code=exc.code,
        message=exc.message,
        details=exc.details,
    )


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(
    request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    code = HTTP_STATUS_CODE_MAP.get(exc.status_code, "HTTP_ERROR")
    message = (
        exc.detail if isinstance(exc.detail, str) else "Erro na requisição."
    )
    details = exc.detail if not isinstance(exc.detail, str) else None
    return _error_response(
        status_code=exc.status_code,
        code=code,
        message=message,
        details=details,
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    sanitized_errors = [
        {
            "field": ".".join(str(loc) for loc in err.get("loc", [])),
            "message": err.get("msg", "Valor inválido."),
            "type": err.get("type", "value_error"),
        }
        for err in exc.errors()
    ]
    return _error_response(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        code="VALIDATION_ERROR",
        message="Dados de entrada inválidos.",
        details=sanitized_errors,
    )


@app.exception_handler(IntegrityError)
async def integrity_error_handler(
    request: Request, exc: IntegrityError
) -> JSONResponse:
    logger.warning("IntegrityError capturado: %s", exc)
    return _error_response(
        status_code=status.HTTP_409_CONFLICT,
        code="RESOURCE_CONFLICT",
        message="Conflito de integridade ao processar os dados.",
        details=None,
    )


@app.exception_handler(OperationalError)
async def operational_error_handler(
    request: Request, exc: OperationalError
) -> JSONResponse:
    logger.error("OperationalError no banco de dados: %s", exc)
    return _error_response(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        code="DATABASE_UNAVAILABLE",
        message="Banco de dados indisponível no momento.",
        details=None,
    )


@app.exception_handler(SQLAlchemyError)
async def sqlalchemy_error_handler(
    request: Request, exc: SQLAlchemyError
) -> JSONResponse:
    logger.error("Erro de banco de dados: %s", exc)
    return _error_response(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        code="INTERNAL_SERVER_ERROR",
        message="Erro interno ao processar operação no banco de dados.",
        details=None,
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(
    request: Request, exc: Exception
) -> JSONResponse:
    logger.exception("Erro inesperado não tratado: %s", exc)
    return _error_response(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        code="INTERNAL_SERVER_ERROR",
        message="Ocorreu um erro interno inesperado.",
        details=None,
    )


api_router = APIRouter(prefix="/api")
api_router.include_router(health.router)
api_router.include_router(users.router)
api_router.include_router(loan_requests.router)
api_router.include_router(loans.router)
api_router.include_router(installments.router)
api_router.include_router(payments.router)
api_router.include_router(auth.router)
api_router.include_router(workspace_entities.router)
api_router.include_router(finance_v2.router)
api_router.include_router(sharing.router)

app.include_router(health.router)
app.include_router(api_router)

frontend_dir = Path(settings.FRONTEND_DIST_DIR)
if not frontend_dir.is_absolute():
    frontend_dir = (Path(__file__).resolve().parent.parent / frontend_dir)
frontend_index = frontend_dir / "index.html"

if frontend_index.is_file():
    assets_dir = frontend_dir / "assets"
    if assets_dir.is_dir():
        app.mount(
            "/assets",
            StaticFiles(directory=str(assets_dir)),
            name="frontend-assets",
        )

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str):
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found")
        if full_path:
            candidate = (frontend_dir / full_path).resolve()
            if (
                candidate.is_file()
                and frontend_dir.resolve() in candidate.parents
            ):
                return FileResponse(str(candidate))
        return FileResponse(str(frontend_index))
else:

    @app.get("/", tags=["Root"])
    def root():
        return {"message": f"{settings.APP_NAME} está rodando!"}


fastapi_app = app
cors_origins = (
    [
        origin.strip()
        for origin in settings.CORS_ORIGINS.split(",")
        if origin.strip()
    ]
    if isinstance(settings.CORS_ORIGINS, str)
    else list(settings.CORS_ORIGINS)
)
app = CORSMiddleware(
    fastapi_app,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


if __name__ == "__main__":
    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=True)
