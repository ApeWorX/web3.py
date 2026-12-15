import pytest
import time

from web3._utils.threads import (
    ThreadWithReturn,
    Timeout,
    spawn,
)
from web3.exceptions import (
    Web3ValueError,
)


class CustomThreadClass(ThreadWithReturn):
    pass


def test_spawning_simple_thread():
    container = {
        "success": None,
    }

    def target_fn():
        container["success"] = True

    thread = spawn(target_fn)
    thread.join()

    assert container["success"] is True


def test_spawning_specific_thread_class():
    container = {
        "success": None,
    }

    def target_fn():
        container["success"] = True

    thread = spawn(target_fn, thread_class=CustomThreadClass)
    thread.join()

    assert isinstance(thread, CustomThreadClass)

    assert container["success"] is True


def test_thread_with_return_value():
    container = {
        "success": None,
    }

    def target_fn():
        container["success"] = True
        return 12345

    thread = spawn(target_fn)
    thread.join()

    assert container["success"] is True

    assert thread.get() == 12345


def test_inline_completion_before_timeout():
    timeout = Timeout(0.01)
    timeout.start()
    timeout.check()
    timeout.cancel()
    time.sleep(0.02)


def test_inline_timeout():
    timeout = Timeout(0.01)
    timeout.start()
    time.sleep(0.02)
    with pytest.raises(Timeout):
        timeout.check()


def test_contextmanager_completion_before_timeout():
    with Timeout(0.01) as timeout:
        timeout.check()
    time.sleep(0.02)


def test_contextmanager_timeout():
    with pytest.raises(Timeout):
        with Timeout(0.01) as timeout:
            time.sleep(0.02)
            timeout.check()


def test_with_custom_exception_type():
    timeout = Timeout(0.01, Web3ValueError)
    timeout.start()
    time.sleep(0.02)
    with pytest.raises(Web3ValueError):
        timeout.check()


def test_with_custom_exception_instance():
    exc = Web3ValueError("an instance of an exception")
    timeout = Timeout(0.01, exc)
    timeout.start()
    time.sleep(0.02)
    with pytest.raises(Web3ValueError) as err:
        timeout.check()

    assert err.value is exc


def test_timeout_ignores_wall_clock_changes(mocker):
    clock = mocker.patch("web3._utils.threads.time")
    clock.time.side_effect = [1000, 4600, 900]
    clock.monotonic.side_effect = [0, 1, 6]

    with Timeout(5) as timeout:
        timeout.check()  # A forward clock adjustment must not expire the wait.
        with pytest.raises(Timeout):
            timeout.check()  # A backward adjustment must not extend it.
