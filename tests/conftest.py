import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def private_history(tmp_path, monkeypatch):
    from trimleaf import actions, memory
    from trimleaf.ui import theme
    monkeypatch.setattr(theme, "FOLDER", tmp_path / "ui")
    monkeypatch.setattr(memory, "ROOT", tmp_path / "phones")
    monkeypatch.setattr(actions, "HISTORY", tmp_path / "history.jsonl")
