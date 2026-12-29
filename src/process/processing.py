import json
import sys
import logging
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.settings import LegalChunk, LegalArticle

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
logger = logging.getLogger(__name__)

RAW_DIR = PROJECT_ROOT / "data" / "raw"
PROCESSED_DIR =PROJECT_ROOT / "data" / "processed"
PROCESSED_DIR.mkdir(parents=True, exist_ok=True)

# Biểu thức chính quy chuẩn cho cấu trúc văn bản quy phạm pháp luật Việt Nam
RE_CHAPTER = re.compile(r"^(Chương\s+[IVXLCDM0-9]+)\b\.?\s*(.*)$", re.IGNORECASE)
RE_SECTION = re.compile(r"^(Mục\s+\d+)\b\.?\s*(.*)$", re.IGNORECASE)
RE_ARTICLE = re.compile(r"^(Điều\s+\d+[a-z]?)\.\s*(.*)$", re.IGNORECASE)
RE_CLAUSE = re.compile(r"^(\d+)\.\s+(.+)$")
RE_POINT = re.compile(r"^([a-zđ])\)\s+(.+)$", re.IGNORECASE)
RE_CONG_BAO = re.compile(r"^CÔNG BÁO\s*/\s*Số\b", re.IGNORECASE)
RE_PAGE_NUM = re.compile(r"^\d+$")
RE_END_OF_BODY = re.compile(r"^(Phụ lục$|TM\.\s*CHÍNH PHỦ\b|Luật này được Quốc hội\b)",re.IGNORECASE,)

NOISE_LINE_PATTERNS = [
    RE_CONG_BAO,
    re.compile(r"^(Người ký|Ký bởi|Email|Cơ quan|Thời gian ký|Ngày ký):", re.IGNORECASE),
]

def normalize_text(text: str) -> str:
    """Chuẩn hóa tiếng Việt về Unicode NFC và dọn khoảng trắng thừa."""
    text = unicodedata.normalize("NFC", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines() if line.strip()]
    result = []
    for index, line in enumerate(lines):
        if is_noise_line(line):
            continue
        prev_is_cb = index > 0 and bool(RE_CONG_BAO.match(lines[index - 1]))
        next_is_cb = index + 1 < len(lines) and bool(RE_CONG_BAO.match(lines[index + 1]))
        if RE_PAGE_NUM.match(line) and (prev_is_cb or next_is_cb):
            continue
        result.append(line)


    return "\n".join(result)

def is_noise_line(line: str)-> bool:
    return any(p.match(line) for p in NOISE_LINE_PATTERNS)


def estimate_tokens(text: str) -> int:
    """Ước lượng nhanh số token cho tiếng Việt (~1.3 token/từ)."""
    return int(len(text.split()) * 1.3)


def split_article_into_chunks(doc_number: str,article_number: str,article_title: str,body_lines: list[str],max_clause_words: int = 350,) -> list[LegalChunk]:
    """Tách nội dung một Điều luật thành các Khoản con (child chunks)."""
    clauses: list[tuple[str, list[str]]] = []
    current_clause_num: str | None = None
    current_lines: list[str] = []

    for line in body_lines:
        match = RE_CLAUSE.match(line)
        if match:
            if current_lines:
                label = f"Khoản {current_clause_num}" if current_clause_num else "Mở đầu"
                clauses.append((label, current_lines))
            current_clause_num = match.group(1)
            current_lines = [line]
        else:
            current_lines.append(line)

    if current_lines:
        label = f"Khoản {current_clause_num}" if current_clause_num else "Toàn điều"
        clauses.append((label, current_lines))

    # Nếu Điều không có chia khoản rõ ràng, gộp toàn bộ thành 1 chunk
    if not clauses:
        full_body = f"{article_number}. {article_title}\n" + "\n".join(body_lines)
        return [
            LegalChunk(
                clause_number ="Toàn điều",
                citation_label=f"{doc_number} - {article_number}",
                chunk_text=full_body.strip(),
                token_count=estimate_tokens(full_body),
            )
        ]

    chunks: list[LegalChunk] = []
    header_prefix = f"[{doc_number} | {article_number}. {article_title}]\n"

    for clause_label, lines in clauses:
        clause_text = "\n".join(lines).strip()
        # Nếu một khoản quá dài (>350 từ), tách nhỏ thêm theo điểm a), b), c)
        if len(clause_text.split()) > max_clause_words:
            lead_in: list[str] = []
            point_blocks: list[tuple[str, list[str]]] = []
            cur_pt: str | None = None
            cur_pt_lines: list[str] = []

            for ln in lines:
                pt_match = RE_POINT.match(ln)
                if pt_match:
                    if cur_pt is not None:
                        point_blocks.append((cur_pt, cur_pt_lines))
                    cur_pt = pt_match.group(1)
                    cur_pt_lines = [ln]
                elif cur_pt is None:
                    lead_in.append(ln)
                else:
                    cur_pt_lines.append(ln)

            if cur_pt is not None:
                point_blocks.append((cur_pt, cur_pt_lines))

            if point_blocks:
                lead_text = "\n".join(lead_in).strip()
                for pt_char, pt_lines in point_blocks:
                    text_block = f"{header_prefix}{lead_text}\n" + "\n".join(pt_lines)
                    chunks.append(
                        LegalChunk(
                            clause_number=f"{clause_label}, điểm {pt_char}",
                            citation_label=f"{doc_number} - {article_number}, {clause_label}, điểm {pt_char}",
                            chunk_text=text_block.strip(),
                            token_count=estimate_tokens(text_block),
                        )
                    )
                continue

        full_chunk = f"{header_prefix}{clause_text}"
        chunks.append(
            LegalChunk(
                clause_number=clause_label,
                citation_label=f"{doc_number} - {article_number}, {clause_label}",
                chunk_text=full_chunk.strip(),
                token_count=estimate_tokens(full_chunk),
            )
        )

    return chunks


def parse_document(raw_text: str, doc_number: str) -> list[LegalArticle]:
    """Bóc tách toàn văn bản thành danh sách các Điều luật và Khoản con."""
    lines = normalize_text(raw_text).splitlines()
    articles: list[LegalArticle] = []

    current_chapter = ""
    current_section = ""
    current_art_num: str | None = None
    current_art_title = ""
    current_body: list[str] = []

    def flush_article() -> None:
        if current_art_num is None:
            return
        full_text = f"{current_art_num}. {current_art_title}\n" + "\n".join(current_body)
        chunks = split_article_into_chunks(
            doc_number=doc_number,
            article_number=current_art_num,
            article_title=current_art_title,
            body_lines=current_body,
        )
        articles.append(
            LegalArticle(
                chapter_title=current_chapter,
                section_title=current_section,
                article_number=current_art_num,
                article_title=current_art_title,
                full_text=full_text.strip(),
                order_index=len(articles) + 1,
                chunks=chunks,
            )
        )

    i = 0
    while i < len(lines):
        line = lines[i]

        if (articles or current_art_num is not None) and RE_END_OF_BODY.match(line):
            flush_article()
            current_art_num = None
            break

        chap_match = RE_CHAPTER.match(line)
        if chap_match:
            flush_article()
            current_art_num = None
            current_body = []
            current_section = ""
            chap_code, chap_name = chap_match.group(1), chap_match.group(2).strip()
            # Nếu tên chương nằm ở dòng ngay dưới (rất hay gặp ở văn bản VN)
            if not chap_name and i + 1 < len(lines) and not RE_ARTICLE.match(lines[i + 1]):
                i += 1
                chap_name = lines[i].strip()
            current_chapter = f"{chap_code}: {chap_name}".strip(": ")
            i += 1
            continue

        sec_match = RE_SECTION.match(line)
        if sec_match:
            flush_article()
            current_art_num = None
            current_body = []
            sec_code, sec_name = sec_match.group(1), sec_match.group(2).strip()
            if not sec_name and i + 1 < len(lines) and not RE_ARTICLE.match(lines[i + 1]):
                i += 1
                sec_name = lines[i].strip()
            current_section = f"{sec_code}: {sec_name}".strip(": ")
            i += 1
            continue

        art_match = RE_ARTICLE.match(line)
        if art_match:
            flush_article()
            current_art_num = art_match.group(1).strip()
            current_art_title = art_match.group(2).strip()
            current_body = []
            i += 1
            continue

        if current_art_num is not None:
            current_body.append(line)
        i += 1

    flush_article()
    return articles


def render_markdown(meta: dict, articles: list[LegalArticle]) -> str:
    """Xuất ra tệp Markdown sạch để kiểm tra trực quan bằng mắt thường."""
    out = [f"# {meta['title']} ({meta['doc_number']})\n"]
    last_chapter, last_section = "", ""
    for art in articles:
        if art.chapter_title and art.chapter_title != last_chapter:
            out.append(f"\n## {art.chapter_title}\n")
            last_chapter = art.chapter_title
        if art.section_title and art.section_title != last_section:
            out.append(f"\n### {art.section_title}\n")
            last_section = art.section_title
        out.append(f"\n#### {art.article_number}. {art.article_title}\n")
        out.append(art.full_text + "\n")
    return "\n".join(out)


def process_all_raw_files() -> None:
    meta_files = sorted(RAW_DIR.glob("*.meta.json"))
    if not meta_files:
        logger.warning("Không tìm thấy tệp *.meta.json nào trong %s", RAW_DIR)
        return

    for meta_path in meta_files:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        txt_path = RAW_DIR / meta["clean_text_file"]
        raw_text = txt_path.read_text(encoding="utf-8")

        articles = parse_document(raw_text, doc_number=meta["doc_number"])
        total_chunks = sum(len(a.chunks) for a in articles)

        # 1. Lưu JSON có cấu trúc sẵn sàng nạp vào PostgreSQL & Qdrant
        parsed_payload = {
            "document": meta,
            "stats": {"article_count": len(articles), "chunk_count": total_chunks},
            "articles": [asdict(a) for a in articles],
        }
        json_out = PROCESSED_DIR / f"{meta['slug']}.parsed.json"
        json_out.write_text(json.dumps(parsed_payload, ensure_ascii=False, indent=2), encoding="utf-8")

        # 2. Lưu Markdown sạch để bạn tự kiểm tra chất lượng bóc tách
        md_out = PROCESSED_DIR / f"{meta['slug']}.md"
        md_out.write_text(render_markdown(meta, articles), encoding="utf-8")

        logger.info(
            "Xong [%s]: tách được %d Điều, %d Chunks -> %s",
            meta["doc_number"],
            len(articles),
            total_chunks,
            json_out.name,
        )


if __name__ == "__main__":
    process_all_raw_files()