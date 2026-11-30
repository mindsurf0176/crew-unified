"""Activity contains only bounded, product-owned metadata."""
import asyncio
import json
from pathlib import Path

import pytest

from kiro_unified.activity import ActivityStore, observe_provider, result_record, classify_error
from kiro_unified.providers import Action


def test_metadata_allowlist_redacts_arbitrary_fields_and_sums_known_usage(tmp_path):
    store = ActivityStore(tmp_path / 'home')
    first = result_record('openai-api', 'model-a', code='ok', latency_ms=4,
                          usage={'input_tokens': 3, 'output_tokens': 2, 'total_tokens': 5})
    first.update(prompt='NEVER-STORE', response='NEVER-STORE', api_key='NEVER-STORE', error='NEVER-STORE')
    store.append(first)
    store.append(result_record('claude-login', 'auto', code='organization_denied', latency_ms=8))
    report = store.snapshot()
    assert report['summary'] == {'requests': 2, 'successes': 1, 'failures': 1, 'usage_known_requests': 1,
                                 'input_tokens': 3, 'output_tokens': 2, 'total_tokens': 5}
    assert 'NEVER-STORE' not in store.path.read_text()
    assert report['records'][0]['usage'] is None
    assert report['records'][0]['message'].startswith('Your organization')


def test_retention_and_unknown_usage_never_invent_zero_tokens(tmp_path, monkeypatch):
    import kiro_unified.activity as activity
    monkeypatch.setattr(activity, 'MAX_RECORDS', 3)
    store = ActivityStore(tmp_path / 'home')
    for _ in range(5):
        store.append(result_record('gemini-login', 'auto', code='ok', latency_ms=3))
    report = store.snapshot()
    assert len(report['records']) == report['summary']['requests'] == 3
    assert report['summary']['total_tokens'] is None
    assert report['summary']['usage_known_requests'] == 0


@pytest.mark.parametrize('message,code', [
    ('HTTP 400; check connection, quota and model access.', 'provider_error'),
    ('This service has been disabled in this account. SECRET', 'account_disabled'),
    ('HTTP 401 key SECRET', 'auth_required'), ('HTTP 403 SECRET', 'organization_denied'),
    ('oauth_not_allowed_for_organization SECRET', 'organization_denied'),
    ('HTTP 429 SECRET', 'quota_exceeded'), ('HTTP 404 SECRET', 'model_unavailable'),
    ('verified inference-only contract SECRET', 'cli_incompatible'),
    ('network failed SECRET', 'network_error'), ('weird SECRET', 'provider_error'),
])
def test_error_classification_returns_codes_only(message, code):
    assert classify_error(RuntimeError(message)) == code


def test_disabled_account_receipt_does_not_enable_provider_or_expose_response(tmp_path):
    from kiro_unified.catalog import parse_route
    store = ActivityStore(tmp_path / 'home')
    record = result_record('antigravity-login', 'gemini-3.8-flash-low',
                           code='account_disabled', latency_ms=None, kind='connection_test')
    record['response'] = 'PRIVATE-RESPONSE'
    store.append(record)
    saved = store.snapshot()['records'][0]
    assert saved['code'] == 'account_disabled' and saved['status'] == 'error'
    assert saved['latency_ms'] is None and saved['usage'] is None
    assert 'PRIVATE' not in json.dumps(saved)
    with pytest.raises(ValueError):
        parse_route('antigravity-login/gemini-3.8-flash-low')


@pytest.mark.asyncio
async def test_runtime_observer_records_success_and_failure_without_response(tmp_path, monkeypatch):
    monkeypatch.setenv('CREW_UNIFIED_ACTIVITY', '1')
    class Provider:
        latest_usage = {'input_tokens': 2, 'output_tokens': 1, 'total_tokens': 3}
        async def generate(self, messages, tools, **kwargs):
            assert messages[0]['content'] == 'PRIVATE-PROMPT'
            return Action(text='PRIVATE-OUTPUT')
    wrapped = observe_provider(Provider(), 'openai-api', tmp_path / 'home')
    assert observe_provider(wrapped, 'openai-api') is wrapped
    action = await wrapped.generate([{'role': 'user', 'content': 'PRIVATE-PROMPT'}], [], model='model-a', cwd=str(tmp_path))
    assert action.text == 'PRIVATE-OUTPUT'
    snapshot = ActivityStore(tmp_path / 'home').snapshot()
    assert snapshot['summary']['total_tokens'] == 3
    assert 'PRIVATE' not in json.dumps(snapshot)
    assert wrapped.activity_saved is True

    class Failing:
        async def generate(self, *args, **kwargs):
            raise RuntimeError('HTTP 401 PRIVATE-ERROR-KEY')
    wrapped = observe_provider(Failing(), 'anthropic-api', tmp_path / 'home')
    with pytest.raises(RuntimeError):
        await wrapped.generate([], [], model='model-b', cwd=str(tmp_path))
    snapshot = ActivityStore(tmp_path / 'home').snapshot()
    assert snapshot['records'][0]['code'] == 'auth_required'
    assert 'PRIVATE' not in json.dumps(snapshot)


def test_private_records_refuse_hardlinked_destination(tmp_path):
    import os
    store = ActivityStore(tmp_path / 'home')
    store.append(result_record('codex-login', 'auto', code='ok', latency_ms=0))
    os.link(store.path, store.directory / 'alias')
    with pytest.raises(ValueError):
        store.snapshot()


def test_observer_preserves_provider_configuration_interface():
    class Provider:
        client = None
        def _key(self):
            return 'synthetic-key'
    original = Provider()
    wrapped = observe_provider(original, 'openai-api')
    client = object()
    wrapped.client = client
    assert original.client is client and wrapped._key() == 'synthetic-key'


def test_reported_input_output_can_derive_total_without_price_estimate(tmp_path):
    store = ActivityStore(tmp_path / 'home')
    store.append(result_record('codex-login', 'auto', code='ok', latency_ms=0,
                               usage={'input_tokens': 7, 'output_tokens': 2}))
    usage = store.snapshot()['records'][0]['usage']
    assert usage == {'input_tokens': 7, 'output_tokens': 2, 'total_tokens': 9, 'total_tokens_derived': True}


def test_structured_provider_error_code_wins_over_generic_boilerplate():
    error = RuntimeError('HTTP400; checkconnection,quotaandmodelaccess')
    error.code = 'auth_required'
    assert classify_error(error) == 'auth_required'
