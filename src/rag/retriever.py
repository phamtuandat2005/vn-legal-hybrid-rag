from psycopg.rows import dict_row
import psycopg
from qdrant_client import QdrantClient, models
from google import genai
from google.genai import types
import sys
import os
import re
from pathlib import Path
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
load_dotenv(PROJECT_ROOT / ".env")

from src.db.ingest_pg import get_database_url
from src.db.sync_qdrant import COLLECTION_NAME, EMBED_MODEL, VECTOR_SIZE, get_qdrant_client

VI_STOPWORDS = {
    "là", "gì", "của", "và", "các", "những", "có", "được", "không",
    "cho", "với", "trong", "khi", "thì", "như", "thế", "nào", "này",
    "để", "về", "từ", "đến", "bị", "theo", "tại", "một", "hay", "hoặc",
}

def build_or_tsquery(query: str) -> str:
    """
        Chuyển câu hỏi người dùng thành chuỗi truy vấn OR cho PostgreSQL Full-Text Search.

        Args:
            query: Câu hỏi gốc của người dùng.
        Returns:
            Chuỗi các từ khóa nối bằng " | " (đã bỏ dấu câu, stopword và từ trùng);
            trả về "" nếu không còn từ khóa hợp lệ.
    """
    tokens = re.findall(r"\w+", query.lower())
    filtered = [t for t in tokens if t not in VI_STOPWORDS]
    unique_tokens = list(dict.fromkeys(filtered))

    return " | ".join(unique_tokens)

def search_keyword_pg(conn, query: str, limit: int = 20, doc_type: str |None = None) -> list[str]:
    """
        Tìm kiếm từ khóa trong PostgreSQL Full-Text Search (sử dụng cột tsv và toán tử OR).

        Args:
            conn: Kết nối PostgreSQL đang mở.
            query: Câu hỏi truy vấn của người dùng.
            limit: Số lượng chunk tối đa trả về.
            doc_type: Lọc theo loại văn bản (vd: "Luật", "Nghị định"), None nếu tìm tất cả.
        Returns:
            Danh sách chunk_id (list[str]) sắp xếp theo điểm ts_rank_cd giảm dần.
    """

    tsq = build_or_tsquery(query)
    if not tsq: return []

    with conn.cursor(row_factory =dict_row) as cur:
        cur.execute(
            """
            SELECT c.id, ts_rank_cd(c.tsv, to_tsquery('simple', %s)) AS score
            FROM chunks c JOIN documents d ON d.id = c.document_id
            WHERE c.tsv @@ to_tsquery('simple', %s)
            AND (%s::text IS NULL OR d.doc_type = %s)
            ORDER BY score DESC LIMIT %s
            """,
            (tsq, tsq, doc_type, doc_type, limit)
        )
        return [str(row["id"]) for row in cur.fetchall()]

    
    


def search_vector_qdrant(qdrant: QdrantClient, genai_client: genai.Client, query: str, limit: int = 20, doc_type: str | None = None) -> list[str]:
    """
        Tìm kiếm ngữ nghĩa trong Qdrant bằng vector embedding của câu hỏi.

        Args:
            qdrant: Client kết nối Qdrant đang mở.
            genai_client: Client Gemini API để tạo embedding cho câu hỏi.
            query: Câu hỏi truy vấn của người dùng.
            limit: Số lượng chunk tối đa trả về.
            doc_type: Lọc theo loại văn bản (vd: "Luật", "Nghị định"), None nếu tìm tất cả.
        Returns:
            Danh sách chunk_id (list[str]) sắp xếp theo độ tương đồng cosine giảm dần.
    """
    
    
    # TODO 1: Gọi genai_client.models.embed_content(...) với:
    #         - model=EMBED_MODEL, contents=query
    #         - config=types.EmbedContentConfig(task_type="RETRIEVAL_QUERY", output_dimensionality=VECTOR_SIZE)
    #         -> query_vector = list(result.embeddings[0].values)
    result = genai_client.models.embed_content(
        model = EMBED_MODEL, contents=query, 
        config=types.EmbedContentConfig(task_type="RETRIEVAL_QUERY", output_dimensionality=VECTOR_SIZE)
    )
    query_vector = list(result.embeddings[0].values)
    # TODO 2: Nếu doc_type khác None -> tạo query_filter bằng models.Filter(must=[models.FieldCondition(key="doc_type", match=models.MatchValue(value=doc_type))])
    #         Ngược lại query_filter = None
    query_filter = None
    if doc_type:
        query_filter = models.Filter(must=[models.FieldCondition(key="doc_type", match=models.MatchValue(value=doc_type))])
    # TODO 3: Gọi qdrant.query_points(collection_name=COLLECTION_NAME, query=query_vector, query_filter=query_filter, limit=limit, with_payload=False)
    res = qdrant.query_points(collection_name=COLLECTION_NAME, query=query_vector, query_filter=query_filter, limit=limit, with_payload=False)
    # TODO 4: return [str(p.id) for p in res.points]
    return [str(p.id) for p in res.points]
    


def reciprocal_rank_fusion(rank_lists: list[list[str]], k: int = 60) -> list[tuple[str, float]]:
    """
        Gộp nhiều bảng xếp hạng (keyword + vector) thành 1 thứ hạng chung bằng thuật toán RRF.

        Args:
            rank_lists: Danh sách các list chunk_id đã xếp hạng từ từng nguồn tìm kiếm.
            k: Hằng số làm mượt thứ hạng (mặc định 60).
        Returns:
            Danh sách tuple (chunk_id, rrf_score) sắp xếp theo điểm RRF giảm dần.
    """
    # TODO 1: Khởi tạo dict rỗng `scores: dict[str, float] = {}`
    scores:dict[str, float] = {}
    # TODO 2: Duyệt từng `rank_list` trong `rank_lists`:
    #         Duyệt `rank, chunk_id` bằng `enumerate(rank_list, start=1)`
    #         Cộng dồn: scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
    for rank_list in rank_lists:
        for rank, chunk_id in enumerate(rank_list, start = 1):
            scores[chunk_id] = scores.get(chunk_id, 0) + 1.0 /(k+ rank)
    # TODO 3: return sorted(scores.items(), key=lambda item: item[1], reverse=True)
    return sorted(scores.items(), key=lambda item: item[1], reverse= True)
    


def hydrate_parent_articles(conn: psycopg.Connection, rrf_results: list[tuple[str, float]], top_articles: int = 5) -> list[dict]:
    """
        Kéo nguyên văn Điều luật cha từ PostgreSQL dựa trên các chunk_id trúng từ RRF.

        Args:
            conn: Kết nối PostgreSQL đang mở.
            rrf_results: Danh sách (chunk_id, rrf_score) đã xếp hạng từ RRF.
            top_articles: Số lượng Điều cha tối đa trả về.
        Returns:
            Danh sách dict mỗi Điều cha (gồm full_text, metadata văn bản, rrf_score và matched_citations).
    """
    # TODO 1: Nếu rrf_results rỗng -> return []
    if not rrf_results: return []
    # TODO 2: Lấy tối đa 30 chunk_id đầu: chunk_ids = [cid for cid, _ in rrf_results[:30]]
    chunk_ids = [cid for cid,_ in rrf_results[:30]]
    # TODO 3: Query SQL JOIN chunks c -> articles a -> documents d WHERE c.id = ANY(%s::uuid[])
    #         Lấy các cột: c.id AS chunk_id, c.citation_label, a.id AS article_id, a.chapter_title,
    #         a.article_number, a.article_title, a.full_text, d.doc_number, d.title AS doc_title, d.source_url
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT c.id AS chunk_id, c.citation_label, a.id AS article_id, a.chapter_title,
                   a.article_number, a.article_title, a.full_text, d.doc_number, d.title AS doc_title, d.source_url
            FROM chunks c
            JOIN articles a ON a.id = c.article_id
            JOIN documents d ON d.id = c.document_id
            WHERE c.id = ANY(%s::uuid[])
            """,
            (chunk_ids,),
        )
        rows = cur.fetchall()
    # TODO 4: Đưa rows vào dict `row_by_chunk = {str(r["chunk_id"]): r for r in rows}` (để tra nhanh & giữ thứ tự RRF)
    row_by_chunk = {str(r["chunk_id"]): r  for r in rows}
    # TODO 5: Khởi tạo `grouped: dict[str, dict] = {}`, duyệt `for cid, score in rrf_results[:30]:`
    #         - Nếu cid không có trong row_by_chunk -> continue
    #         - Lấy article_id = str(row["article_id"])
    #         - Nếu article_id chưa có trong grouped -> tạo dict mới với rrf_score=score, matched_citations=[citation_label]
    #         - Nếu đã có -> append citation_label vào matched_citations (nếu chưa trùng), không lặp full_text
    grouped ={}
    for cid, score in rrf_results[:30]:
        row = row_by_chunk.get(cid)
        if not row:
            continue
        article_id = str(row["article_id"])
        if article_id not in grouped:
            grouped[article_id] = {
                "article_id": article_id, "doc_number": row["doc_number"], "doc_title": row["doc_title"],
                "chapter_title": row["chapter_title"], "article_number": row["article_number"],
                "article_title": row["article_title"], "full_text": row["full_text"],
                "source_url": row["source_url"], "rrf_score": score,
                "matched_citations": [row["citation_label"]],
            }
        elif row["citation_label"] not in grouped[article_id]["matched_citations"]:
            grouped[article_id]["matched_citations"].append(row["citation_label"])

    # TODO 6: return list(grouped.values())[:top_articles]
    return list(grouped.values())[:top_articles]
    


def hybrid_search(query: str, top_articles: int = 5, mode: str = "hybrid", doc_type: str | None = None, candidate_limit: int = 20) -> list[dict]:
    """
        Hàm điều phối tìm kiếm tổng hợp (hỗ trợ keyword, vector, hoặc hybrid + RRF) và trả về Điều cha.

        Args:
            query: Câu hỏi truy vấn của người dùng.
            top_articles: Số lượng Điều cha tối đa trả về.
            mode: Chế độ tìm kiếm ("keyword", "vector", hoặc "hybrid").
            doc_type: Lọc theo loại văn bản (vd: "Luật", "Nghị định"), None nếu tìm tất cả.
            candidate_limit: Số lượng chunk ứng viên lấy ở mỗi nhánh trước khi gộp RRF.
        Returns:
            Danh sách dict các Điều cha liên quan nhất theo thứ tự ưu tiên.
    """
    # TODO 1: Kiểm tra mode hợp lệ thuộc {"keyword", "vector", "hybrid"} (không hợp lệ -> raise ValueError)
    if mode not in  {"keyword", "vector", "hybrid"}:
        raise ValueError((f"mode không hợp lệ: {mode!r} (chỉ nhận 'keyword', 'vector', 'hybrid')"))
    # TODO 2: Khởi tạo `rank_lists: list[list[str]] = []`
    rank_lists: list[list[str]] = []
    # TODO 3: Mở kết nối PostgreSQL (`with psycopg.connect(get_database_url()) as conn:`):
    #         - Nếu mode in ("keyword", "hybrid"): gọi search_keyword_pg(...) và append vào rank_lists
    #         - Nếu mode in ("vector", "hybrid"): tạo QdrantClient + genai.Client (từ .env),
    #           gọi search_vector_qdrant(...) và append vào rank_lists
    #         - Gọi rrf_results = reciprocal_rank_fusion(rank_lists)
    #         - return hydrate_parent_articles(conn, rrf_results, top_articles=top_articles)
    with psycopg.connect(get_database_url()) as conn:
        if mode in ("keyword", "hybrid"):
            rank_lists.append(search_keyword_pg(conn, query, limit=candidate_limit, doc_type=doc_type))

        if mode in ("vector", "hybrid"):
            api_key = os.getenv("GEMINI_API_KEY", "").strip()
            if not api_key or api_key == "your_gemini_api_key_here":
                raise RuntimeError("Chưa điền GEMINI_API_KEY thật trong file .env.")
            qdrant = get_qdrant_client()
            genai_client = genai.Client(api_key=api_key)
            rank_lists.append(search_vector_qdrant(qdrant, genai_client, query, limit=candidate_limit, doc_type=doc_type))

        rrf_results = reciprocal_rank_fusion(rank_lists)
        return hydrate_parent_articles(conn, rrf_results, top_articles=top_articles)
    


if __name__ == "__main__":
    test_query = "dữ liệu cá nhân nhạy cảm là gì?"
    print("tsquery:", build_or_tsquery(test_query))

    # with psycopg.connect(get_database_url()) as conn:
    #     ids = search_keyword_pg(conn, test_query, limit=5)
    #     print(f"Tìm thấy {len(ids)} chunks:")
    #     with conn.cursor(row_factory=dict_row) as cur:
    #         cur.execute("SELECT id, citation_label FROM chunks WHERE id = ANY(%s::uuid[])", (ids,))
    #         label_map = {str(r["id"]): r["citation_label"] for r in cur.fetchall()}
    #     for rank, cid in enumerate(ids, start=1):
    #         print(f"  #{rank} | {label_map.get(cid)} ({cid[:8]}...)")
    articles = hybrid_search(test_query, top_articles=5, mode="keyword") 
    for rank, art in enumerate(articles, start=1):
        print(f"#{rank} | {art['doc_number']} - {art['article_number']}. {art['article_title']} (rrf={art['rrf_score']:.4f})")
        print(f"    Trúng tại: {art['matched_citations']}")
