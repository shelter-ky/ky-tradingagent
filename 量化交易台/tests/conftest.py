"""Use the adjacent desk modules and an empty account store for every offline test."""
import sys
from pathlib import Path

import pytest


DESK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DESK))


@pytest.fixture(autouse=True)
def isolated_account_store(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
