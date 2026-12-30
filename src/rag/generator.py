import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
load_dotenv(PROJECT_ROOT / ".env")

GEN_MODEL = os.getenv("GEMINI_GEN_MODEL", "gemini-3.5-flash-lite")

SYSTEM_PROMPT = """Bạn là trợ lý tra cứu pháp luật Việt Nam.
Nhiệm vụ: Trả lời chính xác, súc tích câu hỏi của người dùng dựa trên NGỮ CẢNH được cung cấp.
Quy tắc bắt buộc:
1. Chỉ sử dụng thông tin trong NGỮ CẢNH bên dưới, KHÔNG sử dụng kiến thức bên ngoài và KHÔNG suy diễn.
2. Mọi nhận định phải kèm trích dẫn rõ [Số hiệu - Điều X, Khoản Y] theo đúng tài liệu.
3. Nếu ngữ cảnh không đủ căn cứ để trả lời, hãy nói rõ: "Không đủ căn cứ pháp lý trong kho văn bản hiện có để trả lời."

Định dạng trả lời:
Câu trả lời:
  [Trả lời chính xác, ngắn gọn, có trích dẫn điều khoản cụ thể]
Căn cứ:
  - [Số hiệu - Điều X, Khoản Y: tóm tắt ngắn nội dung liên quan]
"""


def format_context(articles: list[dict]) -> str:
    """
        Chuyển danh sách Điều luật cha thành chuỗi ngữ cảnh có đánh số để gửi vào prompt Gemini.

        Args:
            articles: Danh sách dict Điều cha trả về từ hybrid_search().
        Returns:
            Chuỗi ngữ cảnh ngăn cách bằng '---'; trả về "" nếu danh sách rỗng.
    """
    blocks: list[str] = []
    for idx, art in enumerate(articles, start=1):
        citations = ", ".join(art.get("matched_citations", []))
        block = (
            f"[{idx}] {art['doc_number']} - {art['doc_title']} | "
            f"{art['article_number']}. {art['article_title']}\n"
            f"Nguồn trích dẫn khớp: {citations}\n"
            f"Nội dung:\n{art['full_text']}"
        )
        blocks.append(block)
    return "\n\n---\n\n".join(blocks)


def generate_answer(query: str, articles: list[dict], genai_client: genai.Client) -> dict:
    """
        Gọi Gemini sinh câu trả lời kèm trích dẫn dựa trên các Điều luật cha đã truy xuất.

        Args:
            query: Câu hỏi gốc của người dùng.
            articles: Danh sách Điều cha trả về từ hybrid_search().
            genai_client: Client Google GenAI đã khởi tạo sẵn.
        Returns:
            Dict gồm "answer" (str) và "sources" (list[dict] metadata trích dẫn).
    """
    if not articles:
        return {
            "answer": "Không tìm thấy căn cứ trong kho tài liệu nên không đủ thông tin để trả lời.",
            "sources": [],
        }

    prompt = f"NGỮ CẢNH:\n{format_context(articles)}\n\nCÂU HỎI:\n{query}"
    response = genai_client.models.generate_content(
        model=GEN_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(system_instruction=SYSTEM_PROMPT, temperature=0.1),
    )

    sources = [
        {"doc_number": a["doc_number"], "article_number": a["article_number"],
         "article_title": a["article_title"], "matched_citations": a.get("matched_citations", []),
         "source_url": a.get("source_url", "")}
        for a in articles
    ]
    return {"answer": response.text or "", "sources": sources}


if __name__ == "__main__":
    from src.rag.retriever import hybrid_search

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        raise SystemExit("Chưa điền GEMINI_API_KEY thật trong file .env.")

    query = "Dữ liệu cá nhân nhạy cảm là gì?"
    articles = hybrid_search(query, top_articles=5, mode="keyword")
    print(f"Đã truy xuất {len(articles)} Điều luật.")
    print("\n=== TEST format_context (Điều đầu tiên) ===\n" + format_context(articles[:1])[:400] + "\n...")

    client = genai.Client(api_key=api_key)
    res = generate_answer(query, articles, client)
    print("\n=== CÂU TRẢ LỜI ===\n" + res["answer"])
    print("\n=== SOURCES ===")
    for s in res["sources"]:
        print(f"- {s['doc_number']} | {s['article_number']}: {s['matched_citations']}")
