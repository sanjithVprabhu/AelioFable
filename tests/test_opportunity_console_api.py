"""The advisory opportunity view is reachable through the real HTTP app."""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("pyarrow")

from fastapi.testclient import TestClient  # noqa: E402

from aelio.app import create_app  # noqa: E402


def test_opportunities_endpoint_is_read_only_and_validates_filters(tmp_path):
    app = create_app(str(tmp_path / "ws"), job_workers=1)
    with TestClient(app) as client:
        response = client.get("/api/v1/opportunities")
        assert response.status_code == 200
        data = response.json()["data"]
        assert data["available"] is True
        assert data["report"]["asks"] == []
        assert data["selection"]["declared_rule_file"] is False
        assert client.get("/api/v1/opportunities?since=-1").status_code == 422
        assert client.get("/api/v1/opportunities?unexpected=1").status_code == 422
        assert client.get("/api/v1/opportunities?agent=" + "x" * 201).status_code == 422
