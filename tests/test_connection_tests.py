"""One explicit no-tool request, mocked transports, sanitized verdicts."""
import asyncio
import json
import pytest
from kiro_unified.activity import ActivityStore
from kiro_unified.connection_tests import main, run_connection_test
from kiro_unified.providers import Action


@pytest.mark.asyncio
async def test_probe_one_request_and_usage_without_tool_or_response_leak(tmp_path):
    calls = []
    class Provider:
        latest_usage = {'input_tokens': 4, 'output_tokens': 1, 'total_tokens': 5}
        async def generate(self, messages, tools, **kwargs):
            calls.append((messages, tools, kwargs))
            return Action(text='PRIVATE-RESPONSE')
    result = await run_connection_test({'id': 'fixture', 'route': 'openai-api', 'model': 'model-a'},
                                       provider_factory=lambda *a, **kw: Provider(), home=tmp_path / 'home')
    assert result['status'] == 'success' and result['usage']['total_tokens'] == 5
    assert result['activity_saved'] is True
    assert len(calls) == 1 and calls[0][1] == []
    assert 'PRIVATE' not in json.dumps(result)
    assert ActivityStore(tmp_path / 'home').snapshot()['summary']['requests'] == 1


@pytest.mark.asyncio
async def test_probe_timeout_and_failure_never_expose_exceptions(tmp_path):
    class Slow:
        async def generate(self, *args, **kwargs):
            await asyncio.sleep(10)
    result = await run_connection_test({'route': 'claude-login', 'model': 'auto'},
                                       provider_factory=lambda *a, **kw: Slow(), timeout=.01)
    assert result['code'] == 'timeout' and result['status'] == 'error'
    class Denied:
        async def generate(self, *args, **kwargs):
            raise RuntimeError('oauth_not_allowed_for_organization PRIVATE-TOKEN')
    result = await run_connection_test({'route': 'claude-login', 'model': 'auto'},
                                       provider_factory=lambda *a, **kw: Denied())
    assert result['code'] == 'organization_denied' and 'PRIVATE' not in json.dumps(result)


def test_cli_requires_explicit_confirmation_before_any_request(monkeypatch):
    import kiro_unified.connection_tests as probes
    monkeypatch.setattr(probes.asyncio, 'run', lambda *_: pytest.fail('No request without confirmation'))
    with pytest.raises(SystemExit) as error:
        main(['--route', 'openai-api/model-a'])
    assert error.value.code == 2


@pytest.mark.asyncio
async def test_invalid_profile_is_refused_before_provider_creation():
    with pytest.raises(ValueError):
        await run_connection_test({'route': 'openai-api', 'model': 'sk-THIS-IS-NOT-A-MODEL'},
                                  provider_factory=lambda *a, **kw: pytest.fail('Invalid model must not run'))
