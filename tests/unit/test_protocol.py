"""U-001: 公共契约类型, 异常与导出白名单."""

import dataclasses

import pytest

import harness
from harness.protocol import (
    BranchRef,
    InfrastructureError,
    LLMError,
    LLMTimeoutError,
    MalformedResponseError,
    ProviderError,
    RateLimitedError,
    State,
)


def test_public_exports_are_whitelist() -> None:
    """U-001: 顶层只导出白名单, 不导出实现或基础设施异常."""
    assert "State" in harness.__all__
    assert "Loop" not in harness.__all__
    assert not hasattr(harness, "InfrastructureError")
    assert not hasattr(harness, "Loop")


def test_branch_ref_is_frozen_and_state_is_mutable() -> None:
    """U-001: BranchRef 不可变, State 为可变 dataclass."""
    branch = BranchRef("run", "main", None)
    with pytest.raises(dataclasses.FrozenInstanceError):
        branch.head_event_id = "x"  # type: ignore[misc]
    state = State(branch, [], {}, {}, {}, set(), 0, "running", None, None, None)
    state.step_id = 1
    assert state.step_id == 1


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (LLMError("x"), "llm_exception"),
        (MalformedResponseError("x"), "malformed_response"),
        (ProviderError("x"), "provider_error"),
        (RateLimitedError("x"), "rate_limited"),
        (LLMTimeoutError("x"), "llm_timeout"),
    ],
)
def test_llm_error_default_codes(error: LLMError, code: str) -> None:
    """U-001: LLMError 及各子类默认错误码."""
    assert error.code == code
    assert error.message == "x"


def test_infrastructure_error_is_standalone() -> None:
    """U-001: InfrastructureError 不属于 EventLogError 或 LLMError."""
    assert not issubclass(InfrastructureError, LLMError)
