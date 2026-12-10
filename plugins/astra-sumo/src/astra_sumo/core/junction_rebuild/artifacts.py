"""Write rebuild reports, queue files and staged artifact paths."""

from __future__ import annotations



def _failure(error: str) -> dict[str, object]:
    return {
        "status": "fail",
        "claim_status": "construction-invalid",
        "error": error,
    }
