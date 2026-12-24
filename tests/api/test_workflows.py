"""API tests for /api/workflows endpoints."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from api.auth.service import create_access_token, hash_password
from api.deps import get_db
from api.main import app
from db.base import Base
from db.models import User


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    def _override_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    with TestClient(app) as tc:
        yield tc, Session
    app.dependency_overrides.clear()
    engine.dispose()


def _create_user_headers(Session, email: str) -> dict[str, str]:
    db = Session()
    try:
        user = User(email=email, hashed_password=hash_password("pw"))
        db.add(user)
        db.commit()
        db.refresh(user)
        token = create_access_token({"sub": str(user.id)})
        return {"Authorization": f"Bearer {token}"}
    finally:
        db.close()


def _valid_def():
    return {
        "schema_version": "1.0",
        "name": "Test WF",
        "trigger": {"type": "manual"},
        "nodes": [
            {
                "id": "xform",
                "type": "transform",
                "mappings": {"token": "input.token", "val": "input.val"},
            }
        ],
        "edges": [],
    }


def test_workflow_crud_versioning_publish_run_and_inspection(client):
    tc, Session = client
    headers = _create_user_headers(Session, f"wf-{uuid.uuid4()}@example.com")
    other_headers = _create_user_headers(Session, f"other-{uuid.uuid4()}@example.com")

    # Unauthorized
    assert tc.get("/api/workflows").status_code == 401

    # Create workflow
    resp = tc.post(
        "/api/workflows",
        json={"name": "My WF", "description": "desc", "definition": _valid_def()},
        headers=headers,
    )
    assert resp.status_code == 201
    wf_id = resp.json()["id"]

    # List & Get
    assert len(tc.get("/api/workflows", headers=headers).json()) == 1
    assert tc.get(f"/api/workflows/{wf_id}", headers=headers).json()["name"] == "My WF"

    # Cross-tenant isolation
    assert tc.get(f"/api/workflows/{wf_id}", headers=other_headers).status_code == 404
    assert tc.put(f"/api/workflows/{wf_id}", json={"name": "hacked"}, headers=other_headers).status_code == 404
    assert tc.delete(f"/api/workflows/{wf_id}", headers=other_headers).status_code == 404

    # Update metadata
    upd = tc.put(f"/api/workflows/{wf_id}", json={"name": "Renamed", "enabled": False}, headers=headers)
    assert upd.status_code == 200
    assert upd.json()["name"] == "Renamed"
    assert upd.json()["enabled"] is False

    # Re-enable
    tc.put(f"/api/workflows/{wf_id}", json={"enabled": True}, headers=headers)

    # Versions: v1 exists, create invalid v2
    versions = tc.get(f"/api/workflows/{wf_id}/versions", headers=headers).json()
    assert len(versions) == 1
    v1_id = versions[0]["id"]

    bad_def = {"schema_version": "1.0", "name": "Bad", "trigger": {"type": "manual"}, "nodes": [{"id": "a", "type": "bad"}], "edges": []}
    v2 = tc.post(f"/api/workflows/{wf_id}/versions", json={"definition": bad_def}, headers=headers).json()
    assert v2["version_number"] == 2
    assert tc.post(f"/api/workflows/{wf_id}/versions/{v2['id']}/publish", headers=headers).status_code == 422

    # Publish v1
    pub = tc.post(f"/api/workflows/{wf_id}/versions/{v1_id}/publish", headers=headers)
    assert pub.status_code == 200
    assert pub.json()["is_published"] is True

    # Manual run with idempotency_key returns pending immediately
    run1 = tc.post(
        f"/api/workflows/{wf_id}/run",
        json={"initial_context": {"input": {"token": "secret-tok", "val": 99}}, "idempotency_key": "k1"},
        headers=headers,
    )
    assert run1.status_code == 200
    run_id = run1.json()["run_id"]
    assert run1.json()["status"] == "pending"

    # Duplicate idempotency_key returns same run
    run2 = tc.post(
        f"/api/workflows/{wf_id}/run",
        json={"initial_context": {"input": {"token": "secret-tok", "val": 99}}, "idempotency_key": "k1"},
        headers=headers,
    )
    assert run2.json()["run_id"] == run_id

    # Background worker executes pending run
    from core.workflow.runner import process_pending_workflow_runs

    db = Session()
    try:
        assert process_pending_workflow_runs(db) == 1
    finally:
        db.close()

    # Inspect run & nodes (token must be redacted)
    detail = tc.get(f"/api/workflows/runs/{run_id}", headers=headers).json()
    assert detail["status"] == "completed"
    assert detail["nodes"][0]["output_json"]["token"] == "***"
    assert detail["nodes"][0]["output_json"]["val"] == 99

    # Cross-tenant run inspection blocked
    assert tc.get(f"/api/workflows/runs/{run_id}", headers=other_headers).status_code == 404

    # Delete workflow
    assert tc.delete(f"/api/workflows/{wf_id}", headers=headers).status_code == 204
