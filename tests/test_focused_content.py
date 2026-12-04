from src.modules.focused_content import focus_content


def test_stock_focus_ignores_history_column_labels_and_navigation():
    markdown = (
        "Apple Inc. stock price\n"
        "Open\n"
        "High\n"
        "Low\n"
        "Close\n"
        "Current price 255.40 USD\n"
        "[005930.KS](https://finance.yahoo.com/quote/005930.KS/)"
    )

    focused = focus_content(markdown, ["stock price"], "stock_price")

    assert "Current price 255.40 USD" in focused
    assert "\nOpen\n" not in f"\n{focused}\n"
    assert "005930.KS" not in focused
