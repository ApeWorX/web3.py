import pytest
from unittest.mock import (
    AsyncMock,
    patch,
)

from aiohttp import (
    ClientSession,
)

from web3 import (
    AsyncWeb3,
    __version__ as web3py_version,
)
from web3.eth import (
    AsyncEth,
)
from web3.exceptions import (
    ProviderConnectionError,
    Web3RPCError,
    Web3ValueError,
)
from web3.geth import (
    AsyncGeth,
    AsyncGethAdmin,
    AsyncGethTxPool,
)
from web3.middleware import (
    AttributeDictMiddleware,
    BufferedGasEstimateMiddleware,
    ENSNameToAddressMiddleware,
    GasPriceStrategyMiddleware,
    ValidationMiddleware,
)
from web3.net import (
    AsyncNet,
)
from web3.providers.rpc import (
    AsyncHTTPProvider,
)

URI = "http://mynode.local:8545"


@pytest.mark.asyncio
async def test_async_no_args() -> None:
    provider = AsyncHTTPProvider()
    w3 = AsyncWeb3(provider)
    assert w3.manager.provider == provider
    assert w3.manager.provider.is_async
    assert not await w3.is_connected()
    with pytest.raises(ProviderConnectionError):
        await w3.is_connected(show_traceback=True)
    for cached_items in provider._request_session_manager.session_cache.items():
        cache_key, session = cached_items
        await session.close()


def test_init_kwargs():
    provider = AsyncHTTPProvider(endpoint_uri=URI, request_kwargs={"timeout": 60})
    w3 = AsyncWeb3(provider)
    assert w3.manager.provider == provider


def test_web3_with_async_http_provider_has_default_middleware_and_modules() -> None:
    async_w3 = AsyncWeb3(AsyncHTTPProvider(endpoint_uri=URI))

    # assert default modules

    assert isinstance(async_w3.eth, AsyncEth)
    assert isinstance(async_w3.net, AsyncNet)
    assert isinstance(async_w3.geth, AsyncGeth)
    assert isinstance(async_w3.geth.admin, AsyncGethAdmin)
    assert isinstance(async_w3.geth.txpool, AsyncGethTxPool)

    # assert default middleware

    # the following length check should fail and will need to be added to once more
    # async middleware are added to the defaults
    assert len(async_w3.middleware_onion.middleware) == 5

    assert (
        async_w3.middleware_onion.get("gas_price_strategy")
        == GasPriceStrategyMiddleware
    )
    assert (
        async_w3.middleware_onion.get("ens_name_to_address")
        == ENSNameToAddressMiddleware
    )
    assert async_w3.middleware_onion.get("attrdict") == AttributeDictMiddleware
    assert async_w3.middleware_onion.get("validation") == ValidationMiddleware
    assert (
        async_w3.middleware_onion.get("gas_estimate") == BufferedGasEstimateMiddleware
    )


@pytest.mark.asyncio
async def test_async_user_provided_session() -> None:
    session = ClientSession()
    provider = AsyncHTTPProvider(endpoint_uri=URI)
    cached_session = await provider.cache_async_session(session)
    assert len(provider._request_session_manager.session_cache) == 1
    assert cached_session == session
    await session.close()


@pytest.mark.parametrize("provider", (AsyncHTTPProvider(), AsyncHTTPProvider))
def test_get_request_headers(provider):
    headers = provider.get_request_headers()
    assert len(headers) == 2
    assert headers["Content-Type"] == "application/json"
    assert (
        headers["User-Agent"] == f"web3.py/{web3py_version}/"
        f"{AsyncHTTPProvider.__module__}.{AsyncHTTPProvider.__qualname__}"
    )


@patch(
    "web3._utils.http_session_manager.HTTPSessionManager.async_make_post_request",
    new_callable=AsyncMock,
)
@pytest.mark.asyncio
async def test_async_http_empty_batch_response(mock_async_post):
    mock_async_post.return_value = (
        b'{"jsonrpc":"2.0","id":null,"error":{"code":-32600,"message":"empty batch"}}'
    )
    async_w3 = AsyncWeb3(AsyncHTTPProvider())
    async with async_w3.batch_requests() as batch:
        with pytest.raises(Web3RPCError, match="empty batch"):
            await batch.async_execute()

    assert not async_w3.provider._is_batching


@pytest.mark.asyncio
@patch(
    "web3._utils.http_session_manager.HTTPSessionManager.async_make_post_request",
    new_callable=AsyncMock,
    return_value=b'{"jsonrpc":"2.0","id":0,"error":{"code":-32000,"message":"boom"}}',
)
async def test_direct_async_batch_execute_error_resets_batching_and_stale_cancel_is_safe(
    mock_post,
):
    async_w3 = AsyncWeb3(AsyncHTTPProvider())
    batch = async_w3.batch_requests()
    batch.add(async_w3.eth.block_number)
    with pytest.raises(Web3RPCError, match="boom"):
        await batch.async_execute()

    assert not async_w3.provider._is_batching

    fresh_batch = async_w3.batch_requests()
    batch.cancel()
    assert async_w3.provider._is_batching
    assert async_w3.provider._batching_context.get() is fresh_batch
    coro = async_w3.eth.block_number
    try:
        with pytest.raises(Web3ValueError, match="already been executed or cancelled"):
            batch.add(coro)
    finally:
        coro.close()
    fresh_batch.cancel()
    assert not async_w3.provider._is_batching
