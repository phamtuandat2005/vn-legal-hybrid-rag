from dataclasses import dataclass, field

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