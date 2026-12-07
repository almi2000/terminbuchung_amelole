import base64
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Attachment(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    content_type: str = Field(max_length=100)
    data_base64: str = Field(max_length=2_800_000)

    @field_validator("data_base64")
    @classmethod
    def valid_base64(cls, value):
        base64.b64decode(value, validate=True)
        return value


class Incoming(BaseModel):
    provider_id: str = Field(min_length=1, max_length=500)
    message_id: str = Field(min_length=1, max_length=500)
    references: list[str] = Field(default_factory=list, max_length=50)
    sender: str = Field(min_length=1, max_length=500)
    subject: str = Field(max_length=1000)
    body: str = Field(max_length=100_000)
    original_base64: str | None = Field(default=None, max_length=34_000_000)
    attachments: list[Attachment] = Field(default_factory=list, max_length=10)


class Concern(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str = Field(min_length=1, max_length=2000)
    ticket_id: str | None = None
    disposition: Literal["new", "existing", "review"]
    draft: str = Field(default="", max_length=5000)
    urgent: bool = False


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    concerns: list[Concern] = Field(min_length=1, max_length=5)
