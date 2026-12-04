"""Pydantic v2 schemas for lead submission and API responses."""

from datetime import datetime
import re
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

_EMAIL_PATTERN = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$"
)


def _validate_email_format(value: str) -> str:
    """Validate and normalize an email address without external dependencies."""
    normalized = value.strip().lower()
    if not _EMAIL_PATTERN.fullmatch(normalized):
        raise ValueError("Invalid email address format.")

    local_part, domain_part = normalized.split("@", maxsplit=1)
    if len(local_part) > 64 or local_part.startswith(".") or local_part.endswith("."):
        raise ValueError("Invalid email local part.")
    if ".." in local_part or ".." in domain_part:
        raise ValueError("Email address cannot contain consecutive dots.")

    domain_labels = domain_part.split(".")
    if any(label.startswith("-") or label.endswith("-") for label in domain_labels):
        raise ValueError("Invalid email domain label.")

    tld = domain_labels[-1]
    if len(tld) < 2 or not tld.isalpha():
        raise ValueError("Email domain must end with a valid top-level domain.")

    return normalized


class LeadCreate(BaseModel):
    """Validated request payload for submitting a new lead."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        json_schema_extra={
            "example": {
                "name": "Priya Nair",
                "email": "priya.nair@acmecloud.io",
                "company": "Acme Cloud",
                "industry": "B2B SaaS",
                "requirements": "Looking to automate inbound lead qualification and CRM routing for 500+ leads/month.",
                "budget": "$5,000 - $10,000",
                "timeline": "Within 30 days",
            }
        },
    )

    name: str = Field(
        min_length=1,
        max_length=100,
        description="Full name of the lead contact.",
    )
    email: str = Field(
        min_length=5,
        max_length=254,
        description="Valid business or contact email address.",
    )
    company: str = Field(
        min_length=1,
        max_length=150,
        description="Company or organization name.",
    )
    industry: str | None = Field(
        default=None,
        max_length=100,
        description="Optional industry vertical of the company.",
    )
    requirements: str = Field(
        min_length=1,
        max_length=2000,
        description="Description of what the lead needs or wants to solve.",
    )
    budget: str | None = Field(
        default=None,
        max_length=100,
        description="Optional estimated budget or budget range.",
    )
    timeline: str | None = Field(
        default=None,
        max_length=100,
        description="Optional implementation or purchase timeline.",
    )

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        """Ensure email conforms to standard format and normalize casing."""
        return _validate_email_format(value)

    @field_validator("industry", "budget", "timeline", mode="after")
    @classmethod
    def normalize_blank_optional_strings(cls, value: str | None) -> str | None:
        """Convert whitespace-only optional fields (stripped to '') into None."""
        if value == "":
            return None
        return value


class LeadResponse(BaseModel):
    """Structured response payload returned after lead submission."""

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "example": {
                "id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
                "name": "Priya Nair",
                "email": "priya.nair@acmecloud.io",
                "company": "Acme Cloud",
                "industry": "B2B SaaS",
                "requirements": "Looking to automate inbound lead qualification and CRM routing for 500+ leads/month.",
                "budget": "$5,000 - $10,000",
                "timeline": "Within 30 days",
                "status": "new",
                "created_at": "2026-12-04T11:51:00Z",
            }
        },
    )

    id: UUID = Field(description="Unique UUID assigned to the submitted lead.")
    name: str = Field(description="Full name of the lead contact.")
    email: str = Field(description="Validated email address.")
    company: str = Field(description="Company or organization name.")
    industry: str | None = Field(default=None, description="Optional industry vertical.")
    requirements: str = Field(description="Lead's stated requirements.")
    budget: str | None = Field(default=None, description="Optional budget details.")
    timeline: str | None = Field(default=None, description="Optional target timeline.")
    status: str = Field(
        default="new",
        description="Initial lifecycle status of the lead.",
    )
    created_at: datetime = Field(description="UTC timestamp when the lead was received.")
