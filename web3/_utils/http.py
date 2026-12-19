from urllib.parse import (
    urlsplit,
)

DEFAULT_HTTP_TIMEOUT = 30.0


def construct_user_agent(
    module: str,
    class_name: str,
) -> str:
    from web3 import (
        __version__ as web3_version,
    )

    return f"web3.py/{web3_version}/{module}.{class_name}"


def redact_uri_credentials(uri: str) -> str:
    """
    Replace any ``user:password@`` part of a URI with ``***@`` so the URI can
    be logged or put in an error message without exposing the credentials.
    """
    try:
        netloc = urlsplit(uri).netloc
    except ValueError:
        return uri
    if "@" not in netloc:
        return uri
    host = netloc.rpartition("@")[2]
    return uri.replace(netloc, f"***@{host}", 1)
