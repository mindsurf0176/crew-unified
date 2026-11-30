"""Recoverable Codex notifications are distinct from failed final decisions."""
import asyncio
import json
from types import SimpleNamespace
import pytest
from kiro_unified import providers
from kiro_unified.providers import ProviderError, _assert_codex_no_native_tools


def stream(*events):
    return '\n'.join(json.dumps(item) for item in events)


def test_codex_notification_error_can_recover_before_completed_turn():
    _assert_codex_no_native_tools(stream(
        {'type':'error','message':'Connection interrupted; PRIVATE'},
        {'type':'item.completed','item':{'type':'agent_message','text':'decision'}},
        {'type':'turn.completed'}))


@pytest.mark.parametrize('events',[
    [{'type':'turn.failed','error':{'message':'PRIVATE'}},{'type':'turn.completed'}],
    [{'type':'turn.completed'},{'type':'error','message':'PRIVATE'}],
])
def test_terminal_failures_cannot_be_hidden_by_success(events):
    with pytest.raises(ProviderError) as error:
        _assert_codex_no_native_tools(stream(*events))
    assert 'PRIVATE' not in str(error.value)


def test_native_tool_after_recovered_notification_is_still_refused():
    with pytest.raises(ProviderError,match='native tool'):
        _assert_codex_no_native_tools(stream(
            {'type':'error','message':'temporary'},
            {'type':'turn.completed'},
            {'type':'item.completed','item':{'type':'command_execution'}}))


@pytest.mark.parametrize('message,code',[
    ('context_length_exceeded PRIVATE','context_limit'),
    ('refresh_token expired PRIVATE','auth_required'),
    ('unsupported model PRIVATE','model_unavailable'),
    ('usage limit PRIVATE','quota_exceeded'),
])
def test_failed_codex_turn_has_safe_actionable_reason(message,code):
    with pytest.raises(ProviderError) as error:
        _assert_codex_no_native_tools(stream({'type':'turn.failed','error':{'message':message}}))
    assert error.value.code==code and 'PRIVATE' not in str(error.value)
    assert error.value.diagnostics=={'event_counts':{'turn.failed':1}}


@pytest.mark.asyncio
async def test_nonzero_codex_stderr_is_classified_without_retaining_body(tmp_path,monkeypatch):
    stdout,stderr=asyncio.StreamReader(),asyncio.StreamReader()
    stdout.feed_eof();stderr.feed_data(b'refresh token expired PRIVATE');stderr.feed_eof()
    async def noop(*_args,**_kwargs):pass
    process=SimpleNamespace(stdout=stdout,stderr=stderr,returncode=1,wait=noop,
        stdin=SimpleNamespace(write=lambda _:None,drain=noop,close=lambda:None))
    async def spawn(*_args,**_kwargs):return process
    monkeypatch.setattr(providers,'spawn',spawn)
    monkeypatch.setattr(providers,'terminate_tree',noop)
    with pytest.raises(ProviderError) as error:
        await providers._run_cli(['/codex','--kiro-inference-only'],env={},cwd=str(tmp_path))
    assert error.value.code=='auth_required' and error.value.diagnostics['exit_code']==1
    assert 'PRIVATE' not in str(error.value) and 'PRIVATE' not in json.dumps(error.value.diagnostics)
