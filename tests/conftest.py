"""Test-run settings that must hold before any test module imports gRPC.

GRPC_ENABLE_FORK_SUPPORT=0 (owner decision on #84, 2026-11-28): the full suite hung twice on macOS in gRPC's fork
handler (a test forks after the SDK's gRPC stack is loaded). gRPC reads the variable when its core starts, so it is
set here, at collection, before the first `import grpc`. It is forced, not defaulted: a shell that sets it to 1
would bring the hang back.
"""
import os

os.environ["GRPC_ENABLE_FORK_SUPPORT"] = "0"
