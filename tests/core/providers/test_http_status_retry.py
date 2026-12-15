import pytest
from datetime import (
    datetime,
    timedelta,
    timezone,
)
from email.utils import (
    format_datetime,
)
from http.server import (
    BaseHTTPRequestHandler,
    HTTPServer,
)
import json
import threading
from unittest.mock import (
    Mock,
    patch,
)

import aiohttp
from eth_utils import (
    keccak,
    to_hex,
)
from multidict import (
    CIMultiDict,
)
from pydantic import (
    ValidationError,
)
import requests
from requests.exceptions import (
    ConnectionError as RequestsConnectionError,
    HTTPError,
    Timeout,
)

from web3 import (
    AsyncHTTPProvider,
    HTTPProvider,
)
from web3.exceptions import (
    RetriesExhausted,
    Web3Exception,
)
from web3.providers.rpc.utils import (
    DEFAULT_JITTER,
    DEFAULT_MAX_DELAY,
    DEFAULT_RETRY_STATUS_CODES,
    ExceptionRetryConfiguration,
    check_if_retry_on_failure,
    parse_retry_after,
)
from web3.types import (
    RPCEndpoint,
)

SYNC_POST = "web3.providers.rpc.rpc.HTTPSessionManager.make_post_request"
ASYNC_POST = "web3.providers.rpc.async_rpc.HTTPSessionManager.async_make_post_request"
SYNC_SLEEP = "web3.providers.rpc.rpc.time.sleep"
ASYNC_SLEEP = "web3.providers.rpc.async_rpc.asyncio.sleep"

RAW_TX = "0x02" + "ab" * 40
RAW_TX_HASH = to_hex(keccak(hexstr=RAW_TX))
RETRY_COUNT = 3


def http_error(status, headers=None):
    response = requests.Response()
    response.status_code = status
    response.headers.update(headers or {})
    return HTTPError(f"{status} Error", response=response)


def client_error(status, headers=None):
    return aiohttp.ClientResponseError(
        Mock(), (), status=status, headers=CIMultiDict(headers or {})
    )


def result(value="0x1"):
    def respond(request):
        if isinstance(request, list):
            return [{"jsonrpc": "2.0", "id": r["id"], "result": value} for r in request]
        return {"jsonrpc": "2.0", "id": request["id"], "result": value}

    return respond


def rpc_error(message, code=-32000):
    def respond(request):
        return {
            "jsonrpc": "2.0",
            "id": request["id"],
            "error": {"code": code, "message": message},
        }

    return respond


def responder(*outcomes):
    remaining = list(outcomes)

    def post(endpoint_uri, request_data, **kwargs):
        outcome = remaining.pop(0) if len(remaining) > 1 else remaining[0]
        if isinstance(outcome, BaseException):
            raise outcome
        return json.dumps(outcome(json.loads(request_data))).encode()

    return post


def async_responder(*outcomes):
    post = responder(*outcomes)

    async def async_post(endpoint_uri, request_data, **kwargs):
        return post(endpoint_uri, request_data, **kwargs)

    return async_post


def config(**kwargs):
    # Opted in to rate-limit handling, without jitter to keep delays exact.
    kwargs.setdefault("errors", (ConnectionError, HTTPError, Timeout))
    kwargs.setdefault("retries", RETRY_COUNT)
    kwargs.setdefault("jitter", 0.0)
    return ExceptionRetryConfiguration.with_rate_limit_handling(**kwargs)


def legacy_config(**kwargs):
    kwargs.setdefault("errors", (ConnectionError, HTTPError, Timeout))
    kwargs.setdefault("retries", RETRY_COUNT)
    return ExceptionRetryConfiguration(**kwargs)


def async_config(**kwargs):
    kwargs.setdefault("errors", (aiohttp.ClientError, TimeoutError))
    return config(**kwargs)


@pytest.fixture
def sleep():
    with patch(SYNC_SLEEP) as mock:
        yield mock


@pytest.fixture
def async_sleep():
    with patch(ASYNC_SLEEP) as mock:
        yield mock


def sleeps(mock):
    return [c.args[0] for c in mock.call_args_list]


# -- configuration -- #


def test_defaults_keep_legacy_behavior():
    cfg = ExceptionRetryConfiguration(errors=())
    assert cfg.retry_status_codes is None
    assert cfg.respect_retry_after is False
    assert cfg.max_delay is None
    assert cfg.jitter == 0.0
    assert cfg.backoff_multiplier == 2.0
    assert cfg.already_known_is_success is False


def test_with_rate_limit_handling():
    cfg = ExceptionRetryConfiguration.with_rate_limit_handling(errors=(Timeout,))
    assert cfg.errors == (Timeout,)
    assert cfg.retry_status_codes == DEFAULT_RETRY_STATUS_CODES == (429, 503)
    assert cfg.respect_retry_after is True
    assert cfg.max_delay == DEFAULT_MAX_DELAY == 30.0
    assert cfg.jitter == DEFAULT_JITTER == 0.25
    assert cfg.already_known_is_success is True
    assert cfg.retries == 5
    assert cfg.backoff_factor == 0.125


def test_with_rate_limit_handling_overrides():
    cfg = ExceptionRetryConfiguration.with_rate_limit_handling(
        errors=(Timeout,), retries=2, max_delay=5, already_known_is_success=False
    )
    assert (cfg.retries, cfg.max_delay, cfg.already_known_is_success) == (2, 5, False)
    assert cfg.retry_status_codes == (429, 503)


@pytest.mark.parametrize(
    "kwargs,match",
    (
        ({"respect_retry_after": True, "max_delay": None}, "requires a max_delay"),
        ({"jitter": -1}, "jitter"),
        ({"max_delay": -1}, "max_delay"),
        ({"backoff_multiplier": 0.5}, "backoff_multiplier"),
    ),
)
def test_invalid_config(kwargs, match):
    with pytest.raises(ValidationError, match=match):
        config(**kwargs)


def test_backoff_multiplier_and_max_delay():
    cfg = config(backoff_factor=1, backoff_multiplier=3, max_delay=10)
    assert [cfg.get_delay(i) for i in range(5)] == [1, 3, 9, 10, 10]


def test_legacy_backoff_without_cap():
    cfg = config(respect_retry_after=False, max_delay=None)
    assert [cfg.get_delay(i) for i in range(4)] == [0.125, 0.25, 0.5, 1.0]


def test_jitter_bounds():
    cfg = config(backoff_factor=1, jitter=0.5, max_delay=1)
    delays = [cfg.get_delay(3) for _ in range(500)]
    assert all(1 <= delay <= 1.5 for delay in delays)
    assert len(set(delays)) > 1


def test_jitter_is_added_after_max_delay():
    cfg = config(backoff_factor=1, jitter=0.5, max_delay=2)
    with patch("web3.providers.rpc.utils.random.uniform", return_value=0.5) as uniform:
        assert cfg.get_delay(0, retry_after=60) == 2.5
    uniform.assert_called_once_with(0, 0.5)


def test_wildcard_allowlist():
    assert check_if_retry_on_failure(RPCEndpoint("debug_traceTransaction"), ["*"])
    assert not check_if_retry_on_failure(RPCEndpoint("debug_traceTransaction"))


@pytest.mark.parametrize(
    "value,expected",
    (
        ("7", 7.0),
        ("1.5", 1.5),
        (" 3 ", 3.0),
        ("-5", 0.0),
        ("Sun, 06 Nov 1994 08:49:37 GMT", 0.0),
        ("soon", None),
        ("nan", None),
        ("inf", None),
        ("", None),
    ),
)
def test_parse_retry_after(value, expected):
    headers = requests.structures.CaseInsensitiveDict({"retry-after": value})
    assert parse_retry_after(headers) == expected


def test_parse_retry_after_http_date():
    when = datetime.now(timezone.utc) + timedelta(seconds=20)
    delay = parse_retry_after(CIMultiDict({"Retry-After": format_datetime(when, True)}))
    assert 18 < delay <= 20


def test_parse_retry_after_missing():
    assert parse_retry_after(None) is None
    assert parse_retry_after(CIMultiDict()) is None


# -- HTTPProvider -- #


@pytest.mark.parametrize("status", (429, 503))
def test_default_statuses_retried(sleep, status):
    provider = HTTPProvider(exception_retry_configuration=config())
    with patch(SYNC_POST, side_effect=responder(http_error(status), result())) as post:
        assert provider.make_request(RPCEndpoint("eth_chainId"), [])["result"] == "0x1"
    assert post.call_count == 2
    assert sleeps(sleep) == [0.125]


@pytest.mark.parametrize("status", (400, 404, 500, 502, 504))
def test_other_statuses_not_retried(sleep, status):
    provider = HTTPProvider(exception_retry_configuration=config())
    with patch(SYNC_POST, side_effect=http_error(status)) as post:
        with pytest.raises(HTTPError):
            provider.make_request(RPCEndpoint("eth_chainId"), [])
    assert post.call_count == 1
    assert not sleep.called


def test_legacy_status_behavior(sleep):
    provider = HTTPProvider(
        exception_retry_configuration=config(retry_status_codes=None)
    )
    with patch(SYNC_POST, side_effect=http_error(500)) as post:
        with pytest.raises(HTTPError):
            provider.make_request(RPCEndpoint("eth_chainId"), [])
    assert post.call_count == RETRY_COUNT


def test_timeouts_still_retried(sleep):
    provider = HTTPProvider(exception_retry_configuration=config())
    with patch(SYNC_POST, side_effect=Timeout) as post:
        with pytest.raises(Timeout):
            provider.make_request(RPCEndpoint("eth_chainId"), [])
    assert post.call_count == RETRY_COUNT


def test_status_error_outside_errors_not_retried(sleep):
    provider = HTTPProvider(exception_retry_configuration=config(errors=(Timeout,)))
    with patch(SYNC_POST, side_effect=http_error(429)) as post:
        with pytest.raises(HTTPError):
            provider.make_request(RPCEndpoint("eth_chainId"), [])
    assert post.call_count == 1


def test_retry_after_seconds(sleep):
    provider = HTTPProvider(exception_retry_configuration=config())
    error = http_error(429, {"Retry-After": "7"})
    with patch(SYNC_POST, side_effect=responder(error, result())):
        provider.make_request(RPCEndpoint("eth_chainId"), [])
    assert sleeps(sleep) == [7]


def test_retry_after_http_date(sleep):
    provider = HTTPProvider(exception_retry_configuration=config())
    when = datetime.now(timezone.utc) + timedelta(seconds=20)
    error = http_error(503, {"Retry-After": format_datetime(when, True)})
    with patch(SYNC_POST, side_effect=responder(error, result())):
        provider.make_request(RPCEndpoint("eth_chainId"), [])
    assert 18 < sleeps(sleep)[0] <= 20


def test_retry_after_capped_by_max_delay(sleep):
    provider = HTTPProvider(exception_retry_configuration=config(max_delay=5))
    error = http_error(429, {"Retry-After": "3600"})
    with patch(SYNC_POST, side_effect=responder(error, result())):
        provider.make_request(RPCEndpoint("eth_chainId"), [])
    assert sleeps(sleep) == [5]


def test_retry_after_ignored(sleep):
    cfg = config(respect_retry_after=False)
    provider = HTTPProvider(exception_retry_configuration=cfg)
    error = http_error(429, {"Retry-After": "7"})
    with patch(SYNC_POST, side_effect=responder(error, result())):
        provider.make_request(RPCEndpoint("eth_chainId"), [])
    assert sleeps(sleep) == [0.125]


def test_exhaustion(sleep):
    provider = HTTPProvider(exception_retry_configuration=config())
    with patch(SYNC_POST, side_effect=http_error(429, {"Retry-After": "1"})) as post:
        with pytest.raises(RetriesExhausted) as info:
            provider.make_request(RPCEndpoint("eth_getBalance"), [])

    error = info.value
    assert isinstance(error, Web3Exception)
    assert post.call_count == error.attempts == RETRY_COUNT
    assert error.method == "eth_getBalance"
    assert error.status_code == 429
    assert error.retry_after == 1.0
    assert isinstance(error.__cause__, HTTPError)
    assert "eth_getBalance got HTTP 429 on all 3 attempts" in str(error)
    assert len(sleep.call_args_list) == RETRY_COUNT - 1


@pytest.mark.parametrize("retries", (0, 1))
def test_single_attempt(sleep, retries):
    provider = HTTPProvider(exception_retry_configuration=config(retries=retries))
    with patch(SYNC_POST, side_effect=responder(result())):
        assert provider.make_request(RPCEndpoint("eth_chainId"), [])["result"] == "0x1"

    with patch(SYNC_POST, side_effect=http_error(429)) as post:
        with pytest.raises(RetriesExhausted) as info:
            provider.make_request(RPCEndpoint("eth_chainId"), [])
    assert post.call_count == info.value.attempts == 1
    assert not sleep.called


def test_wildcard_retries_any_method(sleep):
    provider = HTTPProvider(
        exception_retry_configuration=config(method_allowlist=["*"])
    )
    with patch(SYNC_POST, side_effect=responder(http_error(429), result())) as post:
        provider.make_request(RPCEndpoint("debug_traceTransaction"), [])
    assert post.call_count == 2


def test_batch_retried(sleep):
    provider = HTTPProvider(exception_retry_configuration=config())
    batch = [(RPCEndpoint("eth_chainId"), []), (RPCEndpoint("eth_blockNumber"), [])]
    with patch(SYNC_POST, side_effect=responder(http_error(503), result())) as post:
        responses = provider.make_batch_request(batch)
    assert post.call_count == 2
    assert [r["result"] for r in responses] == ["0x1", "0x1"]


def test_batch_with_non_allowlisted_method_not_retried(sleep):
    provider = HTTPProvider(exception_retry_configuration=config())
    batch = [(RPCEndpoint("eth_chainId"), []), (RPCEndpoint("eth_sendTransaction"), [])]
    with patch(SYNC_POST, side_effect=http_error(429)) as post:
        with pytest.raises(HTTPError):
            provider.make_batch_request(batch)
    assert post.call_count == 1


def test_batch_exhaustion(sleep):
    provider = HTTPProvider(exception_retry_configuration=config())
    batch = [(RPCEndpoint("eth_chainId"), []), (RPCEndpoint("eth_blockNumber"), [])]
    with patch(SYNC_POST, side_effect=http_error(429)):
        with pytest.raises(RetriesExhausted) as info:
            provider.make_batch_request(batch)
    assert info.value.method == ["eth_chainId", "eth_blockNumber"]


# -- eth_sendRawTransaction already known -- #


ALREADY_KNOWN_MESSAGES = (
    "already known",
    "AlreadyKnown",
    "Known transaction",
    f"known transaction: {RAW_TX_HASH[2:]}",
    "Transaction with the same hash was already imported.",
)
NOT_ALREADY_KNOWN_MESSAGES = (
    "nonce too low",
    "replacement transaction underpriced",
    "transaction already known by peer",
    f"known transaction: {'00' * 32}",
)


@pytest.mark.parametrize("message", ALREADY_KNOWN_MESSAGES)
def test_retried_send_already_known_is_success(sleep, message):
    provider = HTTPProvider(exception_retry_configuration=config())
    outcomes = (http_error(503), rpc_error(message))
    with patch(SYNC_POST, side_effect=responder(*outcomes)):
        response = provider.make_request(
            RPCEndpoint("eth_sendRawTransaction"), [RAW_TX]
        )
    assert response["result"] == RAW_TX_HASH
    assert "error" not in response


def test_retried_send_after_timeout_already_known_is_success(sleep):
    provider = HTTPProvider(exception_retry_configuration=config())
    with patch(SYNC_POST, side_effect=responder(Timeout(), rpc_error("already known"))):
        response = provider.make_request(
            RPCEndpoint("eth_sendRawTransaction"), [RAW_TX]
        )
    assert response["result"] == RAW_TX_HASH


def test_first_send_already_known_is_an_error():
    provider = HTTPProvider(exception_retry_configuration=config())
    with patch(SYNC_POST, side_effect=responder(rpc_error("already known"))):
        response = provider.make_request(
            RPCEndpoint("eth_sendRawTransaction"), [RAW_TX]
        )
    assert response["error"]["message"] == "already known"


@pytest.mark.parametrize("message", NOT_ALREADY_KNOWN_MESSAGES)
def test_retried_send_other_errors_unchanged(sleep, message):
    provider = HTTPProvider(exception_retry_configuration=config())
    with patch(SYNC_POST, side_effect=responder(http_error(503), rpc_error(message))):
        response = provider.make_request(
            RPCEndpoint("eth_sendRawTransaction"), [RAW_TX]
        )
    assert response["error"]["message"] == message


def test_retried_blob_send_already_known_unchanged(sleep):
    provider = HTTPProvider(exception_retry_configuration=config())
    blob_tx = "0x03" + "ab" * 40
    with patch(
        SYNC_POST, side_effect=responder(http_error(503), rpc_error("already known"))
    ):
        response = provider.make_request(
            RPCEndpoint("eth_sendRawTransaction"), [blob_tx]
        )
    assert response["error"]["message"] == "already known"


def test_retried_batch_send_already_known(sleep):
    provider = HTTPProvider(exception_retry_configuration=config())
    batch = [
        (RPCEndpoint("eth_sendRawTransaction"), [RAW_TX]),
        (RPCEndpoint("eth_sendRawTransaction"), ["0x02" + "cd" * 40]),
    ]

    def respond(request):
        first, second = request
        return [
            rpc_error("already known")(first),
            rpc_error("nonce too low")(second),
        ]

    with patch(SYNC_POST, side_effect=responder(http_error(503), respond)):
        responses = provider.make_batch_request(batch)
    assert responses[0]["result"] == RAW_TX_HASH
    assert responses[1]["error"]["message"] == "nonce too low"


# -- AsyncHTTPProvider -- #


@pytest.mark.asyncio
@pytest.mark.parametrize("status", (429, 503))
async def test_async_default_statuses_retried(async_sleep, status):
    provider = AsyncHTTPProvider(exception_retry_configuration=async_config())
    post = async_responder(client_error(status), result())
    with patch(ASYNC_POST, side_effect=post) as mock:
        response = await provider.make_request(RPCEndpoint("eth_chainId"), [])
    assert response["result"] == "0x1"
    assert mock.call_count == 2
    assert sleeps(async_sleep) == [0.125]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", (400, 500, 502, 504))
async def test_async_other_statuses_not_retried(async_sleep, status):
    provider = AsyncHTTPProvider(exception_retry_configuration=async_config())
    with patch(ASYNC_POST, side_effect=client_error(status)) as mock:
        with pytest.raises(aiohttp.ClientResponseError):
            await provider.make_request(RPCEndpoint("eth_chainId"), [])
    assert mock.call_count == 1


@pytest.mark.asyncio
async def test_async_retry_after_seconds_and_date(async_sleep):
    provider = AsyncHTTPProvider(exception_retry_configuration=async_config())
    when = datetime.now(timezone.utc) + timedelta(seconds=20)
    post = async_responder(
        client_error(429, {"Retry-After": "7"}),
        client_error(503, {"Retry-After": format_datetime(when, True)}),
        result(),
    )
    with patch(ASYNC_POST, side_effect=post):
        await provider.make_request(RPCEndpoint("eth_chainId"), [])
    first, second = sleeps(async_sleep)
    assert first == 7
    assert 18 < second <= 20


@pytest.mark.asyncio
async def test_async_retry_after_capped_by_max_delay(async_sleep):
    provider = AsyncHTTPProvider(
        exception_retry_configuration=async_config(max_delay=5)
    )
    post = async_responder(client_error(429, {"Retry-After": "3600"}), result())
    with patch(ASYNC_POST, side_effect=post):
        await provider.make_request(RPCEndpoint("eth_chainId"), [])
    assert sleeps(async_sleep) == [5]


@pytest.mark.asyncio
async def test_async_exhaustion(async_sleep):
    provider = AsyncHTTPProvider(exception_retry_configuration=async_config())
    with patch(ASYNC_POST, side_effect=client_error(503)) as mock:
        with pytest.raises(RetriesExhausted) as info:
            await provider.make_request(RPCEndpoint("eth_getBalance"), [])
    assert mock.call_count == info.value.attempts == RETRY_COUNT
    assert info.value.status_code == 503
    assert info.value.retry_after is None
    assert isinstance(info.value.__cause__, aiohttp.ClientResponseError)


@pytest.mark.asyncio
async def test_async_wildcard_and_batch(async_sleep):
    cfg = async_config(method_allowlist=["*"])
    provider = AsyncHTTPProvider(exception_retry_configuration=cfg)
    batch = [(RPCEndpoint("debug_traceTransaction"), []), (RPCEndpoint("foo_bar"), [])]
    post = async_responder(client_error(429), result())
    with patch(ASYNC_POST, side_effect=post) as mock:
        responses = await provider.make_batch_request(batch)
    assert mock.call_count == 2
    assert len(responses) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ALREADY_KNOWN_MESSAGES)
async def test_async_retried_send_already_known_is_success(async_sleep, message):
    provider = AsyncHTTPProvider(exception_retry_configuration=async_config())
    post = async_responder(client_error(503), rpc_error(message))
    with patch(ASYNC_POST, side_effect=post):
        response = await provider.make_request(
            RPCEndpoint("eth_sendRawTransaction"), [RAW_TX]
        )
    assert response["result"] == RAW_TX_HASH


# -- against a local server -- #


class _Server:
    def __init__(self, failures, status, retry_after):
        self.requests = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                server.requests.append(body)
                if len(server.requests) <= failures:
                    self.send_response(status)
                    self.send_header("Retry-After", retry_after)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                payload = json.dumps(result()(body)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.uri = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server_factory():
    servers = []

    def make(failures=2, status=429, retry_after="4"):
        servers.append(_Server(failures, status, retry_after))
        return servers[-1]

    yield make
    for server in servers:
        server.close()


def test_server_batch_honors_retry_after(server_factory, sleep):
    server = server_factory()
    provider = HTTPProvider(server.uri, exception_retry_configuration=config())
    batch = [(RPCEndpoint("eth_chainId"), []), (RPCEndpoint("eth_blockNumber"), [])]
    assert len(provider.make_batch_request(batch)) == 2
    assert len(server.requests) == 3
    assert sleeps(sleep) == [4, 4]


@pytest.mark.asyncio
async def test_async_server_batch_honors_retry_after(server_factory, async_sleep):
    when = datetime.now(timezone.utc) + timedelta(seconds=20)
    server = server_factory(status=503, retry_after=format_datetime(when, True))
    provider = AsyncHTTPProvider(
        server.uri, exception_retry_configuration=async_config()
    )
    batch = [(RPCEndpoint("eth_chainId"), []), (RPCEndpoint("eth_blockNumber"), [])]
    try:
        assert len(await provider.make_batch_request(batch)) == 2
    finally:
        await provider.disconnect()
    assert len(server.requests) == 3
    assert all(18 < delay <= 20 for delay in sleeps(async_sleep))


# -- defaults keep the legacy behavior -- #


@pytest.mark.parametrize("status", (400, 429, 500, 503))
def test_legacy_default_retries_every_status_and_raises_original(sleep, status):
    provider = HTTPProvider()
    error = http_error(status, {"Retry-After": "30"})
    with patch(SYNC_POST, side_effect=error) as post:
        with pytest.raises(HTTPError) as info:
            provider.make_request(RPCEndpoint("eth_chainId"), [])
    assert info.value is error
    assert post.call_count == 5
    assert sleeps(sleep) == [0.125, 0.25, 0.5, 1.0]


@pytest.mark.parametrize("error", (RequestsConnectionError, Timeout))
def test_legacy_default_retries_connection_errors_and_timeouts(sleep, error):
    with patch(SYNC_POST, side_effect=error) as post:
        with pytest.raises(error):
            HTTPProvider().make_request(RPCEndpoint("eth_chainId"), [])
    assert post.call_count == 5


def test_legacy_retries_below_one_makes_one_attempt(sleep):
    provider = HTTPProvider(exception_retry_configuration=legacy_config(retries=0))
    with patch(SYNC_POST, side_effect=http_error(429)) as post:
        with pytest.raises(HTTPError):
            provider.make_request(RPCEndpoint("eth_chainId"), [])
    assert post.call_count == 1


def test_legacy_default_send_raw_transaction_error_is_not_rewritten(sleep):
    provider = HTTPProvider(exception_retry_configuration=legacy_config())
    outcomes = (http_error(503), rpc_error("already known"))
    with patch(SYNC_POST, side_effect=responder(*outcomes)):
        response = provider.make_request(
            RPCEndpoint("eth_sendRawTransaction"), [RAW_TX]
        )
    assert response["error"]["message"] == "already known"


def test_already_known_flag_off_with_rate_limit_handling(sleep):
    provider = HTTPProvider(
        exception_retry_configuration=config(already_known_is_success=False)
    )
    outcomes = (http_error(503), rpc_error("already known"))
    with patch(SYNC_POST, side_effect=responder(*outcomes)):
        response = provider.make_request(
            RPCEndpoint("eth_sendRawTransaction"), [RAW_TX]
        )
    assert response["error"]["message"] == "already known"


def test_legacy_batch_retried_on_errors_that_raise_anyway(sleep):
    provider = HTTPProvider(exception_retry_configuration=legacy_config())
    batch = [(RPCEndpoint("eth_chainId"), []), (RPCEndpoint("eth_blockNumber"), [])]
    with patch(SYNC_POST, side_effect=responder(http_error(500), result())) as post:
        assert len(provider.make_batch_request(batch)) == 2
    assert post.call_count == 2

    with patch(SYNC_POST, side_effect=http_error(500)) as post:
        with pytest.raises(HTTPError):
            provider.make_batch_request(batch)
    assert post.call_count == RETRY_COUNT


@pytest.mark.asyncio
@pytest.mark.parametrize("status", (400, 429, 500, 503))
async def test_async_legacy_default_retries_every_status_and_raises_original(
    async_sleep, status
):
    provider = AsyncHTTPProvider()
    error = client_error(status, {"Retry-After": "30"})
    with patch(ASYNC_POST, side_effect=error) as mock:
        with pytest.raises(aiohttp.ClientResponseError) as info:
            await provider.make_request(RPCEndpoint("eth_chainId"), [])
    assert info.value is error
    assert mock.call_count == 5
    assert sleeps(async_sleep) == [0.125, 0.25, 0.5, 1.0]


@pytest.mark.asyncio
async def test_async_legacy_batch_and_send_raw_transaction(async_sleep):
    provider = AsyncHTTPProvider(
        exception_retry_configuration=legacy_config(errors=(aiohttp.ClientError,))
    )
    batch = [(RPCEndpoint("eth_chainId"), []), (RPCEndpoint("eth_blockNumber"), [])]
    post = async_responder(client_error(500), result())
    with patch(ASYNC_POST, side_effect=post) as mock:
        assert len(await provider.make_batch_request(batch)) == 2
    assert mock.call_count == 2

    post = async_responder(client_error(503), rpc_error("already known"))
    with patch(ASYNC_POST, side_effect=post):
        response = await provider.make_request(
            RPCEndpoint("eth_sendRawTransaction"), [RAW_TX]
        )
    assert response["error"]["message"] == "already known"
