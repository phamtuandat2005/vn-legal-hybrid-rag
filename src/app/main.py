import os
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from google import genai
from google.genai import errors as genai_errors

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
load_dotenv(PROJECT_ROOT / ".env")

from src.db.ingest_pg import get_database_url
from src.db.sync_qdrant import COLLECTION_NAME, get_qdrant_client
from src.rag.generator import generate_answer
from src.rag.retriever import (
    hydrate_parent_articles,
    reciprocal_rank_fusion,
    search_keyword_pg,
    search_vector_qdrant,
)
from src.settings import AskRequest, AskResponse, HealthResponse, SourceItem

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_INDEX = STATIC_DIR / "index.html"


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Khởi tạo các client dùng chung 1 lần duy nhất khi server bật."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        raise RuntimeError("Chưa điền GEMINI_API_KEY thật trong file .env.")

    app.state.db_url = get_database_url()
    app.state.qdrant = get_qdrant_client()
    app.state.genai = genai.Client(api_key=api_key)
    yield
    app.state.qdrant.close()


app = FastAPI(
    title="VN Legal Hybrid RAG API",
    description="API tra cứu pháp luật Việt Nam (PostgreSQL FTS + Qdrant Vector + RRF + Gemini).",
    version="0.1.0",
    lifespan=lifespan,
)


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def serve_chat_ui() -> FileResponse:
    """Trả về giao diện chat web tại đường dẫn gốc."""
    return FileResponse(STATIC_INDEX)


@app.get("/health", response_model=HealthResponse)
def health_check() -> HealthResponse:
    """Kiểm tra trạng thái kết nối PostgreSQL và Qdrant."""
    pg_status = "ok"
    qdrant_status = "ok"
    qdrant_points = 0

    try:
        with psycopg.connect(app.state.db_url) as conn, conn.cursor() as cur:
            cur.execute("SELECT 1")
    except psycopg.Error as exc:
        pg_status = f"error: {exc}"

    try:
        if app.state.qdrant.collection_exists(COLLECTION_NAME):
            qdrant_points = app.state.qdrant.count(COLLECTION_NAME).count
        else:
            qdrant_status = "missing_collection"
    except Exception as exc:  # noqa: BLE001
        qdrant_status = f"error: {exc}"

    overall = "ok" if (pg_status == "ok" and qdrant_status == "ok") else "degraded"
    return HealthResponse(status=overall, postgres=pg_status, qdrant=qdrant_status, qdrant_points=qdrant_points)


@app.post("/ask", response_model=AskResponse)
def ask_legal(req: AskRequest) -> AskResponse:
    """Nhận câu hỏi pháp luật -> Hybrid Retrieval (RRF) -> sinh câu trả lời có trích dẫn."""
    started = time.perf_counter()
    rank_lists: list[list[str]] = []

    try:
        with psycopg.connect(app.state.db_url) as conn:
            if req.mode in ("keyword", "hybrid"):
                rank_lists.append(search_keyword_pg(conn, req.query, limit=20, doc_type=req.doc_type))
            if req.mode in ("vector", "hybrid"):
                rank_lists.append(
                    search_vector_qdrant(app.state.qdrant, app.state.genai, req.query, limit=20, doc_type=req.doc_type)
                )
            rrf_results = reciprocal_rank_fusion(rank_lists)
            articles = hydrate_parent_articles(conn, rrf_results, top_articles=req.top_articles)

        result = generate_answer(req.query, articles, app.state.genai)
    except genai_errors.APIError as exc:
        status_code = 429 if exc.code == 429 else 502
        raise HTTPException(status_code=status_code, detail=f"Gemini API error ({exc.code}): {exc.message}") from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    latency_ms = int((time.perf_counter() - started) * 1000)
    return AskResponse(
        answer=result["answer"],
        mode=req.mode,
        latency_ms=latency_ms,
        sources=[SourceItem(**src) for src in result["sources"]],
    )
