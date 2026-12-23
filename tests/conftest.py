import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import app as app_module
import pytest


@pytest.fixture
def app():
    db_fd, app_module.app.config["DATABASE"] = tempfile.mkstemp()
    app_module.app.config["TESTING"] = True
    with app_module.app.app_context():
        app_module.init_db()
        app_module.seed_data()
    yield app_module.app
    os.close(db_fd)
    os.unlink(app_module.app.config["DATABASE"])


@pytest.fixture
def client(app):
    return app.test_client()
