from unittest.mock import MagicMock
from apscheduler.schedulers.background import BackgroundScheduler
import pytest
from sqlalchemy.orm import sessionmaker

from db.base import Base, create_database_engine
from db.models import MonitorSite, User
from src import scheduler as legacy_scheduler
from src import scheduler_db


@pytest.fixture()
def db_session(tmp_path):
    db_file = tmp_path / "test_scheduler_dedup.db"
    engine = create_database_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _create_user_and_sites(session):
    user = User(email="sched@example.com", hashed_password="pw", role="user", is_active=True)
    session.add(user)
    session.commit()
    session.refresh(user)

    s1 = MonitorSite(user_id=user.id, instruction="Active site", url="https://a.example.com", active=True, schedule_cron="0 */6 * * *")
    s2 = MonitorSite(user_id=user.id, instruction="Will deactivate", url="https://b.example.com", active=True, schedule_cron="0 */6 * * *")
    s3 = MonitorSite(user_id=user.id, instruction="Already inactive", url="https://c.example.com", active=False, schedule_cron="0 */6 * * *")
    session.add_all([s1, s2, s3])
    session.commit()
    session.refresh(s1)
    session.refresh(s2)
    session.refresh(s3)
    return user, s1, s2, s3


def test_load_jobs_prunes_inactive_and_deleted_and_avoids_duplicates(db_session):
    _, s1, s2, s3 = _create_user_and_sites(db_session)
    sched = BackgroundScheduler(timezone="UTC")
    # Register an unrelated job that must NOT be pruned
    sched.add_job(lambda: None, "interval", seconds=60, id="reload_jobs")

    scheduler_db.load_jobs(sched, db=db_session)
    job_ids = {j.id for j in sched.get_jobs()}
    assert f"site_{s1.id}" in job_ids
    assert f"site_{s2.id}" in job_ids
    assert f"site_{s3.id}" not in job_ids
    assert "reload_jobs" in job_ids

    # 1. Deactivate s2 and reload -> stale inactive job must be removed
    s2.active = False
    db_session.commit()
    scheduler_db.load_jobs(sched, db=db_session)
    job_ids_inactive = [j.id for j in sched.get_jobs()]
    assert f"site_{s2.id}" not in job_ids_inactive
    assert f"site_{s1.id}" in job_ids_inactive
    assert "reload_jobs" in job_ids_inactive

    # 2. Delete s2 row from DB + add fake stale job site_9999 -> both must be removed
    deleted_id = s2.id
    db_session.delete(s2)
    db_session.commit()
    sched.add_job(lambda: None, "interval", seconds=60, id="site_9999")
    scheduler_db.load_jobs(sched, db=db_session)

    job_ids_after = [j.id for j in sched.get_jobs()]
    assert len(job_ids_after) == len(set(job_ids_after))
    assert f"site_{s1.id}" in job_ids_after
    assert f"site_{deleted_id}" not in job_ids_after
    assert "site_9999" not in job_ids_after
    assert "reload_jobs" in job_ids_after

    # 3. Repeated load_jobs does not duplicate jobs
    scheduler_db.load_jobs(sched, db=db_session)
    assert len(sched.get_jobs()) == len(job_ids_after)


def test_check_site_skips_inactive_and_missing_site(db_session, monkeypatch):
    _, _, _, s_inactive = _create_user_and_sites(db_session)
    mock_run = MagicMock()
    monkeypatch.setattr(scheduler_db, "run_monitor_for_site", mock_run)

    scheduler_db.check_site(s_inactive.id, db=db_session)
    scheduler_db.check_site(999999, db=db_session)
    mock_run.assert_not_called()


def test_retry_worker_not_registered_by_default_in_scheduler_db(db_session, monkeypatch):
    monkeypatch.delenv("ENABLE_STANDALONE_ACTION_RETRIES", raising=False)
    sched_default = scheduler_db.build_scheduler(
        scheduler=BackgroundScheduler(timezone="UTC"),
        db=db_session,
    )
    ids_default = {j.id for j in sched_default.get_jobs()}
    assert "reload_jobs" in ids_default
    assert "action_retries" not in ids_default

    monkeypatch.setenv("ENABLE_STANDALONE_ACTION_RETRIES", "true")
    sched_opt_in = scheduler_db.build_scheduler(
        scheduler=BackgroundScheduler(timezone="UTC"),
        db=db_session,
    )
    ids_opt_in = {j.id for j in sched_opt_in.get_jobs()}
    assert "action_retries" in ids_opt_in


def test_legacy_yaml_scheduler_requires_explicit_opt_in(monkeypatch):
    monkeypatch.delenv("ALLOW_LEGACY_YAML_SCHEDULER", raising=False)
    with pytest.raises(RuntimeError, match="ALLOW_LEGACY_YAML_SCHEDULER"):
        legacy_scheduler.main()


def test_fastapi_lifespan_owns_retry_worker_and_shuts_down(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import api.main as api_main
    from core import scheduler_lease

    engine = create_database_engine(f"sqlite:///{tmp_path / 'lifespan_test.db'}")
    Base.metadata.create_all(bind=engine)
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(api_main, "init_db", lambda: Base.metadata.create_all(bind=engine))
    monkeypatch.setattr(scheduler_lease, "SessionLocal", TestSession)
    monkeypatch.setenv("ENABLE_EMBEDDED_WORKERS", "true")

    try:
        with TestClient(api_main.app):
            sched = api_main.app.state.retry_scheduler
            assert sched is not None
            assert sched.running is True
            assert api_main.app.state.scheduler_lease_owner is not None
            job_ids = {j.id for j in sched.get_jobs()}
            assert {
                "action_retries",
                "workflow_waits",
                "workflow_pending",
                "embedded_workers_lease_renew",
            } <= job_ids
        assert api_main.app.state.retry_scheduler.running is False
    finally:
        engine.dispose()


def test_fastapi_lifespan_skips_embedded_workers_when_disabled(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import api.main as api_main
    from core import scheduler_lease

    engine = create_database_engine(f"sqlite:///{tmp_path / 'lifespan_disabled.db'}")
    Base.metadata.create_all(bind=engine)
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(api_main, "init_db", lambda: Base.metadata.create_all(bind=engine))
    monkeypatch.setattr(scheduler_lease, "SessionLocal", TestSession)
    monkeypatch.setenv("ENABLE_EMBEDDED_WORKERS", "false")

    try:
        with TestClient(api_main.app):
            assert api_main.app.state.retry_scheduler is None
            assert api_main.app.state.scheduler_lease_owner is None
    finally:
        engine.dispose()


def test_standby_recovers_expired_lease_and_processes_manual_and_site_change_runs(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    import time
    from fastapi.testclient import TestClient
    import api.main as api_main
    from core import scheduler_lease
    from core.workflow import runner as wf_runner
    from db.models import (
        SchedulerLease,
        WorkflowDefinition as WorkflowDefModel,
        WorkflowRun,
        WorkflowRunStatus,
        WorkflowVersion,
    )

    engine = create_database_engine(f"sqlite:///{tmp_path / 'standby_recover.db'}")
    Base.metadata.create_all(bind=engine)
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    db = TestSession()
    try:
        user = User(email="standby@example.com", hashed_password="pw", role="user", is_active=True)
        db.add(user)
        db.commit()
        db.refresh(user)

        site = MonitorSite(user_id=user.id, instruction="Monitor test", url="https://example.com", active=True)
        db.add(site)
        db.commit()
        db.refresh(site)

        wf_ok = WorkflowDefModel(user_id=user.id, site_id=site.id, name="OK WF", enabled=True)
        db.add(wf_ok)
        db.commit()
        ver_ok = WorkflowVersion(
            workflow_id=wf_ok.id,
            version_number=1,
            is_published=True,
            definition_json={
                "schema_version": "1.0",
                "name": "OK WF",
                "trigger": {"type": "site_change", "site_id": site.id},
                "nodes": [{"id": "x", "type": "transform", "mappings": {"url": "site.url"}}],
                "edges": [],
            },
        )
        db.add(ver_ok)
        db.commit()
        wf_ok.current_version_id = ver_ok.id
        db.commit()

        wf_fail = WorkflowDefModel(user_id=user.id, site_id=site.id, name="Fail WF", enabled=True)
        db.add(wf_fail)
        db.commit()
        ver_fail = WorkflowVersion(
            workflow_id=wf_fail.id,
            version_number=1,
            is_published=True,
            definition_json={
                "schema_version": "1.0",
                "name": "Fail WF",
                "trigger": {"type": "manual"},
                "nodes": [
                    {
                        "id": "bad_action",
                        "type": "action",
                        "handler": "webhook",
                        "payload_template": {"url": "{{missing.variable}}"},
                    }
                ],
                "edges": [],
            },
        )
        db.add(ver_fail)
        db.commit()
        wf_fail.current_version_id = ver_fail.id
        db.commit()

        manual_run = WorkflowRun(
            run_id="wfr-standby-manual",
            workflow_id=wf_ok.id,
            workflow_version_id=ver_ok.id,
            user_id=user.id,
            trigger_type="manual",
            status=WorkflowRunStatus.PENDING.value,
            context_json={"site": {"id": site.id, "url": site.url}},
        )
        site_run = WorkflowRun(
            run_id="wfr-standby-site-change",
            workflow_id=wf_ok.id,
            workflow_version_id=ver_ok.id,
            user_id=user.id,
            trigger_type="site_change",
            status=WorkflowRunStatus.PENDING.value,
            context_json={"site": {"id": site.id, "url": site.url}},
        )
        fail_run = WorkflowRun(
            run_id="wfr-standby-fail",
            workflow_id=wf_fail.id,
            workflow_version_id=ver_fail.id,
            user_id=user.id,
            trigger_type="manual",
            status=WorkflowRunStatus.PENDING.value,
            context_json={},
        )
        # Seed a still-valid lease from an abruptly killed prior process
        now = datetime.utcnow()
        db.add_all(
            [
                manual_run,
                site_run,
                fail_run,
                SchedulerLease(
                    lease_name="embedded_workers",
                    owner_token="prior-crashed-owner",
                    expires_at=now + timedelta(seconds=30),
                    updated_at=now,
                ),
            ]
        )
        db.commit()
    finally:
        db.close()

    monkeypatch.setattr(api_main, "init_db", lambda: Base.metadata.create_all(bind=engine))
    monkeypatch.setattr(scheduler_lease, "SessionLocal", TestSession)
    monkeypatch.setattr(wf_runner, "SessionLocal", TestSession)
    monkeypatch.setattr(api_main, "EMBEDDED_LEASE_RETRY_SECONDS", 0.05)
    monkeypatch.setenv("ENABLE_EMBEDDED_WORKERS", "true")

    try:
        with TestClient(api_main.app):
            # Initially blocked by prior unexpired lease
            assert api_main.app.state.retry_scheduler is None

            # Simulate prior lease expiring -> standby loop must acquire lease and start scheduler
            expire_db = TestSession()
            try:
                lease = (
                    expire_db.query(SchedulerLease)
                    .filter(SchedulerLease.lease_name == "embedded_workers")
                    .one()
                )
                lease.expires_at = datetime.utcnow() - timedelta(seconds=1)
                expire_db.commit()
            finally:
                expire_db.close()

            deadline = time.time() + 3.0
            while api_main.app.state.retry_scheduler is None and time.time() < deadline:
                time.sleep(0.05)

            assert api_main.app.state.retry_scheduler is not None
            assert api_main.app.state.scheduler_lease_owner is not None
            job = api_main.app.state.retry_scheduler.get_job("workflow_pending")
            assert job is not None

            # Trigger the registered workflow_pending job function
            processed = job.func()
            assert processed == 3

        verify_db = TestSession()
        try:
            m = verify_db.query(WorkflowRun).filter(WorkflowRun.run_id == "wfr-standby-manual").one()
            s = verify_db.query(WorkflowRun).filter(WorkflowRun.run_id == "wfr-standby-site-change").one()
            f = verify_db.query(WorkflowRun).filter(WorkflowRun.run_id == "wfr-standby-fail").one()
            assert m.status == WorkflowRunStatus.COMPLETED.value
            assert m.started_at is not None
            assert s.status == WorkflowRunStatus.COMPLETED.value
            assert s.started_at is not None
            assert f.status == WorkflowRunStatus.FAILED.value
            assert "Unresolved template variable" in (f.error_message or "")
        finally:
            verify_db.close()
    finally:
        engine.dispose()


def test_scheduler_lease_prevents_duplicate_embedded_schedulers(db_session, tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from fastapi.testclient import TestClient
    import api.main as api_main
    from core import scheduler_lease
    from db.models import SchedulerLease

    # Lease behavior unit checks on isolated DB
    now = datetime.utcnow()
    assert (
        scheduler_lease.acquire_scheduler_lease(
            "embedded_workers", "worker-1", lease_seconds=60, now=now, db=db_session
        )
        is True
    )
    assert (
        scheduler_lease.acquire_scheduler_lease(
            "embedded_workers", "worker-2", lease_seconds=60, now=now, db=db_session
        )
        is False
    )
    assert (
        scheduler_lease.renew_scheduler_lease(
            "embedded_workers", "worker-1", lease_seconds=60, now=now + timedelta(seconds=10), db=db_session
        )
        is True
    )
    assert (
        scheduler_lease.release_scheduler_lease(
            "embedded_workers", "worker-2", db=db_session
        )
        is False
    )
    assert (
        scheduler_lease.release_scheduler_lease(
            "embedded_workers", "worker-1", db=db_session
        )
        is True
    )
    # Expired lease takeover
    db_session.add(
        SchedulerLease(
            lease_name="embedded_workers",
            owner_token="crashed-worker",
            expires_at=now - timedelta(seconds=5),
            updated_at=now - timedelta(seconds=65),
        )
    )
    db_session.commit()
    assert (
        scheduler_lease.acquire_scheduler_lease(
            "embedded_workers", "worker-3", lease_seconds=60, now=now, db=db_session
        )
        is True
    )

    # Lifespan skips BackgroundScheduler if another worker holds the lease
    engine = create_database_engine(f"sqlite:///{tmp_path / 'lifespan_blocked.db'}")
    Base.metadata.create_all(bind=engine)
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(api_main, "init_db", lambda: Base.metadata.create_all(bind=engine))
    monkeypatch.setattr(scheduler_lease, "SessionLocal", TestSession)
    monkeypatch.setenv("ENABLE_EMBEDDED_WORKERS", "true")
    monkeypatch.setattr(api_main, "acquire_scheduler_lease", lambda *a, **kw: False)
    try:
        with TestClient(api_main.app):
            assert api_main.app.state.retry_scheduler is None
            assert api_main.app.state.scheduler_lease_owner is None
    finally:
        engine.dispose()


def test_standby_recovers_expired_lease_and_processes_manual_and_site_change_runs(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    import time
    from fastapi.testclient import TestClient
    import api.main as api_main
    from core import scheduler_lease
    from core.workflow import runner as wf_runner
    from db.models import (
        SchedulerLease,
        WorkflowDefinition as WorkflowDefModel,
        WorkflowRun,
        WorkflowRunStatus,
        WorkflowVersion,
    )

    engine = create_database_engine(f"sqlite:///{tmp_path / 'standby_recover.db'}")
    Base.metadata.create_all(bind=engine)
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    db = TestSession()
    try:
        user = User(email="standby@example.com", hashed_password="pw", role="user", is_active=True)
        db.add(user)
        db.commit()
        db.refresh(user)

        site = MonitorSite(user_id=user.id, instruction="Monitor test", url="https://example.com", active=True)
        db.add(site)
        db.commit()
        db.refresh(site)

        wf_ok = WorkflowDefModel(user_id=user.id, site_id=site.id, name="OK WF", enabled=True)
        db.add(wf_ok)
        db.commit()
        ver_ok = WorkflowVersion(
            workflow_id=wf_ok.id,
            version_number=1,
            is_published=True,
            definition_json={
                "schema_version": "1.0",
                "name": "OK WF",
                "trigger": {"type": "site_change", "site_id": site.id},
                "nodes": [{"id": "x", "type": "transform", "mappings": {"url": "site.url"}}],
                "edges": [],
            },
        )
        db.add(ver_ok)
        db.commit()
        wf_ok.current_version_id = ver_ok.id
        db.commit()

        wf_fail = WorkflowDefModel(user_id=user.id, site_id=site.id, name="Fail WF", enabled=True)
        db.add(wf_fail)
        db.commit()
        ver_fail = WorkflowVersion(
            workflow_id=wf_fail.id,
            version_number=1,
            is_published=True,
            definition_json={
                "schema_version": "1.0",
                "name": "Fail WF",
                "trigger": {"type": "manual"},
                "nodes": [
                    {
                        "id": "bad_action",
                        "type": "action",
                        "handler": "webhook",
                        "payload_template": {"url": "{{missing.variable}}"},
                    }
                ],
                "edges": [],
            },
        )
        db.add(ver_fail)
        db.commit()
        wf_fail.current_version_id = ver_fail.id
        db.commit()

        manual_run = WorkflowRun(
            run_id="wfr-standby-manual",
            workflow_id=wf_ok.id,
            workflow_version_id=ver_ok.id,
            user_id=user.id,
            trigger_type="manual",
            status=WorkflowRunStatus.PENDING.value,
            context_json={"site": {"id": site.id, "url": site.url}},
        )
        site_run = WorkflowRun(
            run_id="wfr-standby-site-change",
            workflow_id=wf_ok.id,
            workflow_version_id=ver_ok.id,
            user_id=user.id,
            trigger_type="site_change",
            status=WorkflowRunStatus.PENDING.value,
            context_json={"site": {"id": site.id, "url": site.url}},
        )
        fail_run = WorkflowRun(
            run_id="wfr-standby-fail",
            workflow_id=wf_fail.id,
            workflow_version_id=ver_fail.id,
            user_id=user.id,
            trigger_type="manual",
            status=WorkflowRunStatus.PENDING.value,
            context_json={},
        )
        # Seed a still-valid lease from an abruptly killed prior process
        now = datetime.utcnow()
        db.add_all(
            [
                manual_run,
                site_run,
                fail_run,
                SchedulerLease(
                    lease_name="embedded_workers",
                    owner_token="prior-crashed-owner",
                    expires_at=now + timedelta(seconds=30),
                    updated_at=now,
                ),
            ]
        )
        db.commit()
    finally:
        db.close()

    monkeypatch.setattr(api_main, "init_db", lambda: Base.metadata.create_all(bind=engine))
    monkeypatch.setattr(scheduler_lease, "SessionLocal", TestSession)
    monkeypatch.setattr(wf_runner, "SessionLocal", TestSession)
    monkeypatch.setattr(api_main, "EMBEDDED_LEASE_RETRY_SECONDS", 0.05)
    monkeypatch.setenv("ENABLE_EMBEDDED_WORKERS", "true")

    try:
        with TestClient(api_main.app):
            # Initially blocked by prior unexpired lease
            assert api_main.app.state.retry_scheduler is None

            # Simulate prior lease expiring -> standby loop must acquire lease and start scheduler
            expire_db = TestSession()
            try:
                lease = (
                    expire_db.query(SchedulerLease)
                    .filter(SchedulerLease.lease_name == "embedded_workers")
                    .one()
                )
                lease.expires_at = datetime.utcnow() - timedelta(seconds=1)
                expire_db.commit()
            finally:
                expire_db.close()

            deadline = time.time() + 3.0
            while api_main.app.state.retry_scheduler is None and time.time() < deadline:
                time.sleep(0.05)

            assert api_main.app.state.retry_scheduler is not None
            assert api_main.app.state.scheduler_lease_owner is not None
            job = api_main.app.state.retry_scheduler.get_job("workflow_pending")
            assert job is not None

            # Trigger the registered workflow_pending job function
            processed = job.func()
            assert processed == 3

        verify_db = TestSession()
        try:
            m = verify_db.query(WorkflowRun).filter(WorkflowRun.run_id == "wfr-standby-manual").one()
            s = verify_db.query(WorkflowRun).filter(WorkflowRun.run_id == "wfr-standby-site-change").one()
            f = verify_db.query(WorkflowRun).filter(WorkflowRun.run_id == "wfr-standby-fail").one()
            assert m.status == WorkflowRunStatus.COMPLETED.value
            assert m.started_at is not None
            assert s.status == WorkflowRunStatus.COMPLETED.value
            assert s.started_at is not None
            assert f.status == WorkflowRunStatus.FAILED.value
            assert "Unresolved template variable" in (f.error_message or "")
        finally:
            verify_db.close()
    finally:
        engine.dispose()
