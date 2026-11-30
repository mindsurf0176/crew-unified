"""HTTPcore transport tests with in-memory sockets; never contact a provider."""
import asyncio
import json

import httpcore
import httpx
import pytest

from kiro_unified.antigravity_provider import AntigravityProvider
from kiro_unified.google_oauth import OAuthError
from kiro_unified.providers import ProviderError


PRIVATE_ERROR = 'PRIVATE https://private.invalid/path?token=PRIVATE'
MESSAGES = [{'role': 'user', 'content': 'Synthetic request'}]
RESULT = {'response': {'candidates': [{'finishReason': 'STOP', 'content': {'parts': [{'text': 'Synthetic answer'}]}}]}}


class Tokens:
    def __init__(self):
        self.binding = 'a' * 64
    async def credential_snapshot(self):
        return {'access_token': 'synthetic-access', 'project_id': 'synthetic-project', 'binding': self.binding}
    async def validate_snapshot(self, binding):
        if binding != self.binding:
            raise OAuthError('auth_required')


class MemoryStream:
    def __init__(self, backend, attempt):
        self.backend, self.attempt = backend, attempt
        self.writes = []
        self.delivered = False
    async def start_tls(self, **kwargs):
        if self.backend.stage == 'tls' and self.attempt <= self.backend.failures:
            raise self.backend.error(PRIVATE_ERROR)
        return self
    async def write(self, buffer, timeout=None):
        self.writes.append(buffer)
        if self.backend.stage == 'write':
            raise httpcore.WriteTimeout(PRIVATE_ERROR)
    async def read(self, max_bytes, timeout=None):
        if self.backend.stage == 'read':
            raise httpcore.ReadError(PRIVATE_ERROR)
        if self.delivered:
            return b''
        self.delivered = True
        body = json.dumps(RESULT).encode()
        return b'HTTP/1.1 200 OK\r\nContent-Length: ' + str(len(body)).encode() + b'\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n' + body
    async def aclose(self):
        pass
    def get_extra_info(self, name):
        return None


class MemoryBackend:
    def __init__(self, *, stage='connect', error=httpcore.ConnectError, failures=1, on_failure=None):
        self.stage, self.error, self.failures, self.on_failure = stage, error, failures, on_failure
        self.attempts = 0
        self.streams = []
    async def connect_tcp(self, **kwargs):
        self.attempts += 1
        if self.stage == 'connect' and self.attempts <= self.failures:
            if self.on_failure:
                self.on_failure()
            raise self.error(PRIVATE_ERROR)
        stream = MemoryStream(self, self.attempts)
        self.streams.append(stream)
        return stream


def memory_client(backend):
    transport = httpx.AsyncHTTPTransport(retries=0, trust_env=False)
    # Replace the network backend below HTTPcore's real connection/TLS tracing
    # and exception conversion, rather than inventing a trace in a mock handler.
    transport._pool._network_backend = backend
    return httpx.AsyncClient(transport=transport, trust_env=False)


@pytest.mark.parametrize('stage', ['connect', 'tls'])
@pytest.mark.parametrize('error', [httpcore.ConnectError, httpcore.ConnectTimeout])
async def test_only_confirmed_connect_failure_recovers_with_one_model_send(stage, error):
    backend = MemoryBackend(stage=stage, error=error)
    async with memory_client(backend) as client:
        provider = AntigravityProvider(Tokens(), client=client)
        result = await provider.generate(MESSAGES, [], model='gemini-3-test', cwd='/unused')
    assert result.text == 'Synthetic answer' and backend.attempts == 2
    # The failed connection never reached HTTP request-header serialization.
    assert sum(chunk.startswith(b'POST ') for stream in backend.streams for chunk in stream.writes) == 1
    assert provider.latest_transport == {
        'operation': 'inference', 'phase': stage,
        'error_class': 'connect_timeout' if error is httpcore.ConnectTimeout else 'connect_error',
        'attempt': 2, 'retried': True, 'recovered': True, 'pre_send_failure': True}
    assert 'PRIVATE' not in json.dumps(provider.latest_transport)


async def test_exhausted_connect_failures_expose_only_fixed_transport_metadata():
    backend = MemoryBackend(failures=10)
    async with memory_client(backend) as client:
        provider = AntigravityProvider(Tokens(), client=client)
        with pytest.raises(ProviderError) as caught:
            await provider.generate(MESSAGES, [], model='gemini-3-test', cwd='/unused')
    assert backend.attempts == 2 and backend.streams == []
    diagnostic = caught.value.transport_diagnostics
    assert caught.value.code == 'network_error' and diagnostic == provider.latest_transport
    assert diagnostic['attempt'] == 2 and diagnostic['retried'] and not diagnostic['recovered']
    assert 'PRIVATE' not in str(caught.value) + json.dumps(diagnostic)
    assert 'http' not in json.dumps(diagnostic)


async def test_new_invalid_selection_does_not_reuse_a_previous_transport_diagnostic():
    backend = MemoryBackend()
    async with memory_client(backend) as client:
        provider = AntigravityProvider(Tokens(), client=client)
        await provider.generate(MESSAGES, [], model='gemini-3-test', cwd='/unused')
        assert provider.latest_transport['recovered']
        with pytest.raises(ProviderError):
            await provider.generate(MESSAGES, [], model='auto', cwd='/unused')
    assert backend.attempts == 2 and provider.latest_transport is None


@pytest.mark.parametrize('stage,phase,classification', [
    ('read', 'response_headers', 'read_error'), ('write', 'send_headers', 'write_timeout'),
])
async def test_potentially_sent_request_is_never_replayed(stage, phase, classification):
    backend = MemoryBackend(stage=stage)
    async with memory_client(backend) as client:
        provider = AntigravityProvider(Tokens(), client=client)
        with pytest.raises(ProviderError) as caught:
            await provider.generate(MESSAGES, [], model='gemini-3-test', cwd='/unused')
    assert backend.attempts == 1
    diagnostic = caught.value.transport_diagnostics
    assert diagnostic['phase'] == phase and diagnostic['error_class'] == classification
    assert diagnostic['attempt'] == 1 and not diagnostic['retried'] and not diagnostic['pre_send_failure']


@pytest.mark.parametrize('exception', [httpx.ConnectError, httpx.ConnectTimeout,
    httpx.ReadTimeout, httpx.RemoteProtocolError, httpx.PoolTimeout, httpx.ProxyError])
async def test_missing_trace_never_guesses_that_a_failed_request_was_unsent(exception):
    calls = []
    def transport(request):
        calls.append(request)
        raise exception(PRIVATE_ERROR)
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        provider = AntigravityProvider(Tokens(), client=client)
        with pytest.raises(ProviderError) as caught:
            await provider.generate(MESSAGES, [], model='gemini-3-test', cwd='/unused')
    assert len(calls) == 1
    assert caught.value.transport_diagnostics['phase'] == 'unknown'
    assert caught.value.transport_diagnostics['pre_send_failure'] is False
    assert 'PRIVATE' not in str(caught.value) + json.dumps(provider.latest_transport)


async def test_account_change_between_connect_attempts_prevents_retry():
    tokens = Tokens()
    backend = MemoryBackend(on_failure=lambda: setattr(tokens, 'binding', 'b' * 64))
    async with memory_client(backend) as client:
        provider = AntigravityProvider(tokens, client=client)
        with pytest.raises(ProviderError) as caught:
            await provider.generate(MESSAGES, [], model='gemini-3-test', cwd='/unused')
    assert caught.value.code == 'auth_required' and backend.attempts == 1
    assert provider.latest_transport['retried'] is False


async def test_response_body_failure_never_retries_even_if_named_connect_error():
    class FailedBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            raise httpx.ConnectError(PRIVATE_ERROR)
            yield b''
    seen = []
    def transport(request):
        seen.append(request)
        return httpx.Response(200, stream=FailedBody())
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        provider = AntigravityProvider(Tokens(), client=client)
        with pytest.raises(ProviderError) as caught:
            await provider.generate(MESSAGES, [], model='gemini-3-test', cwd='/unused')
    assert len(seen) == 1
    diagnostic = caught.value.transport_diagnostics
    assert diagnostic['phase'] == 'response_body' and not diagnostic['pre_send_failure']


async def test_unknown_trace_operation_invalidates_pre_send_retry_evidence():
    seen = []
    async def transport(request):
        seen.append(request)
        trace = request.extensions['trace']
        await trace('connection.connect_tcp.failed', {'exception': PRIVATE_ERROR})
        await trace('http2.future_protocol_operation.started', {'PRIVATE': PRIVATE_ERROR})
        raise httpx.ConnectError(PRIVATE_ERROR)
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        provider = AntigravityProvider(Tokens(), client=client)
        with pytest.raises(ProviderError) as caught:
            await provider.generate(MESSAGES, [], model='gemini-3-test', cwd='/unused')
    assert len(seen) == 1 and caught.value.transport_diagnostics['phase'] == 'unknown'
    assert caught.value.transport_diagnostics['pre_send_failure'] is False
    assert 'PRIVATE' not in json.dumps(provider.latest_transport)


async def test_cancellation_during_connect_is_not_converted_or_retried():
    entered = asyncio.Event()
    backend = MemoryBackend()
    async def blocked(**kwargs):
        backend.attempts += 1
        entered.set()
        await asyncio.Future()
    backend.connect_tcp = blocked
    async with memory_client(backend) as client:
        provider = AntigravityProvider(Tokens(), client=client)
        task = asyncio.create_task(provider.generate(MESSAGES, [], model='gemini-3-test', cwd='/unused'))
        await asyncio.wait_for(entered.wait(), 30)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 30)
    assert backend.attempts == 1 and provider.latest_transport is None


async def test_operation_timeout_is_fixed_and_distinct_from_connect_timeout():
    class TimedOut(Tokens):
        async def credential_snapshot(self):
            raise TimeoutError(PRIVATE_ERROR)
    def forbidden(request):
        pytest.fail('No request follows an operation timeout')
    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden)) as client:
        provider = AntigravityProvider(TimedOut(), client=client)
        with pytest.raises(ProviderError) as caught:
            await provider.generate(MESSAGES, [], model='gemini-3-test', cwd='/unused')
    assert caught.value.code == 'timeout' and 'PRIVATE' not in str(caught.value)
    assert provider.latest_transport is None
