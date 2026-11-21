"""The profile the browser sends with an analysis (milestone 7). The nickname is NEVER sent.

Extends ProfileInput (calculation fields) with the personalization fields. The server always
recomputes targets from these fields; it never trusts numbers computed in the browser.
"""

from __future__ import annotations

from pydantic import Field, ValidationInfo, field_validator

from app.config import ProfileOptions
from app.services.profile_calc import ProfileInput

OTHER_TEXT_MAX = 200


class ProfilePayload(ProfileInput):
    allergies: list[str] = Field(default_factory=list, max_length=20)
    diets: list[str] = Field(default_factory=list, max_length=10)
    conditions_other: str = Field(default="", max_length=OTHER_TEXT_MAX)
    allergies_other: str = Field(default="", max_length=OTHER_TEXT_MAX)
    goals_other: str = Field(default="", max_length=OTHER_TEXT_MAX)

    @field_validator("allergies", "diets")
    @classmethod
    def _known_ids(cls, value: list[str], info: ValidationInfo) -> list[str]:
        options: ProfileOptions | None = (info.context or {}).get("options")
        if options is None:
            return value
        allowed = options.ids(info.field_name)
        unknown = [v for v in value if v not in allowed]
        if unknown:
            raise ValueError(f"unknown option(s): {', '.join(unknown)}")
        return list(dict.fromkeys(value))

    @field_validator("conditions_other", "allergies_other", "goals_other")
    @classmethod
    def _tidy(cls, value: str) -> str:
        return " ".join(value.split())
