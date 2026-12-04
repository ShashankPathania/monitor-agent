from unittest.mock import MagicMock

from core.agents.reporter import ReporterAgent
from core.agents.events import AnalysisEvent


def test_reporter_generates_summary():
    analysis = AnalysisEvent(
        run_id="r1",
        site_id=1,
        has_change=True,
        change_type="price_drop",
        severity="high",
        semantic_diff_summary="Price dropped from $15 to $10",
    )
    agent = ReporterAgent()
    report = agent.run(analysis)
    assert report.title == "Price drop detected"
    assert "Price dropped" in report.summary
    assert len(report.recommended_actions) > 0


def test_reporter_sends_structured_values_to_llm():
    router = MagicMock()
    router.chat.return_value = MagicMock(content="The price decreased from $20 to $18 (-10%).")
    analysis = AnalysisEvent(
        run_id="r1",
        site_id=1,
        has_change=True,
        change_type="price_drop",
        severity="high",
        semantic_diff_summary="1 tracked value changed",
        structured_changes=[{
            "name": "price",
            "before": "$20",
            "after": "$18",
            "numeric_change": -2,
            "percent_change": -10,
        }],
    )

    report = ReporterAgent(llm_router=router).run(analysis)

    assert report.summary == "The price decreased from $20 to $18 (-10%)."
    prompt = router.chat.call_args.args[0][1]["content"]
    assert "$20 -> $18" in prompt
    assert "markdown" not in prompt.lower()
