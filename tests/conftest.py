"""Keep synthetic runtime activity and scratch files out of the user's Crew home."""
import pytest


@pytest.fixture(autouse=True)
def isolated_runtime_home(tmp_path, monkeypatch):
    home = tmp_path / 'isolated-crew-home'
    scratch = tmp_path / 'inference-scratch'
    scratch.mkdir()
    monkeypatch.setenv('KIROCREW_HOME', str(home))
    monkeypatch.setenv('KIRO_UNIFIED_SCRATCH', str(scratch))
