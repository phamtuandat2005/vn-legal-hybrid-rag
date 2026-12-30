from unittest.mock import MagicMock

from src.rag.generator import format_context, generate_answer

SAMPLE_ARTICLES = [
    {
        "doc_number": "91/2025/QH15",
        "doc_title": "Luật Bảo vệ dữ liệu cá nhân",
        "article_number": "Điều 2",
        "article_title": "Giải thích từ ngữ",
        "full_text": "Điều 2. Giải thích từ ngữ\n3. Dữ liệu cá nhân nhạy cảm là dữ liệu gắn liền với quyền riêng tư.",
        "matched_citations": ["91/2025/QH15 - Điều 2, Khoản 3"],
        "source_url": "https://congbao.chinhphu.vn/example-91",
    },
    {
        "doc_number": "356/2025/NĐ-CP",
        "doc_title": "Nghị định hướng dẫn Luật Bảo vệ dữ liệu cá nhân",
        "article_number": "Điều 4",
        "article_title": "Danh mục dữ liệu cá nhân nhạy cảm",
        "full_text": "Điều 4. Danh mục dữ liệu cá nhân nhạy cảm\n1. Dữ liệu về sức khỏe...",
        "matched_citations": ["356/2025/NĐ-CP - Điều 4, Khoản 1", "356/2025/NĐ-CP - Điều 4, Khoản 2"],
        "source_url": "https://congbao.chinhphu.vn/example-356",
    },
]


def test_format_context_empty() -> None:
    assert format_context([]) == ""


def test_format_context_multiple_articles() -> None:
    result = format_context(SAMPLE_ARTICLES)
    assert "[1] 91/2025/QH15 - Luật Bảo vệ dữ liệu cá nhân | Điều 2. Giải thích từ ngữ" in result
    assert "[2] 356/2025/NĐ-CP - Nghị định hướng dẫn Luật Bảo vệ dữ liệu cá nhân | Điều 4." in result
    assert "356/2025/NĐ-CP - Điều 4, Khoản 1, 356/2025/NĐ-CP - Điều 4, Khoản 2" in result
    assert "\n\n---\n\n" in result


def test_generate_answer_empty_articles_skips_llm() -> None:
    mock_client = MagicMock()
    result = generate_answer("Câu hỏi bất kỳ?", [], mock_client)
    assert result["sources"] == []
    assert "không đủ thông tin" in result["answer"].lower()
    mock_client.models.generate_content.assert_not_called()


def test_generate_answer_calls_llm_and_returns_sources() -> None:
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = MagicMock(text="Câu trả lời mẫu [91/2025/QH15 - Điều 2, Khoản 3]")

    result = generate_answer("Dữ liệu cá nhân nhạy cảm là gì?", SAMPLE_ARTICLES, mock_client)

    assert result["answer"] == "Câu trả lời mẫu [91/2025/QH15 - Điều 2, Khoản 3]"
    assert len(result["sources"]) == 2
    assert result["sources"][0]["doc_number"] == "91/2025/QH15"
    assert result["sources"][0]["article_number"] == "Điều 2"
    call_kwargs = mock_client.models.generate_content.call_args.kwargs
    assert "Dữ liệu cá nhân nhạy cảm là gì?" in call_kwargs["contents"]
    assert call_kwargs["config"].temperature == 0.1
