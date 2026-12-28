"""文档解析输出，供切片和数据库共同使用。"""
from pydantic import BaseModel, ConfigDict, Field


class TextDocument(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    title: str = Field(min_length=1)
    content: str = Field(min_length=1)


class DocumentBlock(BaseModel):
    type: str
    content: str
    level: int | None = None
    page_numbers: list[int] = Field(default_factory=list)


class ParsedDocument(TextDocument):
    file_type: str
    blocks: list[DocumentBlock] = Field(min_length=1)
    docling_document: dict | None = None
    docling_page_map: dict[str, list[int]] = Field(default_factory=dict)
    docling_input_source: str = "blocks_adapter"
