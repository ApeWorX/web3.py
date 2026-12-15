import pytest

from eth_abi.codec import (
    ABICodec,
)
from eth_abi.registry import (
    registry as default_registry,
)

from web3._utils.abi import (
    abi_decoded_namedtuple_factory,
    named_tree,
    recursive_dict_to_namedtuple,
)
from web3.exceptions import (
    MismatchedABI,
)
from web3.utils import (
    check_if_arguments_can_be_encoded,
)

from .test_abi import (
    FUNCTION_ABI,
)

full_abi_inputs = FUNCTION_ABI["inputs"]
full_values = (
    (1, [2, 3, 4], [(5, 6), (7, 8), (9, 10)]),  # Value for s
    (11, 12),  # Value for t
    13,  # Value for a
    [[(14, 15), (16, 17)], [(18, 19)]],  # Value for b
)


def test_named_arguments_decode():
    decoded = named_tree(full_abi_inputs, full_values)
    data = recursive_dict_to_namedtuple(decoded)
    assert data == full_values
    assert data.s.c[2].y == 10
    assert data.t.x == 11
    assert data.a == 13


short_abi_inputs_with_disallowed_names = [
    {
        "components": [
            {"name": "from", "type": "uint256"},
            {"name": "to", "type": "uint256[]"},
            {
                "components": [
                    {"name": "_x", "type": "uint256"},
                    {"name": "_y", "type": "uint256"},
                ],
                "name": "c",
                "type": "tuple[]",
            },
        ],
        "name": "s",
        "type": "tuple",
    },
]

short_values = ((1, [2, 3, 4], [(5, 6), (7, 8), (9, 10)]),)


def test_named_arguments_decode_rename():
    decoded = named_tree(short_abi_inputs_with_disallowed_names, short_values)
    data = recursive_dict_to_namedtuple(decoded)
    assert data == short_values
    assert data._fields == ("s",)

    # python keyword "from" renamed to "_0"
    assert data.s._fields == ("_0", "to", "c")

    # field names starting with "_" - "_x" and "_y" - renamed to "_0" and "_1"
    assert data.s.c[0]._fields == ("_0", "_1")
    assert data.s.c[2]._1 == 10
    assert data.s.to[1] == 3


@pytest.mark.parametrize(
    "values",
    (
        ((1, [2, 3, 4], [(5,), (7, 8), (9, 10)]),),
        ((1, [2, 3, 4], [(5, 6, 11), (7, 8), (9, 10)]),),
        ((1, [(5, 6), (7, 8), (9, 10)]),),
    ),
)
def test_named_arguments_decode_with_misshapen_inputs(values):
    with pytest.raises(MismatchedABI):
        named_tree(short_abi_inputs_with_disallowed_names, values)


def test_namedtuples_encodable():
    registry = default_registry.copy()
    codec = ABICodec(registry)
    kwargs = named_tree(full_abi_inputs, full_values)
    args = recursive_dict_to_namedtuple(kwargs)
    assert check_if_arguments_can_be_encoded(
        FUNCTION_ABI, *(), **kwargs, abi_codec=codec
    )
    assert check_if_arguments_can_be_encoded(FUNCTION_ABI, *args, **{}, abi_codec=codec)


def test_ABIDecodedNamedTuple():
    item = abi_decoded_namedtuple_factory(["a", "b", "c"])([1, 2, 3])
    assert type(item)(item) == item == (1, 2, 3)
    assert item.c == 3

    expected_asdict = {"a": 1, "b": 2, "c": 3}
    assert item._asdict() == expected_asdict


def test_named_tree_keeps_unique_non_empty_names():
    abi = [
        {"name": "from", "type": "uint256"},
        {"name": "to", "type": "uint256"},
        {"name": "_x", "type": "uint256"},
    ]
    decoded = named_tree(abi, (1, 2, 3))
    assert list(decoded) == ["from", "to", "_x"]
    assert tuple(decoded.values()) == (1, 2, 3)

    data = recursive_dict_to_namedtuple(decoded)
    assert data == (1, 2, 3)
    # keyword and underscore names are still renamed by namedtuple, not here
    assert data._fields == ("_0", "to", "_2")


def test_named_tree_disambiguates_unnamed_outputs():
    # cDAI getAccountSnapshot(address): four unnamed uint256 outputs
    abi = [
        {"name": "", "type": "uint256"},
        {"name": "", "type": "uint256"},
        {"name": "", "type": "uint256"},
        {"name": "", "type": "uint256"},
    ]
    values = (0, 0, 0, 250692566992581653284453820)
    decoded = named_tree(abi, values)
    assert list(decoded) == ["_0", "_1", "_2", "_3"]
    assert tuple(decoded.values()) == values

    data = recursive_dict_to_namedtuple(decoded)
    assert data == values
    assert len(data) == 4
    assert data._fields == ("_0", "_1", "_2", "_3")
    assert data._3 == values[-1]


def test_named_tree_disambiguates_duplicate_names():
    abi = [
        {"name": "value", "type": "uint256"},
        {"name": "value", "type": "uint256"},
        {"name": "other", "type": "uint256"},
    ]
    decoded = named_tree(abi, (1, 2, 3))
    # Every repeat is renamed. "value" is not kept for the first field.
    assert list(decoded) == ["_0", "_1", "other"]
    assert tuple(decoded.values()) == (1, 2, 3)

    data = recursive_dict_to_namedtuple(decoded)
    assert data == (1, 2, 3)
    assert data._fields == ("_0", "_1", "other")
    assert data._0 == 1
    assert data._1 == 2


def test_named_tree_does_not_reuse_a_reserved_positional_name():
    # The real `_0` parameter is reserved, so the empty names take later keys.
    abi = [
        {"name": "", "type": "uint256"},
        {"name": "", "type": "uint256"},
        {"name": "_0", "type": "uint256"},
    ]
    decoded = named_tree(abi, (1, 2, 3))
    assert list(decoded) == ["_1", "_2", "_0"]
    assert tuple(decoded.values()) == (1, 2, 3)
    assert decoded["_0"] == 3


def test_named_tree_disambiguates_unnamed_tuple_components():
    abi = [
        {
            "components": [
                {"name": "", "type": "uint256"},
                {"name": "", "type": "uint256"},
            ],
            "name": "snapshot",
            "type": "tuple",
        }
    ]
    decoded = named_tree(abi, ((5, 6),))
    assert decoded == {"snapshot": {"_0": 5, "_1": 6}}

    data = recursive_dict_to_namedtuple(decoded)
    assert data.snapshot == (5, 6)
    assert data.snapshot._fields == ("_0", "_1")


def test_named_tree_single_unnamed_output_stays_one_field():
    decoded = named_tree([{"name": "", "type": "uint256"}], (7,))
    assert decoded == {"": 7}
    data = recursive_dict_to_namedtuple(decoded)
    assert len(data) == 1
    assert data[0] == 7
    assert data._fields == ("_0",)


def test_named_tree_skips_a_later_reserved_positional_name():
    abi = [
        {"name": "", "type": "uint256"},
        {"name": "", "type": "uint256"},
        {"name": "_1", "type": "uint256"},
    ]
    decoded = named_tree(abi, (1, 2, 3))
    assert decoded == {"_0": 1, "_2": 2, "_1": 3}
