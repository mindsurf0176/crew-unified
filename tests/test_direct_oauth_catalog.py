"""Own OAuth catalog checks use only synthetic status and private test homes."""
import json
import sys
from types import SimpleNamespace

import pytest

from kiro_unified import diagnostics
from kiro_unified.activity import ActivityStore, classify_error, result_record
from kiro_unified.catalog import PROVIDERS, parse_route
from kiro_unified.dashboard_store import DashboardStore


@pytest.mark.parametrize('model', ['gemini-3.8-flash-low', 'gemini-4-hydrogen', 'gemini-2.5-pro'])
def test_oauth_route_requires_explicit_gemini_model(model):
    assert parse_route('antigravity-oauth/' + model) == ('antigravity-oauth', model)


@pytest.mark.parametrize('value', [
    'antigravity-oauth', 'antigravity-oauth/', 'antigravity-oauth/auto',
    'antigravity-oauth/claude-sonnet-4', 'antigravity-oauth/gpt-5',
    'antigravity-oauth/gemini-claude', 'antigravity-oauth/models/gemini-2.5-pro',
    'antigravity-oauth/gemini-2.5-pro\n', 'antigravity-oauth/gemini-2.5-pro?key=secret',
])
def test_oauth_route_rejects_auto_third_party_and_unsafe_identifiers(value):
    with pytest.raises(ValueError):
        parse_route(value)


def test_oauth_catalog_does_not_register_cli_reuse_or_claim_consumer_support():
    item = next(item for item in PROVIDERS if item['route'] == 'antigravity-oauth')
    assert item['cli'] is None and item['key_env'] == []
    assert item['experimental'] and item['consumer_policy_supported'] is False
    with pytest.raises(ValueError):
        parse_route('antigravity-login/gemini-3.8-flash-low')


def fake_manager(monkeypatch, status, received):
    class Manager:
        def __init__(self, home):
            received.append(home)
        def status(self):
            return status
    monkeypatch.setitem(sys.modules, 'kiro_unified.google_oauth', SimpleNamespace(GoogleOAuthManager=Manager))


def test_local_oauth_configuration_does_not_establish_entitlement_or_policy(tmp_path, monkeypatch):
    received = []
    fake_manager(monkeypatch, {'configured': True, 'client_configured': True,
                 'auth_status': 'stored', 'code': 'configured',
                 'registration_source': 'opencodex-compatibility-preset',
                 'access_token': 'NEVER-EXPOSE', 'account_email': 'PRIVATE-EMAIL'}, received)
    monkeypatch.setattr(diagnostics.subprocess, 'run', lambda *a, **kw: pytest.fail('No CLI execution'))
    result = diagnostics.doctor('antigravity-oauth/gemini-3.8-flash-low', home=tmp_path)
    provider = result['providers'][0]
    assert received == [tmp_path]
    assert result['ready'] and provider['readiness'] == 'configured'
    assert provider['entitlement'] == provider['policy_status'] == 'unverified'
    assert provider['consumer_policy_supported'] is False
    assert provider['consumer_subscription_supported'] is False
    assert provider['registration_source'] == 'opencodex-compatibility-preset'
    assert provider['credential_store'] == 'crew-owned'
    assert provider['live_status'] == 'live_unverified'
    assert not result['network_requests'] and not provider['network_requests']
    assert 'NEVER' not in json.dumps(result) and 'PRIVATE' not in json.dumps(result)


@pytest.mark.parametrize('auth,client,code', [
    ('not_signed_in', True, 'auth_required'), ('expired', True, 'auth_required'),
    ('not_signed_in', False, 'setup_required'),
])
def test_unconfigured_or_expired_own_oauth_is_not_locally_ready(tmp_path, monkeypatch, auth, client, code):
    fake_manager(monkeypatch, {'configured': False, 'client_configured': client,
                 'auth_status': auth, 'code': code}, [])
    result = diagnostics.doctor('antigravity-oauth/gemini-3.8-flash-low', home=tmp_path)
    assert not result['ready'] and result['providers'][0]['code'] == code


def test_refreshable_expired_token_is_configured_but_not_locally_ready(tmp_path, monkeypatch):
    fake_manager(monkeypatch, {'configured': True, 'client_configured': True,
                 'auth_status': 'expired', 'code': 'configured'}, [])
    result = diagnostics.doctor('antigravity-oauth/gemini-3.8-flash-low', home=tmp_path)
    assert not result['ready'] and result['providers'][0]['readiness'] == 'configured'
    assert result['providers'][0]['auth_status'] == 'expired'


def test_invalid_status_file_has_only_safe_fixed_diagnostic(tmp_path, monkeypatch):
    class Manager:
        def __init__(self, home):
            raise ValueError('SECRET credential body')
    monkeypatch.setitem(sys.modules, 'kiro_unified.google_oauth', SimpleNamespace(GoogleOAuthManager=Manager))
    result = diagnostics.doctor('antigravity-oauth/gemini-3.8-flash-low', home=tmp_path)
    assert not result['ready'] and result['providers'][0]['code'] == 'setup_required'
    assert 'SECRET' not in json.dumps(result)


def test_actual_oauth_status_helper_uses_only_explicit_crew_home(tmp_path, monkeypatch):
    from kiro_unified.google_oauth import GoogleOAuthManager, OAuthConfig
    monkeypatch.delenv('CREW_UNIFIED_GOOGLE_CLIENT_ID', raising=False)
    monkeypatch.delenv('CREW_UNIFIED_GOOGLE_CLIENT_SECRET', raising=False)
    home = tmp_path / 'separate-crew-home'
    missing = diagnostics.direct_oauth_status(home)
    assert missing['code'] == 'auth_required' and not home.exists()
    assert missing['client_configured'] and not missing['configured']
    assert missing['registration_source'] == 'opencodex-compatibility-preset'
    GoogleOAuthManager(home).configure(OAuthConfig('synthetic-owned.apps.googleusercontent.com'))
    status = diagnostics.direct_oauth_status(home)
    assert status['client_configured'] and not status['configured']
    assert status['registration_source'] == 'custom-client'
    assert status['code'] == 'auth_required' and not status['network_requests']


def test_dashboard_profiles_store_no_oauth_credential_and_reject_api_key(tmp_path):
    store = DashboardStore(tmp_path)
    def forbidden(*args):
        pytest.fail('OAuth profiles must not save API credentials to Vault')
    entry = store.save({'route': 'antigravity-oauth', 'model': 'gemini-3.8-flash-low'}, forbidden)
    assert 'vault_ref' not in entry
    with pytest.raises(ValueError):
        store.save({'route': 'antigravity-oauth', 'model': 'gemini-3.8-flash-low', 'api_key': 'PRIVATE'}, forbidden)
    with pytest.raises(ValueError):
        store.save({'route': 'antigravity-oauth', 'model': 'auto'}, forbidden)


def test_oauth_activity_retains_only_safe_request_metadata(tmp_path):
    store = ActivityStore(tmp_path)
    record = result_record('antigravity-oauth', 'gemini-3.8-flash-low', code='account_disabled', latency_ms=2)
    record.update(refresh_token='PRIVATE', account_email='PRIVATE', response='PRIVATE')
    store.append(record)
    snapshot = store.snapshot()
    assert snapshot['records'][0]['route'] == 'antigravity-oauth'
    assert snapshot['records'][0]['code'] == 'account_disabled'
    assert 'PRIVATE' not in json.dumps(snapshot)


def test_project_required_error_is_actionable_without_echoing_provider_body():
    error = RuntimeError('PRIVATE upstream project failure')
    error.code = 'project_required'
    assert classify_error(error) == 'project_required'
    record = result_record('antigravity-oauth', 'gemini-3.8-flash-low',
                           code=classify_error(error), latency_ms=1)
    assert 'no project is created automatically' in record['message']
    assert 'PRIVATE' not in json.dumps(record)
