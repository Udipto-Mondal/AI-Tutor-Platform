import os
import sys
import time
from pathlib import Path
from contextlib import asynccontextmanager

# Ensure backend root is always in Python module search path
backend_dir = Path(__file__).resolve().parent.parent
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.core.config import settings
from app.core.logging_config import setup_logging, get_logger
from app.api.routes_documents import router as doc_router, load_sample_materials
from app.api.routes_quiz import router as quiz_router
from app.api.routes_grading import router as grading_router
from app.api.routes_analytics import router as analytics_router
from app.api.routes_study_plan import router as study_plan_router
from app.api.routes_tutor import router as tutor_router
from app.api.routes_mlops import router as mlops_router
from app.services.ml.knowledge_tracing import knowledge_tracer

setup_logging()
logger = get_logger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize sample RAG materials and ensure the production ML model is ready."""
    logger.info("[%s] Starting up...", settings.PROJECT_NAME)
    model_path = settings.MODELS_DIR / "production_weak_topic_model.joblib"
    if not model_path.exists():
        # Train in a background thread so the server binds its port and passes the
        # host's health check right away (training + MLflow can take minutes on a small instance).
        import threading

        def _train():
            logger.info("[%s] Production ML model not found at %s; training in background...", settings.PROJECT_NAME, model_path)
            try:
                mlops_dir = Path(__file__).resolve().parent.parent.parent / "mlops"
                if str(mlops_dir) not in sys.path:
                    sys.path.insert(0, str(mlops_dir))
                from train_knowledge_model import train_and_track_experiments
                train_and_track_experiments()
                knowledge_tracer._load_production_model()
                logger.info("[%s] Background training finished.", settings.PROJECT_NAME)
            except Exception as e:
                logger.warning("[%s] Auto-training skipped: %s", settings.PROJECT_NAME, e)

        threading.Thread(target=_train, name="startup-training", daemon=True).start()
    try:
        from app.db.storage import storage
        from app.services.rag.ingestion import backfill_sections
        n = backfill_sections(storage)
        if n:
            logger.info("[%s] Added section labels to %d stored document(s).", settings.PROJECT_NAME, n)
    except Exception as e:
        logger.warning("[%s] Section labelling skipped: %s", settings.PROJECT_NAME, e)
    try:
        await load_sample_materials()
        logger.info("[%s] Sample materials loaded successfully.", settings.PROJECT_NAME)
    except Exception as e:
        logger.warning("[%s] Sample materials auto-load notice: %s", settings.PROJECT_NAME, e)
    yield
    logger.info("[%s] Shutting down...", settings.PROJECT_NAME)
    from app.db.remote_store import remote_store
    if not remote_store.flush():
        logger.warning("[%s] Some data had not reached the database at shutdown.", settings.PROJECT_NAME)

app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.PROJECT_VERSION,
    description="End-to-End AI Tutoring Platform with RAG, Vision Grading, Knowledge Tracing & MLflow",
    lifespan=lifespan
)

# Enable CORS for React frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def log_requests(request: Request, call_next):
    """Log HTTP request method, path, status code, and execution latency."""
    start = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    logger.info("%s %s -> %d (%.1f ms)", request.method, request.url.path, response.status_code, elapsed_ms)
    return response

# Mount models / static artifacts if present
if settings.MODELS_DIR.exists():
    app.mount("/static/models", StaticFiles(directory=str(settings.MODELS_DIR)), name="models")

# Include Routers
app.include_router(doc_router, prefix=settings.API_V1_PREFIX)
app.include_router(quiz_router, prefix=settings.API_V1_PREFIX)
app.include_router(grading_router, prefix=settings.API_V1_PREFIX)
app.include_router(analytics_router, prefix=settings.API_V1_PREFIX)
app.include_router(study_plan_router, prefix=settings.API_V1_PREFIX)
app.include_router(tutor_router, prefix=settings.API_V1_PREFIX)
app.include_router(mlops_router, prefix=settings.API_V1_PREFIX)

@app.get("/", include_in_schema=False)
async def root():
    return {
        "message": "AI Tutor Platform — Backend API",
        "frontend_ui": "http://localhost:5173",
        "api_docs": "http://127.0.0.1:8000/docs",
        "health": "http://127.0.0.1:8000/health"
    }

@app.get("/health")
async def health_check():
    return {
        "status": "healthy",
        "service": settings.PROJECT_NAME,
        "version": settings.PROJECT_VERSION
    }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host=settings.HOST, port=settings.PORT, reload=settings.DEBUG)
