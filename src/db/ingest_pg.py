import json
import logging
import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

load_dotenv(PROJECT_ROOT / ".env")

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
logger = logging.getLogger(__name__)

PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def get_database_url() -> str:
    """Xây dựng chuỗi kết nối PostgreSQL từ biến môi trường."""
    if url := os.getenv("DATABASE_URL"):
        return url
    user = os.getenv("POSTGRES_USER", "postgres")
    password = os.getenv("POSTGRES_PASSWORD", "vn_legal_rag")
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    db = os.getenv("POSTGRES_DB", "vn_legal_rag")
    return f"postgresql://{user}:{password}@{host}:{port}/{db}"


def ensure_schema(conn: psycopg.Connection) -> None:
    """Đảm bảo 3 bảng documents, articles, chunks và các index đã tồn tại."""
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with conn.cursor() as cur:
        cur.execute(schema_sql)
    conn.commit()


def ingest_articles_and_chunks(conn: psycopg.Connection, document_id: str, articles: list[dict],) -> tuple[int, int]:
    """Chèn danh sách Điều (parent) và Khoản/Điểm (child) cho 1 văn bản."""
    article_count = 0
    chunk_count = 0

    with conn.cursor() as cur:
        for art in articles:
            cur.execute(
                """
                INSERT INTO articles (document_id, chapter_title, section_title,
                    article_number, article_title, full_text, order_index)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (document_id, art.get("chapter_title", ""), art.get("section_title", ""),
                 art["article_number"], art["article_title"], art["full_text"], art["order_index"]),
            )
            article_id = cur.fetchone()[0]
            article_count += 1

            for chunk in art.get("chunks", []):
                cur.execute(
                    """
                    INSERT INTO chunks (article_id, document_id, clause_number,
                        citation_label, chunk_text, token_count)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (article_id, document_id, chunk["clause_number"],
                     chunk["citation_label"], chunk["chunk_text"], chunk["token_count"]),
                )
                chunk_count += 1

    return article_count, chunk_count


def ingest_document(conn: psycopg.Connection, payload: dict) -> str:
    """Nạp idempotent 1 file *.parsed.json vào PostgreSQL theo content_hash."""
    doc = payload["document"]
    stats = payload["stats"]
    doc_number = doc["doc_number"]

    if stats["article_count"] == 0:
        logger.warning(
            "Bỏ qua [%s] (%s): chưa có nội dung (needs_ocr=%s)",
            doc_number,
            doc["slug"],
            doc.get("needs_ocr", False),
        )
        return "skipped_empty"

    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, content_hash FROM documents WHERE doc_number = %s",
            (doc_number,),
        )
        existing = cur.fetchone()

        if existing is not None:
            existing_id, existing_hash = existing
            if existing_hash == doc["content_hash"]:
                logger.info("Bỏ qua [%s]: không thay đổi (content_hash trùng)", doc_number)
                return "skipped_unchanged"
            logger.info("Phát hiện cập nhật [%s]: xóa bản cũ và nạp lại", doc_number)
            cur.execute("DELETE FROM documents WHERE id = %s", (existing_id,))

        cur.execute(
            """
            INSERT INTO documents (doc_number, slug, title, doc_type,
                status, source_url, content_hash, char_count, crawled_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (doc_number, doc["slug"], doc["title"], doc["doc_type"],
             doc["status"], doc["url"], doc["content_hash"], doc["char_count"], doc.get("crawled_at")),
        )
        document_id = cur.fetchone()[0]

    art_count, chunk_count = ingest_articles_and_chunks(conn, document_id, payload["articles"])
    logger.info("Đã nạp [%s]: %d Điều, %d Chunks", doc_number, art_count, chunk_count)
    return "ingested"


def main() -> None:
    parsed_files = sorted(PROCESSED_DIR.glob("*.parsed.json"))
    if not parsed_files:
        logger.warning("Không tìm thấy file *.parsed.json nào trong %s", PROCESSED_DIR)
        return

    db_url = get_database_url()
    summary = {"ingested": 0, "skipped_unchanged": 0, "skipped_empty": 0}

    with psycopg.connect(db_url) as conn:
        ensure_schema(conn)
        for path in parsed_files:
            payload = json.loads(path.read_text(encoding="utf-8"))
            with conn.transaction():
                status = ingest_document(conn, payload)
            summary[status] += 1

    logger.info("Hoàn tất ingest PostgreSQL: %s", summary)


if __name__ == "__main__":
    main()