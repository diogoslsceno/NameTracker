"""Núcleo determinístico do NameTracker."""

from core.context_finder import (
    DocumentChunk,
    SearchMatch,
    SearchMode,
    load_names_from_file,
    normalize_text,
    parse_names_input,
    stream_search_chunks,
)
from core.exporter import (
    export_results,
    export_to_bytes,
    export_to_csv_string,
    export_to_docx_bytes,
    export_to_json_string,
    export_to_txt_string,
)
from core.extractors import (
    DocumentExtractionError,
    extract_chunks_from_source,
    is_url,
)

__all__ = [
    "DocumentChunk",
    "DocumentExtractionError",
    "SearchMatch",
    "SearchMode",
    "export_results",
    "export_to_bytes",
    "export_to_csv_string",
    "export_to_docx_bytes",
    "export_to_json_string",
    "export_to_txt_string",
    "extract_chunks_from_source",
    "is_url",
    "load_names_from_file",
    "normalize_text",
    "parse_names_input",
    "stream_search_chunks",
]
