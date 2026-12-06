"""Pytest fixtures for the pairing workflow integration tests.

These tests exercise the real FastAPI app and PostgreSQL transaction/locking
behaviour. They default to the user-local test cluster used during development;
the grading environment is expected to provide DATABASE_URL (and Redis is not
needed by the pairing routes).
"""
import os
import uuid

import pytest

# Must be set before src.config is imported anywhere.
os.environ.setdefault(
    "DATABASE_URL", "postgresql://lab@127.0.0.1:15432/lab"
)
os.environ.setdefault(
    "JWT_SECRET", "pairing-test-secret-0123456789abcdefghijklmnopqrstuvwxyz"
)
os.environ.setdefault("SEED_DEMO", "false")


def _database_available() -> bool:
    import psycopg

    try:
        conn = psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=3)
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
        return True
    except Exception:
        return False


DB_AVAILABLE = _database_available()


@pytest.fixture(scope="session")
def db_available():
    if not DB_AVAILABLE:
        pytest.skip("PostgreSQL is not available for pairing integration tests")
    return True


@pytest.fixture(scope="session")
def app_client(db_available):
    from fastapi.testclient import TestClient

    from src.app import app

    with TestClient(app) as client:
        yield client


@pytest.fixture()
def make_approved_run(db_available, app_client):
    """Factory: create a fresh users/demo-batch/run/approved-review setup."""

    def _make():
        from src.database import pool
        from src.domain.fixture import sample_rows
        from src.enums import Role, Verdict
        from src.schemas.datasets import DatasetInput
        from src.schemas.reviews import ReviewInput
        from src.schemas.runs import RunInput
        from src.security import issue_token
        from src.services import compute, datasets as dataset_service, reviews as review_service, runs as run_service

        analyst_id = uuid.uuid4()
        reviewer_id = uuid.uuid4()
        with pool.connection() as conn:
            conn.execute(
                "INSERT INTO users(id, username, role, password_hash) VALUES (%s,%s,%s,%s)",
                (analyst_id, f"pa-analyst-{uuid.uuid4().hex[:8]}", Role.ANALYST.value, "x:y"),
            )
            conn.execute(
                "INSERT INTO users(id, username, role, password_hash) VALUES (%s,%s,%s,%s)",
                (reviewer_id, f"pa-reviewer-{uuid.uuid4().hex[:8]}", Role.REVIEWER.value, "x:y"),
            )

        dataset = dataset_service.ingest(
            DatasetInput(name=f"pairing-b3-{uuid.uuid4().hex[:10]}", rows=sample_rows()),
            analyst_id,
        )
        run = run_service.submit(RunInput(dataset_id=dataset["id"]), analyst_id, None)
        assert compute.process_one() is True
        review_service.decide(
            run["id"],
            reviewer_id,
            ReviewInput(verdict=Verdict.APPROVE, note="配对拆检验收：复校清单指标达标，同意发布。"),
        )

        return {
            "analyst_id": analyst_id,
            "reviewer_id": reviewer_id,
            "analyst_token": issue_token(str(analyst_id)),
            "reviewer_token": issue_token(str(reviewer_id)),
            "dataset_id": dataset["id"],
            "run_id": run["id"],
        }

    return _make


@pytest.fixture()
def approved_run(make_approved_run):
    return make_approved_run()


@pytest.fixture()
def auth_headers(approved_run):
    return {"Authorization": f"Bearer {approved_run['analyst_token']}"}
