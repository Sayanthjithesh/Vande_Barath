import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import app as app_module
import pytest


@pytest.fixture
def app(monkeypatch):
    monkeypatch.delenv("SUPABASE_DATABASE_URL", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    db_fd, app_module.app.config["DATABASE"] = tempfile.mkstemp()
    app_module.app.config["TESTING"] = True
    with app_module.app.app_context():
        app_module.init_db()
        app_module.seed_data()
    yield app_module.app
    os.close(db_fd)
    os.unlink(app_module.app.config["DATABASE"])


@pytest.fixture
def anonymous_client(app):
    return app.test_client()


@pytest.fixture
def client(anonymous_client):
    page = anonymous_client.get("/account")
    token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
    registration = anonymous_client.post(
        "/account",
        data={
            "csrf_token": token,
            "action": "register",
            "full_name": "Test Passenger",
            "email": "test-passenger@example.com",
            "phone": "",
            "password": "test-client-password",
        },
    )
    assert registration.status_code == 302
    return anonymous_client
