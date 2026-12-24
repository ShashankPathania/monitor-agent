"""Focused tests for the devtest demo-product.html fixture and state script."""

from pathlib import Path

from core.entities.comparison import compare_extraction_results, evaluate_threshold
from core.entities.extractors import ProductPriceExtractor
from core.entities.intent import resolve_monitoring_intent
from scripts.demo_product import (
    read_demo_product_state,
    render_demo_product_html,
    write_demo_product,
)


def test_committed_demo_product_html_initial_state():
    path = Path(__file__).resolve().parent.parent / "demo-product.html"
    assert path.exists()
    state = read_demo_product_state(path)
    assert state["name"] == "DemoTech Wireless Headphones"
    assert state["sku"] == "DT-WH-001"
    assert state["price"] in {"199.99", "189.99"}
    assert state["currency"] == "USD"
    assert state["availability"] in {"InStock", "OutOfStock"}

    html = path.read_text(encoding="utf-8")
    price_intent = resolve_monitoring_intent("Monitor product price", "http://test-site:9000/demo-product.html")
    res = ProductPriceExtractor().extract(
        html=html, markdown="", intent=price_intent, source_url="http://test-site:9000/demo-product.html"
    )
    assert res.status == "success"
    assert res.entity_name == "DemoTech Wireless Headphones"
    assert res.numeric_value == float(state["price"])
    assert res.currency == "USD"
    assert res.extraction_method == "json_ld"


def test_demo_product_price_drop_and_out_of_stock_comparison(tmp_path):
    demo_file = tmp_path / "demo-product.html"
    write_demo_product(price="199.99", availability="InStock", path=demo_file)
    html_initial = demo_file.read_text(encoding="utf-8")

    write_demo_product(price="189.99", availability="OutOfStock", path=demo_file)
    html_updated = demo_file.read_text(encoding="utf-8")

    extractor = ProductPriceExtractor()
    url = "http://test-site:9000/demo-product.html"

    price_intent = resolve_monitoring_intent("Monitor product price", url)
    p1 = extractor.extract(html=html_initial, markdown="", intent=price_intent, source_url=url)
    p2 = extractor.extract(html=html_updated, markdown="", intent=price_intent, source_url=url)
    comp_price = compare_extraction_results(p1, p2, price_intent)
    assert comp_price.extraction_status == "success"
    assert comp_price.previous_value == 199.99
    assert comp_price.current_value == 189.99
    assert comp_price.direction == "decrease"
    assert round(comp_price.percent_change, 2) == -5.00
    assert evaluate_threshold(price_intent, comp_price, change_score=0.0, threshold=2.0) is True

    avail_intent = resolve_monitoring_intent("Monitor product availability", url)
    a1 = extractor.extract(html=html_initial, markdown="", intent=avail_intent, source_url=url)
    a2 = extractor.extract(html=html_updated, markdown="", intent=avail_intent, source_url=url)
    comp_avail = compare_extraction_results(a1, a2, avail_intent)
    assert comp_avail.extraction_status == "success"
    assert comp_avail.previous_value == "in_stock"
    assert comp_avail.current_value == "out_of_stock"
    assert comp_avail.has_entity_change is True
    assert evaluate_threshold(avail_intent, comp_avail, change_score=0.0, threshold=0.0) is True


def test_render_demo_product_html_contains_visible_sku():
    html = render_demo_product_html(price="189.99", availability="InStock")
    assert "DemoTech Wireless Headphones" in html
    assert "DT-WH-001" in html
    assert "$189.99 USD" in html
    assert "In stock" in html
