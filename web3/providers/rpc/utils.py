from collections.abc import (
    Mapping,
    Sequence,
)
from datetime import (
    datetime,
    timezone,
)
from email.utils import (
    parsedate_to_datetime,
)
import json
import math
import random
import re
from typing import (
    Any,
)

from eth_utils import (
    decode_hex,
    keccak,
    to_hex,
)
from pydantic import (
    BaseModel,
    model_validator,
)

from web3.exceptions import (
    RetriesExhausted,
    Web3ValueError,
)
from web3.types import (
    RPCEndpoint,
)

REQUEST_RETRY_ALLOWLIST = [
    "admin",
    "net",
    "txpool",
    "testing",
    "evm",
    "eth_protocolVersion",
    "eth_syncing",
    "eth_chainId",
    "eth_gasPrice",
    "eth_accounts",
    "eth_blockNumber",
    "eth_getBalance",
    "eth_getStorageAt",
    "eth_getProof",
    "eth_getCode",
    "eth_getBlockByNumber",
    "eth_getBlockByHash",
    "eth_getBlockTransactionCountByNumber",
    "eth_getBlockTransactionCountByHash",
    "eth_getUncleCountByBlockNumber",
    "eth_getUncleCountByBlockHash",
    "eth_getTransactionByHash",
    "eth_getTransactionByBlockHashAndIndex",
    "eth_getTransactionByBlockNumberAndIndex",
    "eth_getTransactionReceipt",
    "eth_getTransactionCount",
    "eth_getRawTransactionByHash",
    "eth_call",
    "eth_estimateGas",
    "eth_createAccessList",
    "eth_maxPriorityFeePerGas",
    "eth_newBlockFilter",
    "eth_newPendingTransactionFilter",
    "eth_newFilter",
    "eth_getFilterChanges",
    "eth_getFilterLogs",
    "eth_getLogs",
    "eth_uninstallFilter",
    "eth_getCompilers",
    "eth_getWork",
    "eth_sign",
    "eth_signTypedData",
    "eth_sendRawTransaction",
]

DEFAULT_RETRY_STATUS_CODES: tuple[int, ...] = (429, 503)
"""429 Too Many Requests and 503 Service Unavailable."""

DEFAULT_MAX_DELAY = 30.0
"""Seconds. Matches the default HTTP request timeout."""

DEFAULT_JITTER = 0.25
"""Seconds. Used by ``ExceptionRetryConfiguration.with_rate_limit_handling``."""

# Messages nodes return when they already hold a transaction, matched against the
# whole (lowercased, stripped) error message: geth/reth/erigon ("already known"),
# older geth ("known transaction: <hash>"), Besu ("known transaction"), Nethermind
# ("alreadyknown") and OpenEthereum ("transaction with the same hash was already
# imported.").
ALREADY_KNOWN_TRANSACTION_ERROR = re.compile(
    r"already known"
    r"|alreadyknown"
    r"|known transaction(?:: (?:0x)?(?P<hash>[0-9a-f]{64}))?"
    r"|transaction with the same hash was already imported\.?"
)

_BLOB_TRANSACTION_TYPE = 0x03


def check_if_retry_on_failure(
    method: RPCEndpoint,
    allowlist: Sequence[str] = None,
) -> bool:
    if allowlist is None:
        allowlist = REQUEST_RETRY_ALLOWLIST

    return "*" in allowlist or method in allowlist or method.split("_")[0] in allowlist


def get_status_and_headers(error: BaseException) -> tuple[int | None, Any]:
    """
    The HTTP status and response headers carried by a ``requests.HTTPError``
    or an ``aiohttp.ClientResponseError``, else ``(None, None)``.
    """
    if (response := getattr(error, "response", None)) is not None:
        status = getattr(response, "status_code", None)
        headers = getattr(response, "headers", None)
    else:
        status = getattr(error, "status", None)
        headers = getattr(error, "headers", None)

    return (status, headers) if isinstance(status, int) else (None, None)


def parse_retry_after(headers: Mapping[str, Any] | None) -> float | None:
    """
    Seconds requested by a ``Retry-After`` header (delta-seconds or HTTP-date).
    ``headers`` must be case-insensitive, as requests' and aiohttp's are.
    """
    value = headers.get("Retry-After") if headers else None
    if value is None:
        return None

    value = str(value).strip()
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return None

        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)

        seconds = (when - datetime.now(timezone.utc)).total_seconds()

    return max(0.0, seconds) if math.isfinite(seconds) else None


def resolve_already_known_transactions(request_data: bytes, response: bytes) -> bytes:
    """
    Turn "already known" errors for ``eth_sendRawTransaction`` into the hash of the
    raw transaction. Only call this for a response to a retried request: the node
    holding the transaction means an earlier attempt reached it.
    """
    try:
        requests = json.loads(request_data)
        responses = json.loads(response)
    except ValueError:
        return response

    is_batch = isinstance(requests, list)
    if not is_batch:
        requests, responses = [requests], [responses]

    if not isinstance(responses, list):
        # A single error for a whole batch.
        return response

    requests_by_id = {
        request.get("id"): request for request in requests if isinstance(request, dict)
    }
    changed = False
    for index, item in enumerate(responses):
        if not isinstance(item, dict) or not isinstance(item.get("error"), dict):
            continue

        request = requests_by_id.get(item.get("id"))
        if (
            request is None
            or request.get("method") != "eth_sendRawTransaction"
            or (tx_hash := _get_already_known_hash(request, item["error"])) is None
        ):
            continue

        responses[index] = {
            "jsonrpc": item.get("jsonrpc", "2.0"),
            "id": item.get("id"),
            "result": tx_hash,
        }
        changed = True

    if not changed:
        return response

    return json.dumps(responses if is_batch else responses[0]).encode()


def _get_already_known_hash(
    request: dict[str, Any], error: dict[str, Any]
) -> str | None:
    message = error.get("message")
    params = request.get("params")
    if not isinstance(message, str) or not isinstance(params, list) or not params:
        return None

    if not (
        match := ALREADY_KNOWN_TRANSACTION_ERROR.fullmatch(message.strip().lower())
    ):
        return None

    try:
        raw_transaction = decode_hex(params[0])
    except (TypeError, ValueError):
        return None

    if not raw_transaction or raw_transaction[0] == _BLOB_TRANSACTION_TYPE:
        # Blob transactions are sent with their sidecar, which is not part of the hash.
        return None

    tx_hash = to_hex(keccak(raw_transaction))
    if (reported := match.group("hash")) is not None and reported != tx_hash[2:]:
        return None

    return tx_hash


class ExceptionRetryConfiguration(BaseModel):
    """
    How HTTP providers retry failed requests. See the "Retry Requests for HTTP
    Providers" docs for the meaning and defaults of each field. The defaults keep the
    behavior from before the status, delay and known-transaction fields existed.
    """

    errors: Sequence[type[BaseException]]
    retries: int
    backoff_factor: float
    method_allowlist: Sequence[str]
    retry_status_codes: Sequence[int] | None
    respect_retry_after: bool
    max_delay: float | None
    jitter: float
    backoff_multiplier: float
    already_known_is_success: bool

    def __init__(
        self,
        errors: Sequence[type[BaseException]] = None,
        retries: int = 5,
        backoff_factor: float = 0.125,
        method_allowlist: Sequence[str] = None,
        *,
        retry_status_codes: Sequence[int] | None = None,
        respect_retry_after: bool = False,
        max_delay: float | None = None,
        jitter: float = 0.0,
        backoff_multiplier: float = 2.0,
        already_known_is_success: bool = False,
    ):
        super().__init__(
            errors=errors,
            retries=retries,
            backoff_factor=backoff_factor,
            method_allowlist=method_allowlist or REQUEST_RETRY_ALLOWLIST,
            retry_status_codes=retry_status_codes,
            respect_retry_after=respect_retry_after,
            max_delay=max_delay,
            jitter=jitter,
            backoff_multiplier=backoff_multiplier,
            already_known_is_success=already_known_is_success,
        )

    @classmethod
    def with_rate_limit_handling(
        cls, errors: Sequence[type[BaseException]], **kwargs: Any
    ) -> "ExceptionRetryConfiguration":
        """
        Opt in to rate-limit handling: retry 429/503, honor ``Retry-After`` up to
        ``DEFAULT_MAX_DELAY``, add jitter, and treat "already known" as success for a
        retried ``eth_sendRawTransaction``. ``kwargs`` override any field.
        """
        kwargs.setdefault("retry_status_codes", DEFAULT_RETRY_STATUS_CODES)
        kwargs.setdefault("respect_retry_after", True)
        kwargs.setdefault("max_delay", DEFAULT_MAX_DELAY)
        kwargs.setdefault("jitter", DEFAULT_JITTER)
        kwargs.setdefault("already_known_is_success", True)
        return cls(errors=errors, **kwargs)

    @model_validator(mode="after")
    def _validate_delays(self) -> "ExceptionRetryConfiguration":
        if self.backoff_multiplier < 1:
            raise Web3ValueError("backoff_multiplier must be at least 1")
        if self.jitter < 0:
            raise Web3ValueError("jitter must not be negative")
        if self.max_delay is not None and self.max_delay < 0:
            raise Web3ValueError("max_delay must not be negative")
        if self.respect_retry_after and self.max_delay is None:
            raise Web3ValueError("respect_retry_after requires a max_delay")
        return self

    @property
    def attempts(self) -> int:
        """Total attempts per request; ``retries`` below 1 still makes one."""
        return max(self.retries, 1)

    def should_retry(self, error: BaseException) -> bool:
        if not isinstance(error, tuple(self.errors)):
            return False

        status, _ = get_status_and_headers(error)
        return (
            status is None
            or self.retry_status_codes is None
            or status in self.retry_status_codes
        )

    def get_delay(self, attempt: int, retry_after: float | None = None) -> float:
        """
        Seconds to wait after failed attempt ``attempt`` (0-based). Jitter is added
        after the ``max_delay`` cap.
        """
        delay = self.backoff_factor * self.backoff_multiplier**attempt
        if self.max_delay is not None:
            delay = min(delay, self.max_delay)

        if self.respect_retry_after and retry_after is not None:
            delay = max(delay, retry_after)
            if self.max_delay is not None:
                delay = min(delay, self.max_delay)

        return delay + random.uniform(0, self.jitter) if self.jitter else delay

    def get_retry_after(self, error: BaseException) -> float | None:
        if not self.respect_retry_after:
            return None

        _, headers = get_status_and_headers(error)
        return parse_retry_after(headers)

    def exhausted(
        self, error: BaseException, methods: Sequence[RPCEndpoint]
    ) -> BaseException:
        """
        The exception to raise once all attempts failed: ``RetriesExhausted`` for a
        status in ``retry_status_codes``, otherwise the original error.
        """
        status, headers = get_status_and_headers(error)
        if status is None or self.retry_status_codes is None:
            return error

        method: str | list[str] = methods[0] if len(methods) == 1 else list(methods)
        retry_after = parse_retry_after(headers)
        message = f"{method} got HTTP {status} on all {self.attempts} attempts" + (
            f" (Retry-After: {retry_after:g}s)" if retry_after is not None else ""
        )
        return RetriesExhausted(
            message,
            attempts=self.attempts,
            method=method,
            status_code=status,
            retry_after=retry_after,
        )
