import secrets

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://localhost", headers={"X-SecLog": "1"}) as c:
        login = {
            "name": "值班员",
            "password": secrets.token_urlsafe(),
            "setup": app.state.setup,
        }
        assert c.post("/api/login", json=login).status_code == 200
        yield c
