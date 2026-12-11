import decimal

import pytest

from web3 import Web3


def test_to_wei_rejects_a_fraction_of_one_wei() -> None:
    with pytest.raises(ValueError, match="integer number of wei"):
        Web3.to_wei(1.5, "wei")
    with pytest.raises(ValueError, match="integer number of wei"):
        Web3.to_wei(decimal.Decimal("0.00000000015"), "gwei")


def test_to_wei_accepts_whole_wei() -> None:
    assert Web3.to_wei(1, "wei") == 1
    assert Web3.to_wei(decimal.Decimal("2"), "wei") == 2
    assert Web3.to_wei(1, "gwei") == 10**9
    assert Web3.to_wei(decimal.Decimal("1.5"), "ether") == 15 * 10**17