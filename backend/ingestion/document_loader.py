"""统一的多格式解析器。Docling 负责文档结构，RapidOCR 补充图片中的文字。"""
import json
import os
import re
from io import BytesIO
from pathlib import Path
from threading import Lock

from pydantic import TypeAdapter, ValidationError

from .cleaner import clean_text
from .models import DocumentBlock, ParsedDocument, TextDocument


SUPPORTED_SUFFIXES = {".txt", ".json", ".pdf", ".docx", ".pptx", ".md", ".markdown", ".html", ".htm"}


class DocumentParseError(ValueError):
    """用户文件无法解析或没有有效正文。"""


class DocumentLoader:
    def __init__(self):
        self._converter = None
        self._lock = Lock()
        self._pdf_models_ready = False

    def _get_converter(self):
        if self._converter is None:
            from docling.datamodel.base_models import InputFormat
            from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions
            from docling.document_converter import DocumentConverter, PdfFormatOption
            from docling.datamodel.accelerator_options import AcceleratorOptions, AcceleratorDevice
            from docling.datamodel.layout_model_specs import DOCLING_LAYOUT_V2

            options = PdfPipelineOptions(
                do_ocr=True,
                do_table_structure=True,
                ocr_options=RapidOcrOptions(backend="onnxruntime", force_full_page_ocr=False),
                accelerator_options=AcceleratorOptions(num_threads=2, device=AcceleratorDevice.CPU),
            )
            options.layout_options.model_spec = DOCLING_LAYOUT_V2
            if os.getenv("DOCLING_ARTIFACTS_PATH"):
                artifacts = Path(os.environ["DOCLING_ARTIFACTS_PATH"])
                artifacts.mkdir(parents=True, exist_ok=True)
                options.artifacts_path = artifacts
            self._converter = DocumentConverter(
                allowed_formats=[InputFormat.PDF, InputFormat.DOCX, InputFormat.PPTX, InputFormat.MD, InputFormat.HTML],
                format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)},
            )
        return self._converter

    def _prepare_pdf_models(self):
        """下载 PDF 布局、表格和 OCR 模型到持久化缓存，之后重复复用。"""
        cache = os.getenv("DOCLING_ARTIFACTS_PATH")
        if cache:
            from docling.datamodel.layout_model_specs import DOCLING_LAYOUT_V2
            from docling.models.stages.layout.layout_model import LayoutModel
            from docling.utils.model_downloader import download_models
            path = Path(cache)
            marker = path / ".ready-v2.70.0-layout-v2"
            if not marker.exists():
                path.mkdir(parents=True, exist_ok=True)
                LayoutModel.download_models(
                    layout_model_config=DOCLING_LAYOUT_V2,
                    local_dir=path / DOCLING_LAYOUT_V2.model_repo_folder,
                )
                download_models(output_dir=path, with_layout=False,
                                with_code_formula=False, with_picture_classifier=False)
                marker.touch()
        self._pdf_models_ready = True

    @staticmethod
    def from_text(title: str, content: str, file_type: str = "text") -> ParsedDocument:
        content = clean_text(content)
        if not content:
            raise DocumentParseError("文档没有有效文字")
        blocks = []
        paragraph = []
        for line in content.splitlines():
            heading = re.match(r"^(#{1,6})\s+(.+)$", line)
            if heading:
                if paragraph:
                    blocks.append(DocumentBlock(type="paragraph", content="\n".join(paragraph)))
                    paragraph.clear()
                blocks.append(DocumentBlock(type="heading", content=heading.group(2), level=len(heading.group(1))))
            else:
                paragraph.append(line)
        if paragraph:
            blocks.append(DocumentBlock(type="paragraph", content="\n".join(paragraph)))
        return ParsedDocument(
            title=title, content=content, file_type=file_type,
            blocks=blocks,
        )

    def parse(self, filename: str, content: bytes) -> list[ParsedDocument]:
        suffix = Path(filename).suffix.lower()
        if suffix not in SUPPORTED_SUFFIXES:
            raise DocumentParseError("不支持的文件格式")
        if not content:
            raise DocumentParseError("文件为空")
        try:
            if suffix == ".txt":
                return [self.from_text(Path(filename).stem, content.decode("utf-8-sig"), "txt")]
            if suffix == ".json":
                docs = TypeAdapter(list[TextDocument]).validate_python(json.loads(content.decode("utf-8-sig")))
                if not docs:
                    raise DocumentParseError("JSON 文档数组为空")
                return [self.from_text(doc.title, doc.content, "json") for doc in docs]

            return [self._parse_docling(filename, content)]
        except (UnicodeDecodeError, json.JSONDecodeError, ValidationError) as exc:
            raise DocumentParseError("文本编码、JSON 或解析数据格式不正确") from exc

    def _parse_docling(self, filename: str, content: bytes) -> ParsedDocument:
        from docling.datamodel.base_models import DocumentStream, ConversionStatus
        from docling_core.types.doc import SectionHeaderItem, TableItem, TextItem

        with self._lock:
            if Path(filename).suffix.lower() == ".pdf" and not self._pdf_models_ready:
                self._prepare_pdf_models()
            converter = self._get_converter()
            stream = DocumentStream(name=filename, stream=BytesIO(content))
            result = converter.convert(stream, raises_on_error=False)
            if result.status != ConversionStatus.SUCCESS:
                raise DocumentParseError(f"Docling 解析未完整成功（{result.status.value}）")

            doc = result.document
            blocks = []
            for item, _ in doc.iterate_items():
                if isinstance(item, TableItem):
                    text = item.export_to_markdown(doc=doc)
                    kind = "table"
                elif isinstance(item, TextItem):
                    text = item.text
                    kind = item.label.value
                else:
                    continue
                text = clean_text(text)
                if not text:
                    continue
                pages = sorted({prov.page_no for prov in item.prov if prov.page_no > 0})
                # Word/Markdown/HTML 的文档结构可能没有真实页码，不合成页码。
                if Path(filename).suffix.lower() not in {".pdf", ".pptx"}:
                    pages = []
                blocks.append(DocumentBlock(
                    type="heading" if isinstance(item, SectionHeaderItem) else kind,
                    content=text,
                    level=item.level if isinstance(item, SectionHeaderItem) else None,
                    page_numbers=pages,
                ))
            markdown = clean_text(doc.export_to_markdown())
            if not blocks or not markdown:
                raise DocumentParseError("Docling 未提取到有效文档内容")
            return ParsedDocument(
                title=Path(filename).stem, content=markdown,
                file_type=Path(filename).suffix.lower()[1:], blocks=blocks,
                docling_document=doc.export_to_dict(), docling_input_source="native_parser",
            )
