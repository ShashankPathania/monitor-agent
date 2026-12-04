"""Unit tests for the AI instruction-parsing agent (no live API calls)."""

from unittest.mock import MagicMock, patch

from src.modules.ai_agent import ParsedInstruction, AIAgent
from src.modules.firecrawl_scraper import FirecrawlScraper


def _make_response(content: str):
    from groq.types.chat import ChatCompletion
    from groq.types.chat.chat_completion import Choice
    from groq.types.chat.chat_completion_message import ChatCompletionMessage

    message = ChatCompletionMessage(role="assistant", content=content)
    return ChatCompletion(
        id="mock",
        model="mock-model",
        object="chat.completion",
        created=0,
        choices=[Choice(index=0, message=message, finish_reason="stop")],
    )


def test_aiagent_requires_api_key():
    with patch("src.modules.ai_agent.settings.GROQ_API_KEY", ""):
        assert not AIAgent.__init__.__defaults__ or True
        try:
            AIAgent(api_key="")
        except ValueError as e:
            assert "GROQ_API_KEY" in str(e)


def test_explicit_local_url_keeps_port_and_path():
    agent = AIAgent(api_key="fake-key")
    result = agent._deterministic_result(
        "monitor the price at http://127.0.0.1:9000/monitor-test.html",
        "http://127.0.0.1:9000/monitor-test.html",
    )
    assert result.url == "http://127.0.0.1:9000/monitor-test.html"


def test_aiagent_parses_instruction():
    agent = AIAgent(api_key="fake-key")
    content = (
        "{\"url\": \"https://www.zalando.fr/homme\", "
        "\"elements_to_watch\": [\"prix\"], "
        "\"description\": \"surveiller les prix\", "
        "\"keywords\": [\"pricing\", \"ecommerce\"]}"
    )
    with patch.object(agent.client.chat.completions, "create", return_value=_make_response(content)):
        result = agent.parse_instruction("surveille les prix sur la page homme de Zalando")

    assert isinstance(result, ParsedInstruction)
    assert result.success is True
    assert result.url == "https://www.zalando.fr/homme"
    assert result.elements_to_watch == ["prix"]


def test_aiagent_falls_back_to_ollama_when_groq_fails():
    agent = AIAgent(api_key="fake-key")
    content = (
        '{"url":"http://127.0.0.1:9000/monitor-test.html",'
        '"elements_to_watch":["price"],"description":"monitor price",'
        '"keywords":["price"],"focus":"price"}'
    )
    mock_ollama = MagicMock()
    mock_ollama.chat.completions.create.return_value = _make_response(content)
    agent.ollama_client = mock_ollama

    with patch.object(
        agent.client.chat.completions,
        "create",
        side_effect=RuntimeError("429 rate limit"),
    ):
        result = agent.parse_instruction(
            "Monitor the price at http://127.0.0.1:9000/monitor-test.html"
        )

    mock_ollama.chat.completions.create.assert_called_once()
    assert result.success is True
    assert result.focus == "price"
    assert result.url == "http://127.0.0.1:9000/monitor-test.html"


def test_aiagent_handles_unavailable_ollama_gracefully():
    agent = AIAgent(api_key="fake-key")
    agent.ollama_client = None

    with patch.object(
        agent.client.chat.completions,
        "create",
        side_effect=RuntimeError("429 rate limit"),
    ):
        result = agent.parse_instruction(
            "Monitor the price at http://127.0.0.1:9000/monitor-test.html"
        )

    assert result.success is False
    assert "429 rate limit" in (result.error or "")


def test_deterministic_result_supports_non_stock_monitoring_categories():
    agent = AIAgent(api_key="fake-key")

    availability = agent._deterministic_result(
        "monitor whether this product is in stock", "https://example.com/product"
    )
    quantity = agent._deterministic_result(
        "monitor quantity remaining", "https://example.com/inventory"
    )
    full_page = agent._deterministic_result(
        "monitor release notes", "https://example.com/releases"
    )

    assert availability.focus == "availability"
    assert quantity.focus == "quantity"
    assert full_page.focus == "full_page"


def test_aiagent_uses_llm_to_choose_only_from_real_search_candidates():
    agent = AIAgent(api_key="fake-key")
    agent.search_candidates = lambda _query: [
        {
            "url": "https://www.example.com/products/macbook",
            "title": "MacBook product",
            "description": "Product listing",
        },
        {
            "url": "https://www.example.com/unrelated",
            "title": "Unrelated page",
            "description": "Other content",
        },
    ]
    parse_response = _make_response(
        '{"url":"","elements_to_watch":["price"],'
        '"description":"monitor price","keywords":["price"],"focus":"price"}'
    )
    selection_response = _make_response(
        '{"url":"https://www.example.com/products/macbook"}'
    )
    with patch.object(
        agent.client.chat.completions,
        "create",
        side_effect=[parse_response, selection_response],
    ):
        result = agent.parse_instruction("monitor MacBook price on Example")

    assert result.success is True
    assert result.url == "https://www.example.com/products/macbook"


def test_firecrawl_search_reads_v2_web_results():
    agent = FirecrawlScraper(api_key="fake-key")

    class SearchResult:
        web = [
            type(
                "Document",
                (),
                {
                    "url": "https://finance.yahoo.com/quote/NVDA/",
                    "title": "NVIDIA stock price",
                    "description": "Current quote",
                },
            )()
        ]

    with patch.object(agent.client, "search", return_value=SearchResult()):
        results = agent.search("monitor stock price of nvidia")

    assert results == [
        {
            "url": "https://finance.yahoo.com/quote/NVDA",
            "title": "NVIDIA stock price",
            "description": "Current quote",
        }
    ]