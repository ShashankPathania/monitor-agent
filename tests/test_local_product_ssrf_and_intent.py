"""Regression tests for local 127.0.0.1:9000 SSRF rules, 2% threshold persistence, and dual price+availability intent."""

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from api.auth.service import create_access_token
from api.deps import get_db
from api.main import app
from config import settings
from core.entities.comparison import compare_extraction_results, evaluate_threshold
from core.entities.extractors import ProductPriceExtractor
from core.entities.intent import resolve_monitoring_intent
from db.base import Base
from db.models import User
from src.modules.local_scraper import LocalDevScraper, is_local_dev_target

_PROMPT = (
    "Monitor the price and availability of DemoTech Wireless Headphones on the following website: "
    "http://127.0.0.1:9000/demo-product.html. Track the price in USD and product availability. "
    "The product SKU is DT-WH-001. Alert whenever the price changes by 2% or more in either direction, "
    "or whenever availability changes. Ignore unrelated webpage changes."
)


def test_local_dev_ssrf_allows_configured_127_0_0_1_9000_and_blocks_all_unapproved_targets(monkeypatch):
    monkeypatch.setattr(settings, "ENV", "development", raising=False)
    monkeypatch.setattr(settings, "ALLOW_LOCAL_DEV_MONITORING", True, raising=False)
    monkeypatch.setattr(
        settings,
        "LOCAL_DEV_MONITOR_ORIGINS",
        ["http://localhost:9000", "http://127.0.0.1:9000", "http://test-site:9000"],
        raising=False,
    )

    assert is_local_dev_target("http://127.0.0.1:9000/demo-product.html") is True
    assert is_local_dev_target("http://localhost:9000/demo-product.html") is True
    assert is_local_dev_target("http://test-site:9000/demo-product.html") is True

    # Unapproved ports and private/metadata destinations must remain rejected
    scraper = LocalDevScraper()
    for blocked in (
        "http://127.0.0.1:8080/demo-product.html",
        "http://localhost:8000/health",
        "http://test-site:8000/demo-product.html",
        "http://192.168.1.10/admin",
        "http://10.0.0.1/",
        "http://172.16.0.5/",
        "http://169.254.169.254/latest/meta-data/",
    ):
        assert is_local_dev_target(blocked) is False
        res = scraper.scrape(blocked)
        assert res.success is False
        assert "prohibited_destination" in (res.error or "")


def test_production_rejects_local_dev_origins(monkeypatch):
    monkeypatch.setattr(settings, "ENV", "production", raising=False)
    monkeypatch.setattr(settings, "ALLOW_LOCAL_DEV_MONITORING", True, raising=False)
    monkeypatch.setattr(
        settings,
        "LOCAL_DEV_MONITOR_ORIGINS",
        ["http://localhost:9000", "http://127.0.0.1:9000"],
        raising=False,
    )
    assert is_local_dev_target("http://127.0.0.1:9000/demo-product.html") is False
    assert is_local_dev_target("http://localhost:9000/demo-product.html") is False
    res = LocalDevScraper().scrape("http://127.0.0.1:9000/demo-product.html")
    assert res.success is False
    assert "prohibited_destination" in (res.error or "")


def test_product_intent_tracks_both_price_and_availability_and_2_percent_threshold():
    intent = resolve_monitoring_intent(_PROMPT, "http://127.0.0.1:9000/demo-product.html")
    assert intent.entity_type == "product"
    assert intent.metric_name == "price"
    assert intent.metric_type == "numeric"
    assert intent.currency == "USD"
    assert intent.threshold == 2.0
    assert intent.track_availability is True

    extractor = ProductPriceExtractor()
    url = "http://127.0.0.1:9000/demo-product.html"
    html_base = '<html><body><script type="application/ld+json">{"@type":"Product","name":"DemoTech Wireless Headphones","offers":{"@type":"Offer","price":"199.99","priceCurrency":"USD","availability":"https://schema.org/InStock"}}</script></body></html>'
    html_oos = '<html><body><script type="application/ld+json">{"@type":"Product","name":"DemoTech Wireless Headphones","offers":{"@type":"Offer","price":"199.99","priceCurrency":"USD","availability":"https://schema.org/OutOfStock"}}</script></body></html>'

    e_base = extractor.extract(html=html_base, markdown="", intent=intent, source_url=url)
    e_oos = extractor.extract(html=html_oos, markdown="", intent=intent, source_url=url)

    # Price unchanged (0%), but availability changed InStock -> OutOfStock => threshold triggers!
    comp = compare_extraction_results(e_base, e_oos, intent)
    assert comp.percent_change == 0.0
    assert comp.previous_availability == "in_stock"
    assert comp.current_availability == "out_of_stock"
    assert comp.availability_changed is True
    assert evaluate_threshold(intent, comp, change_score=0.0, threshold=2.0) is True


def test_create_site_api_persists_inferred_2_percent_threshold_and_ecommerce_category(tmp_path, monkeypatch):
    db_file = tmp_path / "api_intent.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    TestingSession = sessionmaker(bind=engine)

    def _override_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    seed_db = TestingSession()
    user = User(email="demo@example.com", hashed_password="x", is_active=True)
    seed_db.add(user)
    seed_db.commit()
    user_id = user.id
    seed_db.close()

    monkeypatch.setattr("api.routers.monitor.run_monitor_for_site", lambda site, db: {"success": True})
    app.dependency_overrides[get_db] = _override_db
    try:
        token = create_access_token({"sub": str(user_id), "role": "user"})
        client = TestClient(app)
        resp = client.post(
            "/api/monitor/sites",
            json={"instruction": _PROMPT, "threshold": 0, "use_case": "general"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["threshold"] == 2.0
        assert data["use_case"] == "ecommerce_pricing"

        hist = client.get(
            f"/api/monitor/sites/{data['id']}/history",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert hist.status_code == 200
        hdata = hist.json()
        assert hdata["site"]["threshold"] == 2.0
        assert hdata["site"]["use_case"] == "ecommerce_pricing"
        assert hdata["site"]["monitoring_intent"]["track_availability"] is True
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
