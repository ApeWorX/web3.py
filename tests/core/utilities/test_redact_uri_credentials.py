import pytest

from web3._utils.http import (
    redact_uri_credentials,
)


@pytest.mark.parametrize(
    "uri,expected",
    (
        (
            "https://user:s3cr3t@node.example/v3/abc",
            "https://***@node.example/v3/abc",
        ),
        ("wss://:s3cr3t@node.example:8546/ws", "wss://***@node.example:8546/ws"),
        ("wss://s3cr3t@node.example/ws", "wss://***@node.example/ws"),
        ("http://u:p@[::1]:8545", "http://***@[::1]:8545"),
        ("https://node.example/v3/abc", "https://node.example/v3/abc"),
        ("http://127.0.0.1:8545", "http://127.0.0.1:8545"),
        ("https://node.example/path/user@example.com", None),
        ("/tmp/geth.ipc", None),
        ("\\\\.\\pipe\\geth.ipc", None),
        ("http://[invalid", None),
    ),
)
def test_redact_uri_credentials(uri, expected):
    assert redact_uri_credentials(uri) == (uri if expected is None else expected)
