import pytest
import json

from eth_utils import (
    abi_to_signature,
    decode_hex,
    filter_abi_by_type,
    get_abi_input_names,
    get_abi_input_types,
)

from web3._utils.abi import (
    get_name_from_abi_element_identifier,
)
from web3.contract import (
    Contract,
)
from web3.exceptions import (
    ABIEventNotFound,
    ABIFallbackNotFound,
    ABIFunctionNotFound,
    NoABIEventsFound,
    NoABIFound,
    NoABIFunctionsFound,
    Web3AttributeError,
)


def test_class_construction_sets_class_vars(
    w3, math_contract_abi, math_contract_bytecode, math_contract_runtime
):
    math_contract_factory = w3.eth.contract(
        abi=math_contract_abi,
        bytecode=math_contract_bytecode,
        bytecode_runtime=math_contract_runtime,
    )

    assert math_contract_factory.w3 == w3
    assert math_contract_factory.bytecode == decode_hex(math_contract_bytecode)
    assert math_contract_factory.bytecode_runtime == decode_hex(math_contract_runtime)
    assert math_contract_factory.abi == math_contract_abi


def test_error_to_instantiate_base_class():
    with pytest.raises(Web3AttributeError):
        Contract()


def test_abi_as_json_string(w3, math_contract_abi, some_address):
    abi_str = json.dumps(math_contract_abi)

    math_contract_factory = w3.eth.contract(abi=abi_str)
    assert math_contract_factory.abi == math_contract_abi

    math = math_contract_factory(some_address)
    assert math.abi == math_contract_abi


@pytest.mark.parametrize(
    "abi",
    ([{"type": "function", "name": "abi"}], [{"type": "function", "name": "address"}]),
)
def test_contract_init_with_reserved_name(w3, abi):
    with pytest.raises(Web3AttributeError):
        w3.eth.contract(abi=abi)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "abi",
    ([{"type": "function", "name": "abi"}], [{"type": "function", "name": "address"}]),
)
async def test_async_contract_init_with_reserved_name(async_w3, abi):
    with pytest.raises(Web3AttributeError):
        await async_w3.eth.contract(abi=abi)


def test_error_to_call_non_existent_fallback(
    w3, math_contract_abi, math_contract_bytecode, math_contract_runtime
):
    math_contract = w3.eth.contract(
        abi=math_contract_abi,
        bytecode=math_contract_bytecode,
        bytecode_runtime=math_contract_runtime,
    )
    with pytest.raises(ABIFallbackNotFound):
        math_contract.fallback.estimate_gas()


def test_contract_events_init_with_class_vars(
    w3, math_contract_abi, math_contract_bytecode, math_contract_runtime
):
    math_contract = w3.eth.contract(
        abi=math_contract_abi,
        bytecode=math_contract_bytecode,
        bytecode_runtime=math_contract_runtime,
    )

    for event_abi in filter_abi_by_type("event", math_contract_abi):
        # Check properties of math_contract.events.EventName
        event_by_name = math_contract.events[event_abi["name"]]
        if event_by_name.abi["inputs"] == event_abi["inputs"]:
            assert event_by_name.name == get_name_from_abi_element_identifier(
                event_abi["name"]
            )
            assert event_by_name.abi == event_abi
            assert event_by_name.abi_element_identifier == abi_to_signature(event_abi)
            assert event_by_name.signature == abi_to_signature(event_abi)
            assert event_by_name.argument_names == tuple(get_abi_input_names(event_abi))
            assert event_by_name.argument_types == tuple(get_abi_input_types(event_abi))

        # Check properties of math_contract.events.EventName(arg_names)
        event_by_signature = math_contract.events[abi_to_signature(event_abi)]
        assert event_by_signature.name == get_name_from_abi_element_identifier(
            abi_to_signature(event_abi)
        )
        assert event_by_signature.abi == event_abi
        assert event_by_signature.abi_element_identifier == abi_to_signature(event_abi)
        assert event_by_signature.signature == abi_to_signature(event_abi)
        assert event_by_signature.argument_names == tuple(
            get_abi_input_names(event_abi)
        )
        assert event_by_signature.argument_types == tuple(
            get_abi_input_types(event_abi)
        )


def test_contract_functions_init_with_class_vars(
    w3, math_contract_abi, math_contract_bytecode, math_contract_runtime
):
    math_contract = w3.eth.contract(
        abi=math_contract_abi,
        bytecode=math_contract_bytecode,
        bytecode_runtime=math_contract_runtime,
    )

    for function_abi in filter_abi_by_type("function", math_contract_abi):
        # Check properties of math_contract.functions.FunctionName
        function_by_name = math_contract.functions[function_abi["name"]]
        if function_by_name.abi["inputs"] == function_abi["inputs"]:
            assert function_by_name.name == get_name_from_abi_element_identifier(
                function_abi["name"]
            )
            assert function_by_name.abi == function_abi
            assert function_by_name.abi_element_identifier == abi_to_signature(
                function_abi
            )
            assert function_by_name.signature == abi_to_signature(function_abi)
            assert function_by_name.argument_names == tuple(
                get_abi_input_names(function_abi)
            )
            assert function_by_name.argument_types == tuple(
                get_abi_input_types(function_abi)
            )

        # Check properties of math_contract.functions._functionName(arg_names)
        function_by_signature = math_contract.functions[abi_to_signature(function_abi)]
        assert function_by_signature.name == get_name_from_abi_element_identifier(
            abi_to_signature(function_abi)
        )
        assert function_by_signature.abi == function_abi
        assert function_by_signature.abi_element_identifier == abi_to_signature(
            function_abi
        )
        assert function_by_signature.signature == abi_to_signature(function_abi)
        assert function_by_signature.argument_names == tuple(
            get_abi_input_names(function_abi)
        )
        assert function_by_signature.argument_types == tuple(
            get_abi_input_types(function_abi)
        )


@pytest.mark.parametrize(
    "abi,namespace,expected_exception",
    (
        ([{"type": "event", "name": "AnEvent"}], "functions", NoABIFunctionsFound),
        ([{"type": "function", "name": "aFunction"}], "events", NoABIEventsFound),
        ([{"type": "function", "name": "aFunction"}], "functions", ABIFunctionNotFound),
        ([{"type": "event", "name": "AnEvent"}], "events", ABIEventNotFound),
    ),
)
def test_appropriate_exceptions_based_on_namespaces(
    w3, abi, namespace, expected_exception
):
    contract = w3.eth.contract(abi=abi)

    namespace_instance = getattr(contract, namespace)

    with pytest.raises(expected_exception):
        namespace_instance.doesNotExist()


@pytest.mark.parametrize(
    "namespace",
    ("functions", "events"),
)
def test_appropriate_exceptions_based_on_namespaces_no_abi(w3, namespace):
    contract = w3.eth.contract()

    namespace_instance = getattr(contract, namespace)

    with pytest.raises(NoABIFound):
        namespace_instance.doesNotExist()


@pytest.mark.parametrize(
    "abi,namespace,expected_exception",
    (
        ([{"type": "event", "name": "AnEvent"}], "functions", NoABIFunctionsFound),
        ([{"type": "function", "name": "aFunction"}], "events", NoABIEventsFound),
        ([{"type": "function", "name": "aFunction"}], "functions", ABIFunctionNotFound),
        ([{"type": "event", "name": "AnEvent"}], "events", ABIEventNotFound),
    ),
)
def test_async_appropriate_exceptions_based_on_namespaces(
    async_w3, abi, namespace, expected_exception
):
    contract = async_w3.eth.contract(abi=abi)

    namespace_instance = getattr(contract, namespace)

    with pytest.raises(expected_exception):
        namespace_instance.doesNotExist()


@pytest.mark.parametrize(
    "namespace",
    ("functions", "events"),
)
def test_async_appropriate_exceptions_based_on_namespaces_no_abi(async_w3, namespace):
    # Initialize without ABI
    contract = async_w3.eth.contract()

    namespace_instance = getattr(contract, namespace)

    with pytest.raises(NoABIFound):
        namespace_instance.doesNotExist()


def _supply_function(name):
    return {
        "name": name,
        "type": "function",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}],
    }


def _transfer_event(name):
    return {
        "name": name,
        "type": "event",
        "anonymous": False,
        "inputs": [
            {"name": "from", "type": "address", "indexed": True},
            {"name": "to", "type": "address", "indexed": True},
            {"name": "value", "type": "uint256", "indexed": False},
        ],
    }


def test_function_signature_lookup_does_not_collide_with_underscore_name(w3):
    # USDT (0xdAC17F958D2ee523a2206206994597C13D831ec7) exposes both.
    contract = w3.eth.contract(
        abi=[_supply_function("totalSupply"), _supply_function("_totalSupply")]
    )

    assert contract.functions["totalSupply()"]().selector == "0x18160ddd"
    assert contract.functions["totalSupply"]().selector == "0x18160ddd"
    assert contract.functions.totalSupply().selector == "0x18160ddd"

    assert contract.functions["_totalSupply()"]().selector == "0x3eaaf86b"
    assert contract.functions["_totalSupply"]().selector == "0x3eaaf86b"
    assert contract.functions._totalSupply().selector == "0x3eaaf86b"

    encoded = [fn().selector for fn in contract.functions]
    assert encoded.count("0x18160ddd") == 1
    assert encoded.count("0x3eaaf86b") == 1
    assert {fn.signature for fn in contract.all_functions()} == {
        "totalSupply()",
        "_totalSupply()",
    }


def test_event_signature_lookup_does_not_collide_with_underscore_name(w3):
    contract = w3.eth.contract(
        abi=[_transfer_event("Transfer"), _transfer_event("_Transfer")]
    )
    plain = "Transfer(address,address,uint256)"
    underscored = "_Transfer(address,address,uint256)"

    by_signature = contract.events[plain]
    by_underscore_signature = contract.events[underscored]
    assert by_signature.signature == plain
    assert by_signature.name == "Transfer"
    assert (
        by_signature.topic
        == "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
    )
    assert by_underscore_signature.signature == underscored
    assert by_underscore_signature.name == "_Transfer"
    assert (
        by_underscore_signature.topic
        == "0xe156b1b6735c69d856fb922554b4fb7420f470e899a3dc4e8cff66f6bb8a8f77"
    )

    assert contract.events["Transfer"].signature == plain
    assert contract.events.Transfer.signature == plain
    assert contract.events["_Transfer"].signature == underscored
    assert contract.events._Transfer.signature == underscored

    signatures = [event.signature for event in contract.events]
    assert signatures.count(plain) == 1
    assert signatures.count(underscored) == 1
