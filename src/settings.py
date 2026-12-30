from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field


@dataclass
class LegalDocumentSeed:
    doc_number: str # "45/2019/QH14"
    slug: str # Ten file
    title: str
    doc_type: str # luat, nghi dinh, thong tu
    status: str # activate, amended, expired
    url: str

    
@dataclass 
class LegalChunk:
    clause_number: str
    citation_label: str
    chunk_text: str
    token_count: int

@dataclass
class LegalArticle:
    chapter_title: str
    section_title: str
    article_number: str
    article_title: str
    full_text: str
    order_index: int
    chunks: list[LegalChunk] = field(default_factory=list)


class AskRequest(BaseModel):
    query: str = Field(..., min_length=3, max_length=500, description="Câu hỏi pháp luật cần tra cứu")
    mode: Literal["keyword", "vector", "hybrid"] = Field("hybrid", description="Chế độ tìm kiếm")
    top_articles: int = Field(5, ge=1, le=10, description="Số Điều luật cha tối đa đưa vào ngữ cảnh")
    doc_type: str | None = Field(None, description="Lọc loại văn bản (vd: 'Luật', 'Nghị định')")


class SourceItem(BaseModel):
    doc_number: str
    article_number: str
    article_title: str
    matched_citations: list[str]
    source_url: str


class AskResponse(BaseModel):
    answer: str
    mode: str
    latency_ms: int
    sources: list[SourceItem]


class HealthResponse(BaseModel):
    status: str
    postgres: str
    qdrant: str
    qdrant_points: int