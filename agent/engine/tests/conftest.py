"""Every test gets its own politeness budget file and lookup cache: tests never touch the machine-wide ones."""

import pytest


@pytest.fixture(autouse=True)
def private_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("EC_POLITENESS_FILE", str(tmp_path / "politeness" / "visits.json"))
    monkeypatch.setenv("EC_LOOKUP_CACHE_DIR", str(tmp_path / "lookup-cache"))  # nor the shared lookup cache
    monkeypatch.delenv("EC_VISIT_PACING", raising=False)
