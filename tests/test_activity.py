"""Activity contains only bounded, product-owned metadata."""
import asyncio
import json
from pathlib import Path

import pytest

from kiro_unified.activity import ActivityStore, observe_provider, result_record, classify_error
from kiro_unified.providers import Action

TRANSPORT = {'operation': 'inference', 'phase': 'response_headers', 'error_class': 'read_error',
             'attempt': 1, 'retried': False, 'recovered': False, 'pre_send_failure': False}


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


def test_transport_persistence_is_bounded_and_reprojects_untrusted_record_fields(tmp_path):
    store = ActivityStore(tmp_path / 'home')
    transport = dict(TRANSPORT, url='PRIVATE', token='PRIVATE', raw_error='PRIVATE' * 100000,
                     trace={'request': 'PRIVATE'})
    record = result_record('antigravity-oauth', 'gemini-3-test', code='network_error', latency_ms=3,
                           auth_binding='a'*64, transport_diagnostics=transport)
    store.append(record)
    assert len(store.path.read_bytes()) < 2048
    saved = store.snapshot()['records'][0]
    assert saved['transport_diagnostics'] == TRANSPORT and saved['auth_binding'] == 'a'*64
    # Apply the same projection when existing owner-controlled records are read.
    raw = json.loads(store.path.read_text())
    raw[0]['transport_diagnostics']['raw_error'] = 'PRIVATE persisted URL/token'
    store.path.write_text(json.dumps(raw))
    assert store.snapshot()['records'][0]['transport_diagnostics'] == TRANSPORT
    assert 'PRIVATE' not in json.dumps(store.snapshot())


@pytest.mark.parametrize('field,value', [
    ('operation', 'PRIVATE'), ('phase', 'https://PRIVATE'), ('error_class', 'RawException: PRIVATE'),
    ('attempt', True), ('attempt', 3), ('retried', 'false'), ('recovered', 1), ('pre_send_failure', None),
])
def test_untrusted_transport_values_are_omitted_instead_of_echoed(field,value):
    record = result_record('antigravity-oauth','gemini-3-test',code='network_error',latency_ms=0,
                           transport_diagnostics=dict(TRANSPORT, **{field:value}))
    assert record['transport_diagnostics'] is None and 'PRIVATE' not in json.dumps(record)


@pytest.mark.asyncio
async def test_observer_records_error_transport_metadata_without_raw_exception(tmp_path):
    from kiro_unified.providers import ProviderError
    class Failing:
        latest_transport = None
        async def generate(self,*args,**kwargs):
            error = ProviderError('PRIVATE error response',code='network_error')
            error.transport_diagnostics = dict(TRANSPORT, exception='PRIVATE', token='PRIVATE')
            raise error
    wrapped = observe_provider(Failing(),'antigravity-oauth',tmp_path/'home')
    with pytest.raises(ProviderError):
        await wrapped.generate([],[],model='gemini-3-test',cwd=str(tmp_path))
    saved = ActivityStore(tmp_path/'home').snapshot()['records'][0]
    assert saved['code']=='network_error' and saved['transport_diagnostics']==TRANSPORT
    assert 'PRIVATE' not in json.dumps(saved)


@pytest.mark.asyncio
async def test_observer_preserves_safe_recovery_diagnostic_on_success(tmp_path):
    recovered = dict(TRANSPORT,phase='connect',error_class='connect_error',attempt=2,
                     retried=True,recovered=True,pre_send_failure=True)
    class Provider:
        latest_transport = dict(recovered,raw_error='PRIVATE')
        async def generate(self,*args,**kwargs):return Action(text='PRIVATE model text')
    wrapped = observe_provider(Provider(),'antigravity-oauth',tmp_path/'home')
    await wrapped.generate([],[],model='gemini-3-test',cwd=str(tmp_path))
    saved = ActivityStore(tmp_path/'home').snapshot()['records'][0]
    assert saved['status']=='success' and saved['transport_diagnostics']==recovered
    assert saved['usage'] is None and 'PRIVATE' not in json.dumps(saved)


def test_independent_activity_stores_preserve_all_concurrent_appends(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    home = tmp_path/'home'
    stores = [ActivityStore(home) for _ in range(4)]
    barrier = threading.Barrier(len(stores))
    def append(index):
        barrier.wait(timeout=30)
        for number in range(4):
            stores[index].append(result_record('codex-login','auto',code='ok',latency_ms=0,
                                               identifier=f'worker-{index}-{number}'))
    with ThreadPoolExecutor(max_workers=len(stores)) as pool:
        futures = [pool.submit(append,index) for index in range(len(stores))]
        for future in futures:future.result(timeout=30)
    saved = ActivityStore(home).snapshot()
    assert saved['summary']['requests']==16
    assert {r['id'] for r in saved['records']}=={f'worker-{i}-{n}' for i in range(4) for n in range(4)}


@pytest.mark.parametrize('sentinel',[b'',b'x',b'wrong',b'\0extra'])
def test_activity_lock_refuses_corrupt_sentinel_without_changing_records(tmp_path,monkeypatch,sentinel):
    import kiro_unified.activity as activity
    from types import SimpleNamespace
    from kiro_unified.private_storage import create_private
    ticks = iter((0, 6, 7, 8))
    monkeypatch.setattr(activity,'time',SimpleNamespace(monotonic=lambda:next(ticks),sleep=lambda delay:None))
    store = ActivityStore(tmp_path/'home')
    create_private(store.lock_path,sentinel)
    with pytest.raises(ValueError):store.snapshot()
    assert not store.path.exists()


def test_activity_lock_still_refuses_hardlinked_lock_file(tmp_path):
    import os
    from kiro_unified.private_storage import create_private
    store = ActivityStore(tmp_path/'home')
    create_private(store.lock_path,b'\0')
    os.link(store.lock_path,store.directory/'lock-alias')
    with pytest.raises(ValueError):store.snapshot()


def test_activity_bootstrap_never_retries_private_storage_validation_failure(tmp_path,monkeypatch):
    import kiro_unified.activity as activity
    store=ActivityStore(tmp_path/'home');attempts=[]
    def rejected(*args,**kwargs):
        attempts.append(1)
        raise ValueError('Unsafe private storage')
    monkeypatch.setattr(activity,'create_private',rejected)
    with pytest.raises(ValueError):store.snapshot()
    assert attempts==[1]
