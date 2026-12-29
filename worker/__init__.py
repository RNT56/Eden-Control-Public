"""Trusted worker primitives. Candidate execution requires a qualified VM boundary."""

from .runner import (
    CommandRegistry,
    DisposableWorkspace,
    IsolationUnavailable,
    PolicyError,
    run_profile,
    run_isolated,
    executable_digest,
)

__all__ = [
    "CommandRegistry",
    "DisposableWorkspace",
    "IsolationUnavailable",
    "PolicyError",
    "run_profile",
    "run_isolated",
    "executable_digest",
]
