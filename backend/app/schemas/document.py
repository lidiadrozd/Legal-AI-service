from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: int
    title: str
    type: str
    status: str
    file_path: str | None = None
    file_size: int | None = None
    mime_type: str | None = None
    generation_meta: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime | None = None


class UploadDocumentResponse(BaseModel):
    document_id: str
    filename: str
    status: str


class GenerateDocumentRequest(BaseModel):
    template_key: str = Field(..., min_length=2, max_length=100)
    filename: str = Field(..., min_length=3, max_length=255)
    fields: dict[str, Any] = Field(default_factory=dict)
    output_format: str = Field(default="docx", pattern="^(docx|txt|pdf)$")
    template_version: int | None = Field(default=None, ge=1)
    chat_id: int | None = Field(default=None, ge=1)
    court_filing_id: int | None = Field(default=None, ge=1)


class DocumentPlaceholdersResponse(BaseModel):
    """Имена полей из шаблона .docx (плейсхолдеры {{name}})."""

    keys: list[str]


class GenerateAiDocumentRequest(BaseModel):
    """Генерация текста документа по свободному запросу (GigaChat)."""

    prompt: str = Field(..., min_length=10, max_length=8000)
    filename: str = Field(..., min_length=3, max_length=255)
    output_format: str = Field(default="docx", pattern="^(docx|txt|pdf)$")
    title: str | None = Field(default=None, max_length=200)
    document_type: str | None = Field(
        default=None,
        pattern="^(claim|pretense|complaint|contract|motion|appeal|power_of_attorney|other)$",
    )
    chat_id: int | None = Field(default=None, ge=1)


class FillUploadedTemplateRequest(BaseModel):
    """Заполнение ранее загруженного .docx по плейсхолдерам {{key}}."""

    template_document_id: str = Field(..., min_length=8, max_length=36)
    filename: str = Field(..., min_length=3, max_length=255)
    fields: dict[str, Any] = Field(default_factory=dict)


class SuggestDocumentFieldsRequest(BaseModel):
    template_key: str = Field(..., min_length=2, max_length=100)
    chat_id: int | None = Field(default=None, ge=1)
    court_filing_id: int | None = Field(default=None, ge=1)


class SuggestDocumentFieldsResponse(BaseModel):
    suggested: dict[str, str]
    sources: dict[str, str]
    template_version: int


class DocumentTemplateFieldOut(BaseModel):
    key: str
    label: str
    multiline: bool = False
    pattern: str | None = None


class DocumentTemplateOut(BaseModel):
    key: str
    version: int
    title: str
    description: str
    fields: list[DocumentTemplateFieldOut]


class SendDocumentEmailRequest(BaseModel):
    recipient_email: str = Field(
        ...,
        min_length=5,
        max_length=320,
        pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
    )


class SendDocumentEmailResponse(BaseModel):
    delivery_id: int
    document_id: str
    recipient_email: str
    status: str
    message: str

