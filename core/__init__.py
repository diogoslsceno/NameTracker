"""Núcleo determinístico do NameTracker."""

from __future__ import annotations

from pathlib import Path
from typing import Iterator, Sequence

from core.context_finder import (
    DocumentChunk,
    SearchMatch,
    SearchMode,
    load_names_from_file,
    normalize_text,
    parse_names_bytes,
    parse_names_input,
    stream_search_chunks,
)
from core.exporter import (
    ExportFormat,
    export_results,
    export_to_bytes,
    export_to_csv_string,
    export_to_docx_bytes,
    export_to_json_string,
    export_to_txt_string,
)
from core.extractors import (
    SUPPORTED_EXTENSIONS,
    DocumentExtractionError,
    ProgressCallback,
    extract_chunks_from_bytes,
    extract_chunks_from_source,
    is_url,
)

SearchSource = str | Path | tuple[str, bytes]


def search_source(
    source: SearchSource,
    names: Sequence[str] | str,
    mode: SearchMode = SearchMode.FLEXIBLE,
    context_before: int = 1,
    context_after: int = 1,
    follow_links: bool = False,
    progress_callback: ProgressCallback | None = None,
    allow_private_hosts: bool = False,
) -> Iterator[SearchMatch]:
    """Executa extração em streaming e busca de nomes para uma única origem."""
    if isinstance(source, tuple):
        filename, data = source
        chunks = extract_chunks_from_bytes(
            data, filename, progress_callback=progress_callback
        )
    else:
        chunks = extract_chunks_from_source(
            source,
            progress_callback=progress_callback,
            follow_links=follow_links,
            allow_private_hosts=allow_private_hosts,
        )

    yield from stream_search_chunks(
        chunks=chunks,
        names=names,
        mode=mode,
        context_before=context_before,
        context_after=context_after,
    )


def search_sources(
    sources: Sequence[SearchSource],
    names: Sequence[str] | str,
    mode: SearchMode = SearchMode.FLEXIBLE,
    context_before: int = 1,
    context_after: int = 1,
    follow_links: bool = False,
    allow_private_hosts: bool = False,
) -> tuple[list[SearchMatch], list[str]]:
    """Executa busca em múltiplas origens (caminhos, URLs ou bytes) coletando avisos."""
    matches: list[SearchMatch] = []
    warnings: list[str] = []

    for source in sources:
        label = source[0] if isinstance(source, tuple) else str(source)
        try:
            matches.extend(
                search_source(
                    source=source,
                    names=names,
                    mode=mode,
                    context_before=context_before,
                    context_after=context_after,
                    follow_links=follow_links,
                    allow_private_hosts=allow_private_hosts,
                )
            )
        except DocumentExtractionError as exc:
            warnings.append(str(exc))
        except Exception as exc:
            warnings.append(f"Erro ao processar '{label}': {exc}")

    return matches, warnings


__all__ = [
    "DocumentChunk",
    "DocumentExtractionError",
    "ExportFormat",
    "SUPPORTED_EXTENSIONS",
    "SearchMatch",
    "SearchMode",
    "SearchSource",
    "export_results",
    "export_to_bytes",
    "export_to_csv_string",
    "export_to_docx_bytes",
    "export_to_json_string",
    "export_to_txt_string",
    "extract_chunks_from_bytes",
    "extract_chunks_from_source",
    "is_url",
    "load_names_from_file",
    "normalize_text",
    "parse_names_bytes",
    "parse_names_input",
    "search_source",
    "search_sources",
    "stream_search_chunks",
]
