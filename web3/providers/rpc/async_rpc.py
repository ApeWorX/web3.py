import asyncio
from collections.abc import (
    Iterable,
    Sequence,
)
import logging
from typing import (
    Any,
    cast,
)

from aiohttp import (
    ClientError,
    ClientSession,
)
from eth_typing import (
    URI,
)
from eth_utils import (
    combomethod,
    to_dict,
)

from web3._utils.empty import (
    Empty,
    empty,
)
from web3._utils.http import (
    construct_user_agent,
)
from web3.types import (
    RPCEndpoint,
    RPCResponse,
)

from ..._utils.batching import (
    sort_batch_response_by_response_ids,
)
from ..._utils.caching import (
    async_handle_request_caching,
)
from ..._utils.http_session_manager import (
    HTTPSessionManager,
)
from ..async_base import (
    AsyncJSONBaseProvider,
)
from .utils import (
    ExceptionRetryConfiguration,
    check_if_retry_on_failure,
    resolve_already_known_transactions,
)


class AsyncHTTPProvider(AsyncJSONBaseProvider):
    logger = logging.getLogger("web3.providers.AsyncHTTPProvider")
    endpoint_uri = None
    _request_kwargs = None

    def __init__(
        self,
        endpoint_uri: URI | str | None = None,
        request_kwargs: Any | None = None,
        exception_retry_configuration: None
        | (ExceptionRetryConfiguration | Empty) = empty,
        **kwargs: Any,
    ) -> None:
        self._request_session_manager = HTTPSessionManager()

        if endpoint_uri is None:
            self.endpoint_uri = (
                self._request_session_manager.get_default_http_endpoint()
            )
        else:
            self.endpoint_uri = URI(endpoint_uri)

        self._request_kwargs = request_kwargs or {}
        self._exception_retry_configuration = exception_retry_configuration

        super().__init__(**kwargs)

    async def cache_async_session(self, session: ClientSession) -> ClientSession:
        return await self._request_session_manager.async_cache_and_return_session(
            self.endpoint_uri, session
        )

    def __str__(self) -> str:
        return f"RPC connection {self.endpoint_uri}"

    @property
    def exception_retry_configuration(self) -> ExceptionRetryConfiguration:
        if isinstance(self._exception_retry_configuration, Empty):
            self._exception_retry_configuration = ExceptionRetryConfiguration(
                errors=(ClientError, TimeoutError)
            )
        return self._exception_retry_configuration

    @exception_retry_configuration.setter
    def exception_retry_configuration(
        self, value: ExceptionRetryConfiguration | Empty
    ) -> None:
        self._exception_retry_configuration = value

    @to_dict
    def get_request_kwargs(self) -> Iterable[tuple[str, Any]]:
        if "headers" not in self._request_kwargs:
            yield "headers", self.get_request_headers()
        yield from self._request_kwargs.items()

    @combomethod
    def get_request_headers(cls) -> dict[str, str]:
        if isinstance(cls, AsyncHTTPProvider):
            cls_name = cls.__class__.__name__
        else:
            cls_name = cls.__name__
        module = cls.__module__

        return {
            "Content-Type": "application/json",
            "User-Agent": construct_user_agent(module, cls_name),
        }

    async def _make_request(self, method: RPCEndpoint, request_data: bytes) -> bytes:
        """
        Make the request, retrying per ``exception_retry_configuration`` (no retries
        when it is ``None``).
        """
        return await self._make_request_with_retry([method], request_data)

    async def _make_request_with_retry(
        self, methods: Sequence[RPCEndpoint], request_data: bytes
    ) -> bytes:
        config = self.exception_retry_configuration
        if config is None or not all(
            check_if_retry_on_failure(method, config.method_allowlist)
            for method in methods
        ):
            return await self._request_session_manager.async_make_post_request(
                self.endpoint_uri, request_data, **self.get_request_kwargs()
            )

        attempt = 0
        while True:
            try:
                response = await self._request_session_manager.async_make_post_request(
                    self.endpoint_uri, request_data, **self.get_request_kwargs()
                )
            except tuple(config.errors) as error:
                if not config.should_retry(error):
                    raise

                if attempt >= config.attempts - 1:
                    if (exhausted := config.exhausted(error, methods)) is error:
                        raise

                    raise exhausted from error

                delay = config.get_delay(attempt, config.get_retry_after(error))
                self.logger.debug(
                    "Retrying request in %.2fs (attempt %d/%d) after: %r",
                    delay,
                    attempt + 2,
                    config.attempts,
                    error,
                )
                await asyncio.sleep(delay)
                attempt += 1
                continue

            if (
                attempt
                and config.already_known_is_success
                and "eth_sendRawTransaction" in methods
            ):
                # The node may have accepted the transaction on a failed attempt.
                return resolve_already_known_transactions(request_data, response)

            return response

    @async_handle_request_caching
    async def make_request(self, method: RPCEndpoint, params: Any) -> RPCResponse:
        self.logger.debug(
            "Making request HTTP. URI: %s, Method: %s", self.endpoint_uri, method
        )
        request_data = self.encode_rpc_request(method, params)
        raw_response = await self._make_request(method, request_data)
        response = self.decode_rpc_response(raw_response)
        self.logger.debug(
            "Getting response HTTP. URI: %s, Method: %s, Response: %s",
            self.endpoint_uri,
            method,
            response,
        )
        return response

    async def make_batch_request(
        self, batch_requests: list[tuple[RPCEndpoint, Any]]
    ) -> list[RPCResponse] | RPCResponse:
        self.logger.debug("Making batch request HTTP - uri: `%s`", self.endpoint_uri)
        request_data = self.encode_batch_rpc_request(batch_requests)
        raw_response = await self._make_request_with_retry(
            [method for method, _ in batch_requests], request_data
        )
        self.logger.debug("Received batch response HTTP.")
        response = self.decode_rpc_response(raw_response)
        if not isinstance(response, list):
            # RPC errors return only one response with the error object
            return response
        return sort_batch_response_by_response_ids(
            cast(list[RPCResponse], sort_batch_response_by_response_ids(response))
        )

    async def disconnect(self) -> None:
        cache = self._request_session_manager.session_cache
        for _, session in cache.items():
            await session.close()
        cache.clear()

        self.logger.info("Successfully disconnected from: %s", self.endpoint_uri)
