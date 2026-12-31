"""Mission lifecycle, capability matching and reporting (additive package).

No vehicle adapter, command gateway or transport is imported here.
"""

from .lifecycle import (
    INITIAL_STATE,
    TERMINAL_STATES,
    VALID_TRANSITIONS,
    InvalidTransitionError,
    MissionError,
    MissionNotFoundError,
    MissionRecord,
    MissionState,
    MissionValidationError,
    assert_transition,
    can_transition,
    is_terminal,
    next_states,
)
from .matching import (
    CapabilityMatcher,
    CapabilityView,
    CandidateView,
    MatchOutcome,
    MatchResult,
)
from .report import MissionEvent, MissionReport
from .service import MissionService

__all__ = [
    "INITIAL_STATE",
    "TERMINAL_STATES",
    "VALID_TRANSITIONS",
    "CapabilityMatcher",
    "CapabilityView",
    "CandidateView",
    "InvalidTransitionError",
    "MatchOutcome",
    "MatchResult",
    "MissionError",
    "MissionEvent",
    "MissionNotFoundError",
    "MissionRecord",
    "MissionReport",
    "MissionService",
    "MissionState",
    "MissionValidationError",
    "assert_transition",
    "can_transition",
    "is_terminal",
    "next_states",
]
