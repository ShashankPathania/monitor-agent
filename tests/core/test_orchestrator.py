import hashlib
import uuid
from typing import Optional
from unittest.mock import patch, MagicMock, Mock

import pytest
from sqlalchemy.orm import Session

from core.orchestrator import MonitoringOrchestrator
from core.monitoring_runs import MonitoringRunService
from core.agents.events import ActionEvent, AnalysisEvent, ReportEvent, ScoutEvent
from core.visual.diff import VisualDiffEngine
from core.visual.screenshot import StaticScreenshotProvider
from core.visual.storage import ScreenshotStorage
from db.models import MonitorSite, MonitorSnapshot, MonitorChange, MonitoringRun, MonitoringRunStatus, User


def _create_site(db, instruction="Monitor https://example.com", url=None):
    user = User(email=f"{uuid.uuid4().hex}@example.com", hashed_password="test")
    db.add(user)
    db.flush()
    site = MonitorSite(
        user_id=user.id,
        instruction=instruction,
        url=url,
        threshold=1.0,
    )
    db.add(site)
    db.commit()
    db.refresh(site)
    return site


def test_orchestrator_runs_pipeline(db: Session):
    site = _create_site(db, instruction="test", url="https://example.com")

    orch = MonitoringOrchestrator(db)
    with patch.object(orch, "_latest_snapshot", return_value=None), patch.object(
        orch.scout,
        "run",
        return_value=ScoutEvent(
            run_id="r1",
            site_id=1,
            has_change=False,
            url="https://example.com",
            content_markdown="",
            content_hash="abc",
            entities=[],
        ),
    ):
        result = orch.run(site)

    assert result["success"] is True
    assert result["change_detected"] is False


def test_orchestrator_first_run_no_change_detected(db: Session):
    site = _create_site(db)

    with patch("core.orchestrator.LLMRouter") as mock_llm_router, \
         patch("core.orchestrator.parse_instruction") as mock_parse, \
         patch("core.orchestrator.scrape_url") as mock_scrape:
        mock_llm_router.return_value = MagicMock()
        mock_parse.return_value = MagicMock(
            success=True,
            url="https://example.com",
            error=None,
            description="example page",
            elements_to_watch=[],
            focus="",
        )
        mock_scrape.return_value = MagicMock(success=True, markdown="Hello", html="", metadata={}, error=None)
        orch = MonitoringOrchestrator(db)
        result = orch.run(site)

    assert result["success"] is True
    assert result["change_detected"] is False
    assert result["change_score"] == 0.0


def test_orchestrator_identical_content_no_change(db: Session):
    site = _create_site(db, url="https://example.com")
    db.add(
        MonitorSnapshot(
            site_id=site.id,
            content_markdown="Hello",
            content_hash=hashlib.md5(b"Hello").hexdigest(),
            content_length=5,
            status="success",
        )
    )
    db.commit()

    with patch("core.orchestrator.LLMRouter") as mock_llm_router, \
         patch("core.orchestrator.parse_instruction") as mock_parse, \
         patch("core.orchestrator.scrape_url") as mock_scrape:
        mock_llm_router.return_value = MagicMock()
        mock_parse.return_value = MagicMock(
            success=True,
            url="https://example.com",
            error=None,
            description="example page",
            elements_to_watch=[],
            focus="",
        )
        mock_scrape.return_value = MagicMock(success=True, markdown="Hello", html="", metadata={}, error=None)
        orch = MonitoringOrchestrator(db)
        result = orch.run(site)

    assert result["success"] is True
    assert result["change_detected"] is False


def test_orchestrator_scrape_failure_returns_error(db: Session):
    site = _create_site(db)

    with patch("core.orchestrator.LLMRouter") as mock_llm_router, \
         patch("core.orchestrator.parse_instruction") as mock_parse, \
         patch("core.orchestrator.scrape_url") as mock_scrape:
        mock_llm_router.return_value = MagicMock()
        mock_parse.return_value = MagicMock(success=True, url="https://example.com", error=None)
        mock_scrape.return_value = MagicMock(success=False, markdown="", html="", metadata={}, error="Connection failed")
        orch = MonitoringOrchestrator(db)
        result = orch.run(site)

    assert result["success"] is False
    assert "Connection failed" in result["error"]


def test_orchestrator_notifies_on_approval_requests(db, monkeypatch):
    from config import settings
    from db.models import ApprovalRequest

    monkeypatch.setattr(settings, "SECRET_KEY", "approval-snapshot-test-key")
    user = User(email=f"{uuid.uuid4().hex}@example.com", hashed_password="test")
    db.add(user)
    db.flush()
    site = MonitorSite(
        user_id=user.id,
        instruction="test",
        threshold=1.0,
        approval_policy="always",
        actions_enabled=["slack"],
    )
    db.add(site)
    db.commit()
    db.refresh(site)
    orch = MonitoringOrchestrator(db)
    with patch.object(orch.approval_notifier, "notify_pending") as mock_notify:
        orch._save_approval_requests(
            "r1",
            site,
            MagicMock(id=1),
            MagicMock(
                approval_requests=[
                    {"type": "slack", "risk_score": 0.4, "payload": {}, "description": "x"}
                ]
            ),
        )
        orch._notify_pending_approvals(
            site,
            MagicMock(
                run_id="r1",
                approval_requests=[{"type": "slack"}],
            ),
        )
    mock_notify.assert_called_once()
    approval = db.query(ApprovalRequest).one()
    assert approval.proposal_snapshot["handler"] == "slack"
    assert approval.proposal_signature


def test_orchestrator_parse_instruction_failure_returns_error(db: Session):
    site = _create_site(db, instruction="bad instruction")

    with patch("core.orchestrator.LLMRouter") as mock_llm_router, \
         patch("core.orchestrator.parse_instruction") as mock_parse, \
         patch("core.orchestrator.scrape_url") as mock_scrape:
        mock_llm_router.return_value = MagicMock()
        mock_parse.return_value = MagicMock(success=False, url="", error="Could not parse instruction")
        mock_scrape.return_value = MagicMock(success=True, markdown="", html="", metadata={}, error=None)
        orch = MonitoringOrchestrator(db)
        result = orch.run(site)

    assert result["success"] is False
    assert "Could not parse instruction" in result["error"]


class _MemoryStorage(ScreenshotStorage):
    def __init__(self):
        self._data: dict[str, bytes] = {}

    def save_snapshot(self, site_id: int, snapshot_id: int, data: bytes) -> str:
        key = f"site_{site_id}/snap_{snapshot_id}.png"
        self._data[key] = data
        return key

    def load_snapshot(self, site_id: int, snapshot_id: int) -> Optional[bytes]:
        return self._data.get(f"site_{site_id}/snap_{snapshot_id}.png")

    def save_diff(self, site_id: int, change_id: int, data: bytes) -> str:
        key = f"site_{site_id}/diff_{change_id}.png"
        self._data[key] = data
        return key

    def load_diff(self, site_id: int, change_id: int) -> Optional[bytes]:
        return self._data.get(f"site_{site_id}/diff_{change_id}.png")

    def exists(self, relative_path: str) -> bool:
        return relative_path in self._data

    def load(self, relative_path: str) -> Optional[bytes]:
        return self._data.get(relative_path)


def _parsed_instruction():
    return MagicMock(
        success=True,
        url="https://example.com",
        error=None,
        description="example page",
        elements_to_watch=[],
        focus="",
    )


def _scraped_content(markdown: str):
    return MagicMock(
        success=True, markdown=markdown, html="", metadata={}, error=None
    )


@pytest.fixture
def screenshot_site(db: Session):
    user = User(email="screenshot@example.com", hashed_password="x")
    db.add(user)
    db.flush()
    site = MonitorSite(
        user_id=user.id,
        instruction="monitor https://example.com",
        url="https://example.com",
        threshold=1.0,
        screenshot_enabled=True,
    )
    db.add(site)
    db.commit()
    db.refresh(site)
    return site


def test_orchestrator_persists_screenshot_and_diff(db: Session, screenshot_site):
    storage = _MemoryStorage()
    provider = StaticScreenshotProvider(width=20, height=20, color=(0, 0, 0))

    with patch("core.orchestrator.parse_instruction", return_value=_parsed_instruction()), \
         patch("core.orchestrator.scrape_url", return_value=_scraped_content("first")):
        orchestrator = MonitoringOrchestrator(
            db=db,
            screenshot_provider=provider,
            screenshot_storage=storage,
            visual_diff_engine=VisualDiffEngine(),
        )
        result1 = orchestrator.run(screenshot_site)

    assert result1["success"] is True
    assert result1["change_detected"] is False
    assert result1["run_status"] == MonitoringRunStatus.COMPLETED.value
    run1 = db.get(MonitoringRun, result1["run_id"])
    assert run1.status == MonitoringRunStatus.COMPLETED.value
    assert run1.run_metadata["snapshot_id"] is not None

    snapshots = db.query(MonitorSnapshot).filter(MonitorSnapshot.site_id == screenshot_site.id).all()
    assert len(snapshots) == 1
    first_snapshot = snapshots[0]
    assert first_snapshot.screenshot_path is not None
    assert storage.load(first_snapshot.screenshot_path) is not None

    provider2 = StaticScreenshotProvider(width=20, height=20, color=(255, 255, 255))

    with patch("core.orchestrator.parse_instruction", return_value=_parsed_instruction()), \
         patch("core.orchestrator.scrape_url", return_value=_scraped_content("second")):
        orchestrator2 = MonitoringOrchestrator(
            db=db,
            screenshot_provider=provider2,
            screenshot_storage=storage,
            visual_diff_engine=VisualDiffEngine(),
        )
        result2 = orchestrator2.run(screenshot_site)

    assert result2["success"] is True
    assert result2["change_detected"] is True
    assert result2["run_status"] == MonitoringRunStatus.COMPLETED.value
    run2 = db.get(MonitoringRun, result2["run_id"])
    assert run2.status == MonitoringRunStatus.COMPLETED.value
    assert run2.run_metadata["change_id"] is not None

    changes = db.query(MonitorChange).filter(MonitorChange.site_id == screenshot_site.id).all()
    assert len(changes) == 1
    change = changes[0]
    assert change.visual_diff_path is not None
    assert storage.load(change.visual_diff_path) is not None


def test_orchestrator_persists_capture_failure(db: Session, screenshot_site):
    with patch("core.orchestrator.parse_instruction", return_value=_parsed_instruction()), \
         patch(
             "core.orchestrator.scrape_url",
             return_value=MagicMock(
                 success=False,
                 markdown="",
                 html="",
                 metadata={},
                 error="Connection failed",
             ),
         ):
        result = MonitoringOrchestrator(db=db).run(screenshot_site)

    run = db.get(MonitoringRun, result["run_id"])
    assert result["success"] is False
    assert result["run_status"] == MonitoringRunStatus.FAILED.value
    assert run.status == MonitoringRunStatus.FAILED.value
    assert run.failure_details == {
        "stage": "capture",
        "error_type": "CaptureError",
        "retryable": True,
        "resume_status": MonitoringRunStatus.RUNNING.value,
    }


def test_orchestrator_skips_screenshot_when_disabled(db: Session, screenshot_site):
    screenshot_site.screenshot_enabled = False
    db.commit()

    storage = _MemoryStorage()
    provider = StaticScreenshotProvider(width=20, height=20, color=(0, 0, 0))

    with patch("core.orchestrator.parse_instruction", return_value=_parsed_instruction()), \
         patch("core.orchestrator.scrape_url", return_value=_scraped_content("only")):
        orchestrator = MonitoringOrchestrator(
            db=db,
            screenshot_provider=provider,
            screenshot_storage=storage,
        )
        result = orchestrator.run(screenshot_site)

    assert result["success"] is True

    snapshots = db.query(MonitorSnapshot).filter(MonitorSnapshot.site_id == screenshot_site.id).all()
    assert len(snapshots) == 1
    assert snapshots[0].screenshot_path is None


def _changed_orchestrator(db, site, *, add_baseline=True):
    if add_baseline:
        baseline = MonitorSnapshot(
            site_id=site.id,
            content_markdown="old content",
            content_hash=hashlib.md5(b"old content").hexdigest(),
            content_length=len("old content"),
            status="success",
        )
        db.add(baseline)
        db.commit()

    orchestrator = MonitoringOrchestrator(db)
    orchestrator.scout.run = Mock(
        return_value=ScoutEvent(
            run_id="pending",
            site_id=site.id,
            has_change=True,
            url="https://example.com",
            content_markdown="new content",
            content_hash=hashlib.md5(b"new content").hexdigest(),
            entities=[],
        )
    )
    orchestrator.analyst.run = Mock(
        return_value=AnalysisEvent(
            run_id="pending",
            site_id=site.id,
            has_change=True,
            change_score=2.0,
            semantic_diff_summary="Page content changed",
        )
    )
    orchestrator.reporter.run = Mock(
        return_value=ReportEvent(
            run_id="pending",
            site_id=site.id,
            title="Change detected",
            summary="The page changed",
        )
    )
    orchestrator.action_agent.run = Mock(
        return_value=ActionEvent(run_id="pending", site_id=site.id)
    )
    return orchestrator


def test_retry_after_capture_checkpoint_reuses_snapshot(db: Session, monkeypatch):
    site = _create_site(db, url="https://example.com")
    orchestrator = _changed_orchestrator(db, site)
    original_transition = MonitoringRunService.transition
    injected = False

    def fail_after_capture_commit(*args, **kwargs):
        nonlocal injected
        original_transition(*args, **kwargs)
        if (
            not injected
            and args[4] == MonitoringRunStatus.CAPTURE_COMPLETED.value
        ):
            injected = True
            raise RuntimeError("injected post-capture failure")

    monkeypatch.setattr(
        MonitoringRunService,
        "transition",
        staticmethod(fail_after_capture_commit),
    )
    first_result = orchestrator.run(site)

    assert first_result["success"] is False
    assert db.query(MonitorSnapshot).filter_by(site_id=site.id).count() == 2
    run = db.get(MonitoringRun, first_result["run_id"])
    assert run.failure_details["resume_status"] == MonitoringRunStatus.CAPTURE_COMPLETED.value

    monkeypatch.setattr(
        MonitoringRunService, "transition", staticmethod(original_transition)
    )
    retry = _changed_orchestrator(db, site, add_baseline=False)
    retry_result = retry.run(site)

    assert retry_result["success"] is True
    assert retry_result["change_detected"] is True
    assert retry.scout.run.call_count == 0
    assert retry.analyst.run.call_count == 1
    assert db.query(MonitorSnapshot).filter_by(site_id=site.id).count() == 2
    assert db.query(MonitorChange).filter_by(site_id=site.id).count() == 1


def test_retry_after_analysis_checkpoint_reuses_persisted_change(db: Session, monkeypatch):
    site = _create_site(db, url="https://example.com")
    orchestrator = _changed_orchestrator(db, site)
    original_transition = MonitoringRunService.transition
    injected = False

    def fail_after_analysis_commit(*args, **kwargs):
        nonlocal injected
        original_transition(*args, **kwargs)
        if (
            not injected
            and args[4] == MonitoringRunStatus.ANALYSIS_COMPLETED.value
        ):
            injected = True
            raise RuntimeError("injected post-analysis failure")

    monkeypatch.setattr(
        MonitoringRunService,
        "transition",
        staticmethod(fail_after_analysis_commit),
    )
    first_result = orchestrator.run(site)

    assert first_result["success"] is False
    assert db.query(MonitorChange).filter_by(site_id=site.id).count() == 1
    run = db.get(MonitoringRun, first_result["run_id"])
    assert run.failure_details["resume_status"] == MonitoringRunStatus.ANALYSIS_COMPLETED.value

    monkeypatch.setattr(
        MonitoringRunService, "transition", staticmethod(original_transition)
    )
    retry = _changed_orchestrator(db, site, add_baseline=False)
    retry_result = retry.run(site)

    assert retry_result["success"] is True
    assert retry_result["change_detected"] is True
    assert retry.scout.run.call_count == 0
    assert retry.analyst.run.call_count == 0
    assert db.query(MonitorChange).filter_by(site_id=site.id).count() == 1
    assert retry.action_agent.run.call_count == 1


def test_retry_after_analysis_before_change_commit_reuses_capture(db: Session, monkeypatch):
    site = _create_site(db, url="https://example.com")
    orchestrator = _changed_orchestrator(db, site)
    original_save_change = orchestrator._save_change

    def fail_after_staging_change(*args, **kwargs):
        original_save_change(*args, **kwargs)
        raise RuntimeError("injected pre-checkpoint analysis failure")

    monkeypatch.setattr(orchestrator, "_save_change", fail_after_staging_change)
    first_result = orchestrator.run(site)

    assert first_result["success"] is False
    assert db.query(MonitorSnapshot).filter_by(site_id=site.id).count() == 2
    assert db.query(MonitorChange).filter_by(site_id=site.id).count() == 0

    retry = _changed_orchestrator(db, site, add_baseline=False)
    retry_result = retry.run(site)

    assert retry_result["success"] is True
    assert retry_result["change_detected"] is True
    assert retry.scout.run.call_count == 0
    assert retry.analyst.run.call_count == 1
    assert db.query(MonitorChange).filter_by(site_id=site.id).count() == 1


def test_retry_before_action_dispatch_runs_actions_once(db: Session, monkeypatch):
    site = _create_site(db, url="https://example.com")
    orchestrator = _changed_orchestrator(db, site)
    original_dispatch = MonitoringRunService.mark_action_dispatch_started

    def fail_before_dispatch(*args, **kwargs):
        raise RuntimeError("injected pre-dispatch failure")

    monkeypatch.setattr(
        MonitoringRunService,
        "mark_action_dispatch_started",
        staticmethod(fail_before_dispatch),
    )
    first_result = orchestrator.run(site)

    assert first_result["success"] is False
    run = db.get(MonitoringRun, first_result["run_id"])
    assert run.failure_details["resume_status"] == MonitoringRunStatus.ACTIONS_PENDING.value
    assert orchestrator.action_agent.run.call_count == 0

    monkeypatch.setattr(
        MonitoringRunService,
        "mark_action_dispatch_started",
        staticmethod(original_dispatch),
    )
    retry = _changed_orchestrator(db, site, add_baseline=False)
    retry_result = retry.run(site)

    assert retry_result["success"] is True
    assert retry.action_agent.run.call_count == 1
    assert db.query(MonitorChange).filter_by(site_id=site.id).count() == 1


def test_failed_action_dispatch_requires_manual_review_without_replay(db: Session):
    site = _create_site(db, url="https://example.com")
    orchestrator = _changed_orchestrator(db, site)
    orchestrator.action_agent.run.side_effect = RuntimeError(
        "injected ambiguous dispatch failure"
    )

    first_result = orchestrator.run(site)
    assert first_result["success"] is False
    assert orchestrator.action_agent.run.call_count == 1
    run = db.get(MonitoringRun, first_result["run_id"])
    assert run.failure_details["retryable"] is False

    retry = _changed_orchestrator(db, site, add_baseline=False)
    retry_result = retry.run(site)

    assert retry_result["success"] is False
    assert "manual review" in retry_result["error"]
    assert retry.action_agent.run.call_count == 0
