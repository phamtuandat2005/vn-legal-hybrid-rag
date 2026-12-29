
import html as html_lib
import re
import sys
import time
import hashlib
import json
import logging
import httpx
import pymupdf
from dataclasses import asdict
from urllib.parse import urljoin, urlparse
from datetime import datetime, timezone

from pathlib import Path
from bs4 import BeautifulSoup

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.settings import LegalDocumentSeed


logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
logger = logging.getLogger(__name__)

RAW_DIR = PROJECT_ROOT / "data" / "raw"
RAW_DIR.mkdir(parents=True, exist_ok=True)

RE_ARTICLE_MARKER = re.compile(r"(?m)^Điều\s+\d+[a-z]?\.", re.IGNORECASE)
RE_PDF_URL = re.compile(r"https?://[^\s\"'<>]+\.pdf(?:\?[^\s\"'<>]*)?", re.IGNORECASE)
PREFERRED_PDF_HOSTS = ("congbaocdn.chinhphu.vn", "xdcs.cdnchinhphu.vn")
SKIP_PDF_SUBSTRINGS = ("/api/download/stream",)

SEED_DOCUMENTS = [
    LegalDocumentSeed(
        doc_number="91/2025/QH15",
        slug="luat-bao-ve-du-lieu-ca-nhan-2025",
        title="Luật Bảo vệ dữ liệu cá nhân",
        doc_type="Luật",
        status="active",
        url="https://congbao.chinhphu.vn/van-ban/luat-so-91-2025-qh15-45578/57730.htm",
    ),
    LegalDocumentSeed(
        doc_number="356/2025/NĐ-CP",
        slug="nghi-dinh-356-2025-huong-dan-bvdlcn",
        title="Nghị định quy định chi tiết Luật Bảo vệ dữ liệu cá nhân",
        doc_type="Nghị định",
        status="active",
        url="https://congbao.chinhphu.vn/van-ban/nghi-dinh-so-356-2025-nd-cp-468371.htm",
    ),
    LegalDocumentSeed(
        doc_number="116/2025/QH15",
        slug="luat-an-ninh-mang-2025",
        title="Luật An ninh mạng",
        doc_type="Luật",
        status="active",
        url="https://congbao.chinhphu.vn/van-ban/luat-so-116-2025-qh15-468678.htm",
    ),
]

CONTENT_SELECTORS_BY_DOMAIN = {
    "vbpl.vn": ["#toanvancontent", ".fulltext", "article", "main"],
    "vanban.chinhphu.vn": [".detail-content", "#divContent", ".content-detail", "main"],
}

def fetch_html_with_retry(client: httpx.Client, url: str, max_retries: int = 3, backoff_seconds: float = 2.0) -> str:
    """Tải HTML kèm cơ chế thử lại khi gặp lỗi mạng hoặc máy chủ bận."""
    for attempt in range(max_retries):
        try:
            response = client.get(url)
            response.raise_for_status()
            response.encoding = response.charset_encoding or "utf-8"
            return response.text
        except httpx.HTTPError as exc:
            logger.warning("Lần thử %d/%d thất bại cho %s: %s", attempt + 1, max_retries, url, exc)
            if attempt == max_retries - 1:
                raise
            time.sleep(backoff_seconds * (attempt + 1))
    raise RuntimeError(f"Không thể tải URL: {url}")


def find_pdf_url(html: str, page_url: str) -> str | None:
    """Tìm URL file PDF toàn văn trực tiếp (bỏ qua endpoint download/stream hay bị 503)."""
    soup = BeautifulSoup(html, "lxml")

    def is_valid_pdf_url(candidate: str) -> bool:
        low = candidate.lower()
        return ".pdf" in low and not any(skip in low for skip in SKIP_PDF_SUBSTRINGS)

    # Ưu tiên tab Công báo đang active (data-href)
    active_item = soup.select_one("a.itemtep.active[data-href]")
    if active_item:
        candidate = urljoin(page_url, html_lib.unescape(str(active_item["data-href"]).strip()))
        if is_valid_pdf_url(candidate):
            return candidate

    candidates: list[str] = []
    for tag in soup.find_all(["a", "iframe", "embed", "source"]):
        for attr in ("data-href", "href", "src"):
            raw_val = tag.get(attr)
            if not raw_val:
                continue
            candidate = urljoin(page_url, html_lib.unescape(str(raw_val).strip()))
            if is_valid_pdf_url(candidate) and candidate not in candidates:
                candidates.append(candidate)

    for match in RE_PDF_URL.findall(html):
        candidate = html_lib.unescape(match.strip())
        if is_valid_pdf_url(candidate) and candidate not in candidates:
            candidates.append(candidate)

    if not candidates:
        return None

    for host in PREFERRED_PDF_HOSTS:
        for candidate in candidates:
            if host in urlparse(candidate).netloc.lower():
                return candidate
    return candidates[0]


def download_file_with_retry(client: httpx.Client, url: str, dest_path: Path, max_retries: int = 3,backoff_seconds: float = 2.0,) -> int:
    """Tải file nhị phân (PDF) dạng streaming kèm retry, trả về số byte đã lưu."""
    tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")
    for attempt in range(max_retries):
        try:
            with client.stream("GET", url) as response:
                response.raise_for_status()
                total_bytes = 0
                with tmp_path.open("wb") as f:
                    for chunk in response.iter_bytes(chunk_size=65536):
                        f.write(chunk)
                        total_bytes += len(chunk)
            header = tmp_path.read_bytes()[:5]
            if header != b"%PDF-":
                tmp_path.unlink(missing_ok=True)
                raise ValueError(f"Nội dung tải từ {url} không phải file PDF hợp lệ (header={header!r})")
            tmp_path.replace(dest_path)
            return total_bytes
        except (httpx.HTTPError, ValueError) as exc:
            tmp_path.unlink(missing_ok=True)
            logger.warning("Tải PDF lần %d/%d thất bại (%s): %s", attempt + 1, max_retries, url, exc)
            if attempt == max_retries - 1:
                raise
            time.sleep(backoff_seconds * (attempt + 1))
    raise RuntimeError(f"Không thể tải file PDF: {url}")


def extract_text_from_pdf(pdf_path: Path) -> tuple[str, int]:
    """Trích xuất text từ file PDF bằng PyMuPDF, trả về (text_sach, so_trang)."""
    pages_text: list[str] = []
    with pymupdf.open(pdf_path) as pdf_doc:
        page_count = len(pdf_doc)
        for page in pdf_doc:
            text = page.get_text("text") or ""
            lines = [line.strip() for line in text.splitlines()]
            clean_lines = [line for line in lines if line]
            if clean_lines:
                pages_text.append("\n".join(clean_lines))
    return "\n".join(pages_text), page_count


def extract_main_text(html: str, url: str) -> str:
    """Lọc bỏ phần tử rác (menu, script, style) và trích xuất phần toàn văn sạch."""
    soup = BeautifulSoup(html, "lxml")
    domain = urlparse(url).netloc.lower()

    # Xóa các thẻ không mang nội dung pháp lý
    for tag in soup(["script", "style", "nav", "header", "footer", "aside", "noscript"]):
        tag.decompose()

    # Ưu tiên tìm đúng khung chứa toàn văn theo từng tên miền
    container = None
    for known_domain, selectors in CONTENT_SELECTORS_BY_DOMAIN.items():
        if known_domain in domain:
            for selector in selectors:
                found = soup.select_one(selector)
                if found and len(found.get_text(strip=True)) > 500:
                    container = found
                    break
            break

    target = container if container is not None else (soup.body or soup)
    lines = [line.strip() for line in target.get_text(separator="\n").splitlines()]
    clean_lines = [line for line in lines if line]
    return "\n".join(clean_lines)


def compute_sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def crawl_all(seeds: list[LegalDocumentSeed], delay_seconds: float = 2.0) -> None:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8",
    }

    with httpx.Client(headers=headers, timeout=60.0, follow_redirects=True) as client:
        for idx, doc in enumerate(seeds):
            logger.info("Đang tải [%s] từ %s", doc.doc_number, doc.url)
            html = fetch_html_with_retry(client, doc.url)
            html_path = RAW_DIR / f"{doc.slug}.html"
            html_path.write_text(html, encoding="utf-8")

            clean_text = extract_main_text(html, doc.url)
            html_article_count = len(RE_ARTICLE_MARKER.findall(clean_text))
            text_source = "html"
            pdf_url: str | None = None
            pdf_path: Path | None = None
            pdf_size_bytes = 0
            pdf_pages = 0
            needs_ocr = False

            # Nếu HTML không chứa nội dung theo "Điều X.", tìm và tải file PDF toàn văn đính kèm
            if html_article_count == 0:
                pdf_url = find_pdf_url(html, doc.url)
                if pdf_url:
                    pdf_path = RAW_DIR / f"{doc.slug}.pdf"
                    logger.info("HTML không có 'Điều X.', đang tải PDF: %s", pdf_url)
                    pdf_size_bytes = download_file_with_retry(client, pdf_url, pdf_path)
                    pdf_text, pdf_pages = extract_text_from_pdf(pdf_path)
                    chars_per_page = len(pdf_text) / max(pdf_pages, 1)

                    if len(pdf_text) >= 200 and chars_per_page >= 50:
                        clean_text = pdf_text
                        text_source = "pdf"
                    else:
                        needs_ocr = True
                        text_source = "pdf_scanned_needs_ocr"
                        clean_text = pdf_text
                        logger.warning(
                            "PDF %s (%d trang, %.2f MB) gần như không có text (%d ký tự, %.1f ký tự/trang) "
                            "-> có thể là bản scan ảnh, cần OCR.",
                            pdf_path.name,
                            pdf_pages,
                            pdf_size_bytes / (1024 * 1024),
                            len(pdf_text),
                            chars_per_page,
                        )
                else:
                    logger.warning("Không tìm thấy 'Điều X.' trong HTML và không có link PDF trực tiếp cho %s", doc.slug)

            article_marker_count = len(RE_ARTICLE_MARKER.findall(clean_text))
            if not needs_ocr and article_marker_count == 0:
                logger.warning(
                    "Không tìm thấy dòng 'Điều X.' nào trong nội dung trích xuất của %s (nguồn=%s, %d ký tự).",
                    doc.slug,
                    text_source,
                    len(clean_text),
                )

            content_hash = compute_sha256(clean_text)
            txt_path = RAW_DIR / f"{doc.slug}.txt"
            meta_path = RAW_DIR / f"{doc.slug}.meta.json"

            txt_path.write_text(clean_text, encoding="utf-8")

            metadata = {
                **asdict(doc),
                "content_hash": content_hash,
                "char_count": len(clean_text),
                "article_marker_count": article_marker_count,
                "text_source": text_source,
                "needs_ocr": needs_ocr,
                "pdf_url": pdf_url,
                "pdf_file": pdf_path.name if pdf_path else None,
                "pdf_size_bytes": pdf_size_bytes or None,
                "pdf_pages": pdf_pages or None,
                "crawled_at": datetime.now(timezone.utc).isoformat(),
                "raw_html_file": html_path.name,
                "clean_text_file": txt_path.name,
            }
            meta_path.write_text(
                json.dumps(metadata, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            logger.info(
                "Đã lưu %s (nguồn=%s, %d trang, %d ký tự, %d dòng Điều, sha256=%s...)",
                doc.slug,
                text_source,
                pdf_pages,
                len(clean_text),
                article_marker_count,
                content_hash[:12],
            )

            if idx < len(seeds) - 1:
                time.sleep(delay_seconds)


if __name__ == "__main__":
    crawl_all(SEED_DOCUMENTS)

