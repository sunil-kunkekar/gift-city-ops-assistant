import os
from pathlib import Path

import pytest

os.environ["SKIP_MODEL_LOAD"] = "1"


@pytest.fixture()
def tmp_db(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    monkeypatch.setattr("app.config.DB_PATH", db_path)
    from app.db import init_db

    init_db()
    return db_path


@pytest.fixture()
def store():
    from app.data_store import DataStore

    data_dir = Path(__file__).resolve().parents[1] / "data"
    return DataStore(data_dir)
