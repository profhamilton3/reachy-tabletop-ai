"""The test run's own settings (tests/conftest.py)."""
import os


def test_the_test_run_disables_grpc_fork_support():
    """Owner decision on #84 (2026-11-28): set before any test module imports gRPC."""
    assert os.environ.get("GRPC_ENABLE_FORK_SUPPORT") == "0"
