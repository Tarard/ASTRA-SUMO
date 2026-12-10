from __future__ import annotations

from enum import Enum


class GateStatus(str, Enum):
    NOT_RUN = "not-run"
    PASS = "pass"
    REVIEW = "review"
    FAIL = "fail"
    BLOCKED = "blocked"


class TrafficSide(str, Enum):
    RIGHT = "right"
    LEFT = "left"
    UNKNOWN = "unknown"


class FindingSeverity(str, Enum):
    DIAGNOSTIC = "diagnostic"
    REVIEW = "review"
    STRUCTURAL = "structural"
    SAFETY = "safety"
