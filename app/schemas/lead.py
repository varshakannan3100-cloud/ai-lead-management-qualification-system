"""Pydantic v2 schemas and enums for lead management."""

from datetime import datetime
from enum import Enum
import re
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_EMAIL_PATTERN = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$"
)


class LeadStatus(str, Enum):
    """Lifecycle stages for a lead inside the sales pipeline."""

    NEW = "new"
    CONTACTED = "contacted"
    QUALIFIED = "qualified"
    CONVERTED = "converted"
    REJECTED = "rejected"


class LeadSortBy(str, Enum):
    """Strict allowlist of fields permitted for lead sorting."""

    CREATED_AT = "created_at"
    NAME = "name"
    COMPANY = "company"
    STATUS = "status"


class SortOrder(str, Enum):
    """Supported sort directions."""

    ASC = "asc"
    DESC = "desc"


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


class LeadUpdate(BaseModel):
    """Validated request payload for partial updates (`PATCH`) on an existing lead."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        json_schema_extra={
            "example": {
                "status": "contacted",
                "budget": "$10,000 - $15,000",
                "timeline": "Q2 2027",
            }
        },
    )

    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="Updated full name (cannot be null).",
    )
    email: str | None = Field(
        default=None,
        min_length=5,
        max_length=254,
        description="Updated business email address (cannot be null).",
    )
    company: str | None = Field(
        default=None,
        min_length=1,
        max_length=150,
        description="Updated company name (cannot be null).",
    )
    industry: str | None = Field(
        default=None,
        max_length=100,
        description="Updated industry vertical (nullable).",
    )
    requirements: str | None = Field(
        default=None,
        min_length=1,
        max_length=2000,
        description="Updated lead requirements (cannot be null).",
    )
    budget: str | None = Field(
        default=None,
        max_length=100,
        description="Updated budget estimate (nullable).",
    )
    timeline: str | None = Field(
        default=None,
        max_length=100,
        description="Updated target timeline (nullable).",
    )
    status: LeadStatus | None = Field(
        default=None,
        description="Updated lifecycle status (cannot be null).",
    )

    @field_validator("email")
    @classmethod
    def validate_optional_email(cls, value: str | None) -> str | None:
        """Validate email format whenever email is explicitly provided."""
        if value is None:
            return None
        return _validate_email_format(value)

    @field_validator("industry", "budget", "timeline", mode="after")
    @classmethod
    def normalize_blank_nullable_strings(cls, value: str | None) -> str | None:
        """Convert blank optional fields (stripped to '') into None."""
        if value == "":
            return None
        return value

    @model_validator(mode="after")
    def validate_patch_semantics(self) -> "LeadUpdate":
        """Reject empty PATCH payloads and explicit null values on non-nullable fields."""
        if not self.model_fields_set:
            raise ValueError("At least one updatable field must be provided.")

        non_nullable_fields = ("name", "email", "company", "requirements", "status")
        for field_name in non_nullable_fields:
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"Field '{field_name}' cannot be null.")

        return self


class LeadResponse(BaseModel):
    """Structured response payload representing a persisted lead."""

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

    id: UUID = Field(description="Unique UUID assigned to the lead.")
    name: str = Field(description="Full name of the lead contact.")
    email: str = Field(description="Validated email address.")
    company: str = Field(description="Company or organization name.")
    industry: str | None = Field(default=None, description="Optional industry vertical.")
    requirements: str = Field(description="Lead's stated requirements.")
    budget: str | None = Field(default=None, description="Optional budget details.")
    timeline: str | None = Field(default=None, description="Optional target timeline.")
    status: LeadStatus = Field(
        default=LeadStatus.NEW,
        description="Current lifecycle status of the lead.",
    )
    created_at: datetime = Field(description="UTC timestamp when the lead was created.")


class PaginatedLeadsResponse(BaseModel):
    """Paginated list response for `GET /api/v1/leads`."""

    items: list[LeadResponse] = Field(description="Leads matching the current page and filters.")
    total: int = Field(ge=0, description="Total number of leads matching active filters.")
    page: int = Field(ge=1, description="Current 1-based page number.")
    page_size: int = Field(ge=1, le=100, description="Maximum items returned per page.")
    total_pages: int = Field(ge=0, description="Total available pages for the active filters.")
