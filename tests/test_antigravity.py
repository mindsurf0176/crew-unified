"""No account session, raw token output or unverified inference execution."""
import json
from types import SimpleNamespace
import pytest
from kiro_unified.antigravity import capability_status, available_models, require_subscription_ceiling
from kiro_unified.providers import ProviderError


def test_detected_cli_is_not_misrepresented_as_working_inference():
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout='1.4.6\n')
    report = capability_status(binary='/official/agy', run=run)
    assert report['installed'] and report['version'] == '1.4.6'
    assert not report['ready'] and not report['network_requests']
    assert report['auth_status'] == 'not_checked'
    assert report['consumer_subscription_supported'] is False
    assert report['policy_doc'] == 'https://antigravity.google/docs/faq/'
    assert calls == [['/official/agy', '--version']]


def test_empty_cli_ceiling_is_refused_before_api_fallback(monkeypatch):
    import kiro_unified.providers as providers
    monkeypatch.setenv('GEMINI_API_KEY', 'PRIVATE-KEY-NEVER-USE')
    monkeypatch.setattr(providers, 'make_provider', lambda *_a, **_k: pytest.fail('No fallback allowed'))
    with pytest.raises(ProviderError) as error:
        require_subscription_ceiling()
    assert error.value.code == 'cli_incompatible'
    assert 'PRIVATE-KEY' not in str(error.value)


def test_model_catalog_exposes_only_valid_slugs_and_never_identity_or_errors():
    def run(argv, **kwargs):
        assert argv == ['/official/agy', 'models']
        return SimpleNamespace(returncode=0, stdout='Fetching models...\nuser@example.invalid\ngemini-4-hydrogen-high\tGemini Hydrogen\nhttps://login.invalid/TOKEN\tPRIVATE\nclaude-sonnet-4-6\tClaude\n')
    result = available_models(binary='/official/agy', run=run)
    assert result['models'] == ['gemini-4-hydrogen-high', 'claude-sonnet-4-6']
    assert result['catalog_access'] == 'available' and result['inference_requests'] == 0
    assert 'PRIVATE' not in json.dumps(result) and 'example.invalid' not in json.dumps(result)


def test_catalog_failure_does_not_echo_raw_error():
    result = available_models(binary='/official/agy', run=lambda *_a, **_k: SimpleNamespace(returncode=1, stdout='PRIVATE TOKEN'))
    assert result['catalog_access'] == 'unverified' and not result['models']
    assert 'PRIVATE' not in json.dumps(result)
