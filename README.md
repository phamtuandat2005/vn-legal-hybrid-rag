<div align="center">
  <img src="src/app/static/logo.png" alt="VN Legal AI Logo" width="120" />
  <h1>VN Legal Hybrid RAG</h1>
  <p><strong>Hệ thống tra cứu pháp luật Việt Nam kết hợp Keyword Search (PostgreSQL FTS), Semantic Search (Qdrant Vector) và Reciprocal Rank Fusion (RRF), trả lời có trích dẫn Điều/Khoản bằng Gemini API.</strong></p>

  <p>
    <a href="https://vn-legal-hybrid-rag.onrender.com/"><img src="https://img.shields.io/badge/Live%20Demo-Render-46E3B7?logo=render&logoColor=000000" alt="Live Demo" /></a>
    <a href="https://vn-legal-hybrid-rag.onrender.com/docs"><img src="https://img.shields.io/badge/API%20Docs-Swagger-85EA2D?logo=swagger&logoColor=000000" alt="Swagger Docs" /></a>
    <img src="https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white" alt="Python 3.13" />
    <img src="https://img.shields.io/badge/FastAPI-0.170+-009688?logo=fastapi&logoColor=white" alt="FastAPI" />
    <img src="https://img.shields.io/badge/PostgreSQL-16%20%2F%20Supabase-336791?logo=postgresql&logoColor=white" alt="PostgreSQL" />
    <img src="https://img.shields.io/badge/Qdrant-Vector%20DB-DC244C" alt="Qdrant" />
    <img src="https://img.shields.io/badge/Gemini%20API-Embeddings%20%26%20LLM-4285F4?logo=google&logoColor=white" alt="Gemini API" />
    <img src="https://img.shields.io/badge/Docker-Ready-2496ED?logo=docker&logoColor=white" alt="Docker" />
  </p>

  <p>
    <strong><a href="https://vn-legal-hybrid-rag.onrender.com/">Dùng thử Web Chat</a></strong> ·
    <a href="https://vn-legal-hybrid-rag.onrender.com/docs">API Docs (Swagger)</a> ·
    <a href="https://vn-legal-hybrid-rag.onrender.com/health">Health Check</a>
  </p>
</div>

---

## Tính năng nổi bật

- **Tự xây pipeline từ đầu (không phụ thuộc framework hộp đen):** toàn bộ luồng Crawl → Clean → Chunk → Dual-Store Sync → Hybrid Retrieval → RRF → Generation được viết trực tiếp bằng SDK gốc để kiểm soát 100% chất lượng và dễ benchmark.
- **Xử lý dữ liệu pháp luật Việt Nam thực tế:**
  - Tự phát hiện HTML không có toàn văn và tải file PDF ký số trực tiếp từ CDN Công báo/Chính phủ bằng `PyMuPDF` (`data/raw/`).
  - Tự gắn cờ `needs_ocr=True` cho PDF bản scan ảnh (`329/2026/NĐ-CP`, `332/2026/NĐ-CP`).
  - Lọc sạch header/footer/chữ ký số lặp lại (`CÔNG BÁO/Số ...`, `Người ký:`, `Ký bởi:`, số trang theo ngữ cảnh) và dừng parse trước phần Phụ lục/chữ ký cuối.
- **Parent–Child Chunking:** chia nhỏ theo **Khoản/Điểm** (`chunks`) để tìm kiếm chính xác, nhưng luôn kéo nguyên **Điều cha** (`articles.full_text`) làm ngữ cảnh gửi LLM để không mất ngoại lệ hay liên kết giữa các khoản.
- **Kiến trúc Hybrid Multi-Store đồng bộ 2 chiều:**
  - **PostgreSQL / Supabase** làm *source of truth* (`documents`, `articles`, `chunks` + cột `tsvector` đánh `GIN` index).
  - **Qdrant / Qdrant Cloud** lưu vector `768` chiều (`gemini-embedding-001`, `COSINE`) với **UUID khớp 1-1** với `chunks.id`.
  - Hỗ trợ **idempotent ingest** theo `content_hash` (SHA-256) và tự động xóa **vector mồ côi** trên Qdrant khi văn bản thay đổi.
- **Chống bịa đặt (Anti-hallucination):** `SYSTEM_PROMPT` nghiêm ngặt chỉ cho phép trả lời từ ngữ cảnh được truy xuất (`temperature=0.1`), bắt buộc trích dẫn `[Số hiệu - Điều X, Khoản Y]` và từ chối trả lời khi không đủ căn cứ.
- **Giao diện Chat web & API sẵn sàng deploy:** giao diện chat phong cách Claude/ChatGPT (HTML/CSS/JS thuần, không cần build Node.js), chuyển nhanh `Hybrid` / `Vector` / `Keyword`, lưu lịch sử hội thoại, thẻ trích dẫn đóng/mở kèm link văn bản gốc, đóng gói bằng `Dockerfile` (tương thích Render / Railway).

---

## Kiến trúc hệ thống

```mermaid
flowchart LR
    subgraph Offline["Pha nạp dữ liệu (Offline)"]
        A["Công báo / Chính phủ<br/>(HTML & PDF)"] --> B["crawl.py<br/>PyMuPDF + SHA-256"]
        B --> C["processing.py<br/>Lọc rác + Parent-Child"]
        C --> D[("PostgreSQL / Supabase<br/>documents · articles · chunks")]
        D --> E["sync_qdrant.py<br/>gemini-embedding-001 (768d)"]
        E --> F[("Qdrant Cloud<br/>vn_legal_chunks")]
    end

    subgraph Online["Pha truy vấn (Online)"]
        U["User Query"] --> Q1["Postgres FTS<br/>(OR tsquery + ts_rank_cd)"]
        U --> Q2["Qdrant Vector<br/>(Cosine Similarity)"]
        Q1 --> R["RRF Fusion<br/>(k = 60)"]
        Q2 --> R
        R --> H["Hydrate Điều cha<br/>(JOIN articles + documents)"]
        H --> G["Gemini 3.5 Flash-Lite<br/>(Trích dẫn & chống bịa)"]
        G --> O["FastAPI + Chat UI"]
    end
```

---

## Dữ liệu hiện có trong kho

| Văn bản | Tên | Số Điều | Số Chunks | Token (min / avg / max) | Trạng thái |
|---|---|---:|---:|---|---|
| `91/2025/QH15` | Luật Bảo vệ dữ liệu cá nhân | 39 | 183 | 24 / 99 / 436 | Đã nạp |
| `356/2025/NĐ-CP` | Nghị định hướng dẫn Luật Bảo vệ dữ liệu cá nhân | 42 | 230 | 19 / 103 / 399 | Đã nạp |
| `116/2025/QH15` | Luật An ninh mạng | 45 | 249 | 22 / 118 / 452 | Đã nạp |
| `329/2026/NĐ-CP` | Nghị định về lực lượng bảo vệ an ninh mạng | — | — | — | PDF scan (`needs_ocr`) |
| `332/2026/NĐ-CP` | Nghị định kinh doanh sản phẩm, dịch vụ ANM | — | — | — | PDF scan (`needs_ocr`) |

**Tổng đã sẵn sàng:** `3` văn bản · **`126` Điều luật sạch** · **`662` Chunks** (trung bình ~100–120 tokens/chunk).

---

## Quan sát thực tế: Keyword vs Vector vs Hybrid

Thử nghiệm với câu hỏi **`"Dữ liệu cá nhân nhạy cảm là gì?"`** (`top_articles=5`):

| Chế độ | Top 1 | Đánh giá |
|---|---|---|
| **Keyword** (`OR` + `ts_rank_cd`) | `356/2025/NĐ-CP - Điều 19` *(hồ sơ đánh giá tác động)* | Bỏ sót cả `356/2025 Điều 4` lẫn `91/2025 Điều 2` do cụm `"dữ liệu cá nhân"` xuất hiện quá dày |
| **Vector** (`gemini-embedding-001`) | `356/2025/NĐ-CP - Điều 4` *(Danh mục dữ liệu nhạy cảm)* | Bắt trúng `#1` (`356/2025 Điều 4`) và `#2` (`91/2025 Điều 2`) |
| **Hybrid** (RRF `k=60`) | `356/2025/NĐ-CP - Điều 42` (`rrf=0.0273`) | Đưa được cả 2 Điều đúng vào Top 5 (`#3`, `#5`), nhưng `Điều 42` bị cộng 2 lần do lọt vào cả 2 danh sách ở hạng trung bình |

> **Bài học kỹ thuật:** RRF thuần chỉ dựa vào thứ hạng nên có thể đẩy một Điều trung bình xuất hiện ở cả 2 nhánh lên cao hơn Điều hạng `#1` của 1 nhánh — là lý do bước tiếp theo của dự án sẽ bổ sung **Evaluation Harness** và **Cross-Encoder Reranker**.

---

## Cấu trúc thư mục

```text
vn-legal-hybrid-rag/
├── data/
│   ├── raw/                  # HTML, PDF, TXT thô và *.meta.json
│   └── processed/            # *.parsed.json (nạp DB) và *.md (kiểm tra trực quan)
├── src/
│   ├── settings.py           # Dataclasses & Pydantic schemas dùng chung
│   ├── crawl/
│   │   └── crawl.py          # Crawl HTML/PDF, kiểm tra header %PDF-, SHA-256
│   ├── process/
│   │   └── processing.py     # Lọc nhiễu PDF, cắt Phụ lục, Parent-Child chunking
│   ├── db/
│   │   ├── schema.sql        # Schema PostgreSQL + GIN index cho Full-Text Search
│   │   ├── ingest_pg.py      # Nạp idempotent theo content_hash (transaction per doc)
│   │   └── sync_qdrant.py    # Embedding batch (retry/rate-limit) & sync 2 chiều Qdrant
│   ├── rag/
│   │   ├── retriever.py      # Keyword FTS + Vector Search + RRF + Hydrate Điều cha
│   │   └── generator.py      # Prompt chống bịa + trích dẫn qua Gemini API
│   └── app/
│       ├── main.py           # FastAPI (/health, /ask, lifespan client reuse)
│       └── static/           # Giao diện chat (index.html) & logo (logo.png, logo.svg)
├── tests/
│   └── test_generator.py     # Unit test (pytest) cho format_context & generate_answer
├── Dockerfile                # Image chạy production (uv + Python 3.13-slim)
├── docker-compose.yml        # PostgreSQL 16 + Qdrant cho môi trường local
├── .env.example              # Mẫu biến môi trường (local & cloud)
└── pyproject.toml
```

---

## Hướng dẫn chạy nhanh

### 1. Cài đặt & cấu hình môi trường
```powershell
uv sync
Copy-Item .env.example .env
```
Điền **`GEMINI_API_KEY`** vào `.env`.
- Dùng **Docker local**: giữ nguyên `POSTGRES_*` và `QDRANT_HOST/PORT`.
- Dùng **Cloud (Supabase + Qdrant Cloud)**: bỏ comment và điền `DATABASE_URL`, `QDRANT_URL`, `QDRANT_API_KEY`.

### 2. Bật DB local (bỏ qua nếu dùng Cloud)
```powershell
docker compose up -d
```

### 3. Chạy pipeline dữ liệu
```powershell
uv run python src/crawl/crawl.py           # (tùy chọn) tải lại dữ liệu gốc
uv run python src/process/processing.py    # tách Điều/Khoản -> data/processed/
uv run python src/db/ingest_pg.py          # nạp idempotent vào PostgreSQL / Supabase
uv run python src/db/sync_qdrant.py        # tạo embedding & đồng bộ sang Qdrant
```

### 4. Chạy server Web Chat & API
```powershell
uv run uvicorn src.app.main:app --reload
```
- **Giao diện chat:** http://localhost:8000
- **Swagger UI (API Docs):** http://localhost:8000/docs
- **Health check:** http://localhost:8000/health

### 5. Kiểm thử & Lint
```powershell
uv run pytest -v
uv run ruff check src tests
```

---

## Deploy với Docker (Render / Railway)

Repo đã có sẵn `Dockerfile` và `.dockerignore`:
1. Tạo **Web Service** từ repository GitHub, chọn Runtime **`Docker`**.
2. Khai báo các biến môi trường: `DATABASE_URL`, `QDRANT_URL`, `QDRANT_API_KEY`, `GEMINI_API_KEY`, `GEMINI_GEN_MODEL`.
3. Deploy — container tự đọc `$PORT` và phục vụ cả giao diện chat (`/`) lẫn API (`/ask`, `/health`, `/docs`).

---

## Hướng phát triển tiếp theo

- [ ] **Evaluation Harness (`Recall@K`, `MRR`):** bộ 20+ câu hỏi gán nhãn chuẩn để đo lường định lượng `Keyword` vs `Vector` vs `Hybrid`.
- [ ] **Query Router / SQL Tool Calling:** xử lý chính xác các câu hỏi thống kê/đếm (*"Luật An ninh mạng có bao nhiêu Điều?"*) bằng SQL trực tiếp trên PostgreSQL.
- [ ] **Cross-Encoder Reranker:** thêm `BAAI/bge-reranker-v2-m3` sau bước RRF để cải thiện thứ hạng Top 5.
- [ ] **OCR Pipeline:** trích xuất toàn văn 2 nghị định scan (`329/2026/NĐ-CP`, `332/2026/NĐ-CP`).
- [ ] **Tùy chọn Embedding Local:** hỗ trợ `intfloat/multilingual-e5-base` / `BAAI/bge-m3` để tránh giới hạn rate-limit Free Tier.

---

<p align="center"><em>Dự án học tập & portfolio — kết quả tra cứu chỉ mang tính tham khảo từ kho văn bản đã nạp.</em></p>
