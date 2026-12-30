import logging
import os
import re
import sys
import time
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from psycopg.rows import dict_row
from qdrant_client import QdrantClient, models

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.db.ingest_pg import get_database_url

load_dotenv(PROJECT_ROOT / ".env")

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
logger = logging.getLogger(__name__)

COLLECTION_NAME = "vn_legal_chunks"
EMBED_MODEL = "gemini-embedding-001"
VECTOR_SIZE = 768
BATCH_SIZE = 50
SLEEP_BETWEEN_BATCHES = 32.0  # Free Tier giới hạn 100 chunk-requests/phút
PAYLOAD_INDEX_FIELDS = ("doc_number", "doc_type", "status", "document_id")
RE_RETRY_SECONDS = re.compile(r"retry in ([\d.]+)s", re.IGNORECASE)


def get_qdrant_client() -> QdrantClient:
    """Kết nối Qdrant Cloud (nếu có QDRANT_URL) hoặc Qdrant Docker local."""
    if url := os.getenv("QDRANT_URL", "").strip():
        api_key = os.getenv("QDRANT_API_KEY", "").strip() or None
        return QdrantClient(url=url, api_key=api_key)
    return QdrantClient(host=os.getenv("QDRANT_HOST", "localhost"), port=int(os.getenv("QDRANT_PORT", "6333")))


def ensure_collection(qdrant: QdrantClient) -> None:
    """Tạo collection Qdrant và các payload index nếu chưa tồn tại."""
    if not qdrant.collection_exists(COLLECTION_NAME):
        qdrant.create_collection(
            collection_name=COLLECTION_NAME,
            vectors_config=models.VectorParams(size=VECTOR_SIZE, distance=models.Distance.COSINE),
        )
        logger.info("Đã tạo collection '%s' (size=%d, distance=COSINE)", COLLECTION_NAME, VECTOR_SIZE)

    for field in PAYLOAD_INDEX_FIELDS:
        qdrant.create_payload_index(
            collection_name=COLLECTION_NAME,
            field_name=field,
            field_schema=models.PayloadSchemaType.KEYWORD,
        )


def fetch_chunks_from_pg(conn: psycopg.Connection) -> list[dict]:
    """Đọc toàn bộ chunks từ PostgreSQL kèm metadata văn bản để đồng bộ sang Qdrant."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT c.id, c.article_id, c.document_id, c.clause_number, c.citation_label,
                   c.chunk_text, c.token_count, d.doc_number, d.doc_type, d.status
            FROM chunks c
            JOIN documents d ON d.id = c.document_id
            ORDER BY d.doc_number, c.id
            """
        )
        return cur.fetchall()


def fetch_existing_point_ids(qdrant: QdrantClient) -> set[str]:
    """Lấy toàn bộ point ID đang có trong Qdrant (chỉ lấy ID, không tải vector/payload)."""
    existing_ids: set[str] = set()
    offset = None
    while True:
        points, offset = qdrant.scroll(
            collection_name=COLLECTION_NAME, limit=500, offset=offset,
            with_payload=False, with_vectors=False,
        )
        existing_ids.update(str(p.id) for p in points)
        if offset is None:
            break
    return existing_ids


def _extract_retry_seconds(exc: Exception, default: float) -> float:
    """Đọc thời gian chờ khuyến nghị từ thông báo lỗi 429 của Gemini API."""
    match = RE_RETRY_SECONDS.search(str(exc))
    if match:
        return float(match.group(1)) + 2.0
    return default


def embed_batch(client: genai.Client, texts: list[str], max_retries: int = 5) -> list[list[float]]:
    """Gọi Gemini Embedding API cho 1 lô văn bản kèm retry tự động đọc retryDelay khi gặp 429."""
    for attempt in range(max_retries):
        try:
            result = client.models.embed_content(
                model=EMBED_MODEL,
                contents=texts,
                config=types.EmbedContentConfig(task_type="RETRIEVAL_DOCUMENT", output_dimensionality=VECTOR_SIZE),
            )
            return [list(emb.values) for emb in result.embeddings]
        except genai_errors.APIError as exc:
            if "PerDay" in str(exc):
                logger.error("Đã hết quota NGÀY (RPD) của Gemini Embedding API — dừng ngay để không chờ vô ích.")
                raise
            wait_seconds = _extract_retry_seconds(exc, default=35.0 * (attempt + 1))
            logger.warning("Lỗi Gemini API lần %d/%d (%s). Chờ %.1fs rồi thử lại...", attempt + 1, max_retries, exc.code, wait_seconds)
            if attempt == max_retries - 1:
                raise
            time.sleep(wait_seconds)
    raise RuntimeError("Không thể tạo embedding cho batch hiện tại.")


def sync_all() -> None:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        raise SystemExit("Chưa điền GEMINI_API_KEY thật trong file .env (lấy tại https://aistudio.google.com/apikey).")

    qdrant = get_qdrant_client()
    genai_client = genai.Client(api_key=api_key)

    ensure_collection(qdrant)

    with psycopg.connect(get_database_url()) as conn:
        rows = fetch_chunks_from_pg(conn)
    if not rows:
        logger.warning("Không có chunk nào trong PostgreSQL để đồng bộ.")
        return

    valid_ids = {str(row["id"]) for row in rows}
    existing_ids = fetch_existing_point_ids(qdrant)

    # 1. Xóa các vector mồ côi không còn tồn tại trong PostgreSQL
    orphan_ids = sorted(existing_ids - valid_ids)
    if orphan_ids:
        qdrant.delete(collection_name=COLLECTION_NAME, points_selector=models.PointIdsList(points=orphan_ids))
        logger.info("Đã xóa %d vector mồ côi khỏi Qdrant", len(orphan_ids))

    # 2. Chỉ embed và upsert những chunk chưa có trong Qdrant
    missing_rows = [row for row in rows if str(row["id"]) not in existing_ids]
    logger.info("Tổng PG=%d | Đã có Qdrant=%d | Cần embed mới=%d", len(rows), len(valid_ids & existing_ids), len(missing_rows))

    for start in range(0, len(missing_rows), BATCH_SIZE):
        batch = missing_rows[start : start + BATCH_SIZE]
        texts = [row["chunk_text"] for row in batch]
        vectors = embed_batch(genai_client, texts)

        points = [
            models.PointStruct(
                id=str(row["id"]),
                vector=vector,
                payload={
                    "article_id": str(row["article_id"]),
                    "document_id": str(row["document_id"]),
                    "doc_number": row["doc_number"],
                    "doc_type": row["doc_type"],
                    "status": row["status"],
                    "clause_number": row["clause_number"],
                    "citation_label": row["citation_label"],
                    "token_count": row["token_count"],
                },
            )
            for row, vector in zip(batch, vectors)
        ]
        qdrant.upsert(collection_name=COLLECTION_NAME, points=points, wait=True)
        logger.info("Đã sync %d/%d chunks", min(start + BATCH_SIZE, len(missing_rows)), len(missing_rows))

        if start + BATCH_SIZE < len(missing_rows):
            time.sleep(SLEEP_BETWEEN_BATCHES)

    logger.info("Hoàn tất đồng bộ Qdrant (collection='%s', tổng=%d points)", COLLECTION_NAME, qdrant.count(COLLECTION_NAME).count)


if __name__ == "__main__":
    sync_all()
