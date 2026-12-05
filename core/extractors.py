"""Extratores em streaming para documentos locais (PDF, DOCX, XLSX, CSV, TXT, HTML) e URLs."""

from __future__ import annotations

import csv
import io
import ipaddress
import os
import re
import socket
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Callable, Iterator, Sequence
from urllib.parse import urldefrag, urljoin, urlparse

from core.context_finder import DocumentChunk, format_table_row

if TYPE_CHECKING:
    import httpx
    from bs4 import BeautifulSoup, Tag


def __getattr__(name: str) -> Any:
    """Carrega `httpx` e `PdfReader` sob demanda, preservando compatibilidade com mocks."""
    if name == "httpx":
        import httpx as _httpx

        globals()["httpx"] = _httpx
        return _httpx
    if name == "PdfReader":
        from pypdf import PdfReader as _PdfReader

        globals()["PdfReader"] = _PdfReader
        return _PdfReader
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

ProgressCallback = Callable[[int, int | None], None]

SUPPORTED_EXTENSIONS = {
    ".pdf",
    ".docx",
    ".xlsx",
    ".xlsm",
    ".csv",
    ".tsv",
    ".txt",
    ".md",
    ".log",
    ".html",
    ".htm",
}

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (compatible; NameTracker/1.0; +https://github.com/diogoslsceno/NameTracker)"
)
MAX_RESPONSE_BYTES = 25 * 1024 * 1024  # 25 MiB por resposta HTTP
MAX_ZIP_UNCOMPRESSED_BYTES = 100 * 1024 * 1024  # 100 MiB para DOCX/XLSX (anti Zip Bomb)


def _check_zip_uncompressed_limit(
    stream: BinaryIO,
    source_label: str,
    max_uncompressed_bytes: int = MAX_ZIP_UNCOMPRESSED_BYTES,
) -> None:
    """Verifica tamanho total descomprimido de arquivos DOCX/XLSX contra Zip Bombs."""
    pos = stream.tell()
    try:
        with zipfile.ZipFile(stream) as zf:
            total_uncompressed = sum(info.file_size for info in zf.infolist())
    except zipfile.BadZipFile:
        return
    finally:
        stream.seek(pos)

    if total_uncompressed > max_uncompressed_bytes:
        limit_mb = max(1, max_uncompressed_bytes // (1024 * 1024))
        raise DocumentExtractionError(
            f"Arquivo compactado excede o limite seguro de {limit_mb} MiB ({source_label})."
        )


class DocumentExtractionError(Exception):
    """Erro amigável durante leitura, download ou decodificação de documentos."""


@dataclass(slots=True)
class _FetchedResponse:
    """Resposta HTTP limitada em tamanho com interface compatível com `httpx.Response`."""

    content: bytes
    headers: Any
    url: Any


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Retorna True para endereços privados, loopback, link-local ou reservados."""
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def _validate_url_target(
    url: str,
    allow_private_hosts: bool = False,
    resolve_dns: bool = False,
) -> None:
    """Valida esquema HTTP/HTTPS e bloqueia destinos privados/internos (SSRF)."""
    parsed = urlparse(url.strip())
    scheme = parsed.scheme.lower()
    host = parsed.hostname
    if scheme not in {"http", "https"} or not host:
        raise DocumentExtractionError(f"URL inválida: {url}")

    if allow_private_hosts:
        return

    lower_host = host.lower().rstrip(".")
    if lower_host == "localhost" or lower_host.endswith(".localhost"):
        raise DocumentExtractionError(
            f"Acesso bloqueado a endereço local/privado: {url}"
        )

    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if _is_disallowed_ip(ip_obj):
            raise DocumentExtractionError(
                f"Acesso bloqueado a endereço privado/interno ({ip_obj}): {url}"
            )
        return

    if not resolve_dns:
        return

    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        addr_infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return

    for info in addr_infos:
        resolved_ip_raw = str(info[4][0]).split("%")[0]
        try:
            resolved_ip = ipaddress.ip_address(resolved_ip_raw)
        except ValueError:
            continue
        if _is_disallowed_ip(resolved_ip):
            raise DocumentExtractionError(
                f"Acesso bloqueado a endereço privado/interno ({resolved_ip}): {url}"
            )


def _check_content_length_header(
    headers: Any,
    max_bytes: int,
    url: str,
) -> None:
    """Rejeita antecipadamente respostas com `Content-Length` acima do teto permitido."""
    raw_len = headers.get("content-length") if headers else None
    if raw_len is None:
        return
    try:
        content_len = int(str(raw_len).strip())
    except ValueError:
        return
    if content_len > max_bytes:
        limit_mb = max(1, max_bytes // (1024 * 1024))
        raise DocumentExtractionError(
            f"Resposta excede o limite de {limit_mb} MiB em '{url}'."
        )


def _fetch_bounded(
    client: Any,
    httpx_mod: Any,
    url: str,
    max_bytes: int,
    allow_private_hosts: bool,
) -> Any:
    """Executa requisição GET validando destino e limite de tamanho em bytes."""
    is_real_client = (
        isinstance(httpx_mod.Client, type) and isinstance(client, httpx_mod.Client)
    )
    _validate_url_target(
        url,
        allow_private_hosts=allow_private_hosts,
        resolve_dns=is_real_client,
    )

    if not is_real_client:
        response = client.get(url)
        response.raise_for_status()
        _validate_url_target(
            str(response.url),
            allow_private_hosts=allow_private_hosts,
            resolve_dns=False,
        )
        _check_content_length_header(response.headers, max_bytes, url)
        if len(response.content) > max_bytes:
            limit_mb = max(1, max_bytes // (1024 * 1024))
            raise DocumentExtractionError(
                f"Resposta excede o limite de {limit_mb} MiB em '{url}'."
            )
        return response

    with client.stream("GET", url) as response:
        response.raise_for_status()
        _validate_url_target(
            str(response.url),
            allow_private_hosts=allow_private_hosts,
            resolve_dns=True,
        )
        _check_content_length_header(response.headers, max_bytes, url)
        chunks: list[bytes] = []
        total = 0
        for part in response.iter_bytes():
            total += len(part)
            if total > max_bytes:
                limit_mb = max(1, max_bytes // (1024 * 1024))
                raise DocumentExtractionError(
                    f"Resposta excede o limite de {limit_mb} MiB em '{url}'."
                )
            chunks.append(part)
        return _FetchedResponse(
            content=b"".join(chunks),
            headers=response.headers,
            url=response.url,
        )


def is_url(source: str) -> bool:
    """Verifica se a origem informada é uma URL HTTP/HTTPS."""
    parsed = urlparse(source.strip())
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)


def _report_progress(
    callback: ProgressCallback | None,
    current: int,
    total: int | None,
) -> None:
    """Notifica progresso de forma segura quando um callback está configurado."""
    if callback is not None:
        callback(current, total)


def _detect_encoding_from_sample(sample: bytes) -> str:
    """Detecta a codificação mais provável a partir de uma pequena amostra de bytes."""
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            sample.decode(encoding)
            return encoding
        except UnicodeDecodeError:
            continue
    return "latin-1"


_METADATA_LINE_RE = re.compile(
    r"^(CIDADE|MUNIC[IÍ]PIO|UF|ESTADO|CAMPUS|POLO|LOCALIDADE|REGI[AÃ]O|"
    r"CURSO|CARGO|FUN[CÇ][AÃ]O|[AÁ]REA|LOTA[CÇ][AÃ]O|UNIDADE|[OÓ]RG[AÃ]O|"
    r"EDITAL|PROCESSO|SE[CÇ][AÃ]O|TURNO|ENTRADA)\s*:\s*(.+)$",
    re.IGNORECASE,
)

_ROW_HIGHLIGHT_METADATA_KEYS = {
    "CIDADE",
    "MUNICIPIO",
    "MUNICÍPIO",
    "CAMPUS",
    "POLO",
    "LOCALIDADE",
    "CURSO",
}


def _clean_metadata_text(raw_line: str) -> str:
    """Remove prefixos e marcações simples de Markdown antes de checar metadados."""
    cleaned = raw_line.strip()
    cleaned = re.sub(r"^\s*(?:[#>\-\*\+•]+|\d+\.)\s*", "", cleaned)
    cleaned = cleaned.replace("**", "").replace("__", "").replace("`", "")
    cleaned = cleaned.strip("*_ ")
    return " ".join(cleaned.split())


def _extract_metadata_pairs(lines: Sequence[str]) -> list[tuple[str, str]]:
    """Identifica pares `(CHAVE, VALOR)` (ex.: CIDADE, CURSO, CAMPUS) em linhas."""
    pairs: list[tuple[str, str]] = []
    for raw_line in lines:
        for segment in raw_line.split("|"):
            cleaned = _clean_metadata_text(segment)
            if not cleaned:
                continue
            match = _METADATA_LINE_RE.match(cleaned)
            if match:
                key = match.group(1).upper()
                val = match.group(2).strip()
                if val and len(val) <= 120:
                    pairs.append((key, val))
    return pairs


class _SectionMetadataTracker:
    """Rastreia metadados de seção/cabeçalho ao longo do processamento em streaming."""

    def __init__(self) -> None:
        self._meta: dict[str, str] = {}

    def update_from_lines(self, lines: Sequence[str]) -> bool:
        """Atualiza o contexto de seção a partir de linhas; retorna True se houver mudança."""
        block_pairs = _extract_metadata_pairs(lines)
        if not block_pairs:
            return False

        for key, val in block_pairs:
            if key in self._meta and self._meta[key] != val:
                self._meta.clear()
                break

        for key, val in block_pairs:
            self._meta[key] = val
        return True

    def format(self, extra_pairs: Sequence[tuple[str, str]] = ()) -> str | None:
        """Formata os metadados ativos como `CHAVE: Valor | ...`."""
        combined = dict(self._meta)
        for key, val in extra_pairs:
            if val and key not in combined:
                combined[key] = val
        if not combined:
            return None
        return " | ".join(f"{k}: {v}" for k, v in combined.items())

    def reset(self) -> None:
        """Reinicia os metadados ao trocar de aba ou grupo isolado."""
        self._meta.clear()


def _extract_row_location_metadata(
    headers: Sequence[str] | None,
    values: Sequence[str],
) -> list[tuple[str, str]]:
    """Extrai cidade/campus/curso diretamente de colunas tabulares quando presentes."""
    if not headers:
        return []
    pairs: list[tuple[str, str]] = []
    for idx, header in enumerate(headers):
        if idx >= len(values):
            break
        val = values[idx].strip()
        if not val:
            continue
        norm_header = _clean_metadata_text(header).rstrip(":").upper()
        if norm_header in _ROW_HIGHLIGHT_METADATA_KEYS:
            pairs.append((norm_header, val))
    return pairs


class _TabularEmitter:
    """Normaliza linhas tabulares, detecta cabeçalhos e emite `DocumentChunk`."""

    def __init__(
        self,
        source_label: str,
        group_key: str,
        tracker: _SectionMetadataTracker,
        start_index: int = 0,
        meta_group_key: str | None = None,
    ) -> None:
        self.source_label = source_label
        self.group_key = group_key
        self.meta_group_key = meta_group_key or group_key
        self.tracker = tracker
        self.chunk_idx = start_index
        self.headers: list[str] | None = None

    def process_row(self, location: str, values: list[str]) -> DocumentChunk | None:
        if not any(values):
            return None

        if self.headers is None:
            non_empty = [v for v in values if v]
            if len(non_empty) == 1 and _extract_metadata_pairs(non_empty):
                self.tracker.update_from_lines(non_empty)
                chunk = DocumentChunk(
                    source=self.source_label,
                    location=location,
                    chunk_type="paragraph",
                    text=non_empty[0],
                    group_key=self.meta_group_key,
                    section_info=self.tracker.format(),
                    index=self.chunk_idx,
                )
                self.chunk_idx += 1
                return chunk

            self.headers = [
                val if val else f"Coluna {i + 1}" for i, val in enumerate(values)
            ]
            return None

        if len(values) < len(self.headers):
            values.extend([""] * (len(self.headers) - len(values)))

        formatted, _, _ = format_table_row(self.headers, values)
        extra_meta = _extract_row_location_metadata(self.headers, values)
        chunk = DocumentChunk(
            source=self.source_label,
            location=location,
            chunk_type="table_row",
            text=formatted,
            table_headers=self.headers,
            table_values=values,
            group_key=self.group_key,
            section_info=self.tracker.format(extra_meta),
            index=self.chunk_idx,
        )
        self.chunk_idx += 1
        return chunk


def _read_sample_encoding(file_path: Path) -> tuple[str, str, int]:
    """Lê amostra inicial do arquivo e retorna `(encoding, sample_text, total_bytes)`."""
    total_bytes = file_path.stat().st_size
    with file_path.open("rb") as raw_f:
        sample = raw_f.read(65536)
    encoding = _detect_encoding_from_sample(sample)
    return encoding, sample.decode(encoding, errors="replace"), total_bytes


def _split_pdf_page_into_blocks(text: str) -> list[tuple[str, list[str]]]:
    """Divide o texto de uma página PDF em `(texto_bloco, linhas_originais)`."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []

    raw_blocks = re.split(r"\n\s*\n", normalized)
    blocks: list[tuple[str, list[str]]] = []
    for block in raw_blocks:
        cleaned = block.strip()
        if not cleaned:
            continue
        lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
        # Listões/tabelas sem linha em branco costumam vir em blocos longos de várias linhas.
        if len(lines) > 12:
            for line in lines:
                blocks.append((line, [line]))
        else:
            blocks.append((" ".join(lines), lines))
    return blocks


def _extract_pdf_stream(
    stream: BinaryIO,
    source_label: str,
    progress_callback: ProgressCallback | None = None,
) -> Iterator[DocumentChunk]:
    """Extrai chunks página a página de um PDF sem carregar todas as páginas em RAM."""
    from pypdf.errors import PdfReadError

    reader_cls = globals().get("PdfReader") or __getattr__("PdfReader")
    try:
        reader = reader_cls(stream)
    except PdfReadError as exc:
        raise DocumentExtractionError(
            f"Arquivo PDF inválido ou corrompido ({source_label}): {exc}"
        ) from exc
    except Exception as exc:
        raise DocumentExtractionError(
            f"Falha ao abrir o PDF ({source_label}): {exc}"
        ) from exc

    if reader.is_encrypted:
        try:
            decrypt_result = reader.decrypt("")
        except Exception as exc:
            raise DocumentExtractionError(
                f"PDF protegido por senha ({source_label}). Remova a senha para processá-lo."
            ) from exc
        if decrypt_result == 0:
            raise DocumentExtractionError(
                f"PDF protegido por senha ({source_label}). Remova a senha para processá-lo."
            )

    total_pages = len(reader.pages)
    chunk_idx = 0
    tracker = _SectionMetadataTracker()
    for page_num, page in enumerate(reader.pages, start=1):
        try:
            page_text = page.extract_text() or ""
        except Exception as exc:
            raise DocumentExtractionError(
                f"Erro ao extrair texto da página {page_num} de {source_label}: {exc}"
            ) from exc

        for block_text, block_lines in _split_pdf_page_into_blocks(page_text):
            tracker.update_from_lines(block_lines)
            yield DocumentChunk(
                source=source_label,
                location=f"Página {page_num}",
                chunk_type="paragraph",
                text=block_text,
                group_key="pdf",
                section_info=tracker.format(),
                index=chunk_idx,
            )
            chunk_idx += 1

        _report_progress(progress_callback, page_num, total_pages)


def _extract_docx_stream(
    stream: BinaryIO,
    source_label: str,
    progress_callback: ProgressCallback | None = None,
) -> Iterator[DocumentChunk]:
    """Extrai parágrafos e tabelas de arquivos DOCX na ordem original do documento."""
    from docx import Document
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    _check_zip_uncompressed_limit(stream, source_label)
    try:
        doc = Document(stream)
    except Exception as exc:
        raise DocumentExtractionError(
            f"Arquivo DOCX inválido ou corrompido ({source_label}): {exc}"
        ) from exc

    body_children = list(doc.element.body.iterchildren())
    total_elements = len(body_children)
    chunk_idx = 0
    para_num = 0
    table_num = 0
    tracker = _SectionMetadataTracker()

    for elem_idx, child in enumerate(body_children, start=1):
        if isinstance(child, CT_P):
            paragraph = Paragraph(child, doc)
            raw_lines = [ln.strip() for ln in paragraph.text.splitlines() if ln.strip()]
            text = " ".join(paragraph.text.split())
            if text:
                tracker.update_from_lines(raw_lines)
                para_num += 1
                yield DocumentChunk(
                    source=source_label,
                    location=f"Parágrafo {para_num}",
                    chunk_type="paragraph",
                    text=text,
                    group_key="docx_text",
                    section_info=tracker.format(),
                    index=chunk_idx,
                )
                chunk_idx += 1
        elif isinstance(child, CT_Tbl):
            table = Table(child, doc)
            table_num += 1
            emitter = _TabularEmitter(
                source_label=source_label,
                group_key=f"docx_table_{table_num}",
                tracker=tracker,
                start_index=chunk_idx,
                meta_group_key="docx_text",
            )

            for row_idx, row in enumerate(table.rows, start=1):
                values = [" ".join(cell.text.split()) for cell in row.cells]
                chunk = emitter.process_row(f"Tabela {table_num} - Linha {row_idx}", values)
                if chunk is not None:
                    if chunk.chunk_type == "paragraph":
                        para_num += 1
                    yield chunk
            chunk_idx = emitter.chunk_idx

        _report_progress(progress_callback, elem_idx, total_elements)


def _cell_to_str(value: Any) -> str:
    """Converte o valor de uma célula XLSX para texto limpo de forma determinística."""
    if value is None:
        return ""
    return " ".join(str(value).split())


def _extract_xlsx_stream(
    stream: BinaryIO,
    source_label: str,
    progress_callback: ProgressCallback | None = None,
) -> Iterator[DocumentChunk]:
    """Extrai linhas de planilhas XLSX em modo read-only (streaming XML)."""
    import openpyxl

    _check_zip_uncompressed_limit(stream, source_label)
    try:
        wb = openpyxl.load_workbook(stream, read_only=True, data_only=True)
    except Exception as exc:
        raise DocumentExtractionError(
            f"Planilha XLSX inválida ou protegida ({source_label}): {exc}"
        ) from exc

    try:
        total_rows_est = sum((ws.max_row or 0) for ws in wb.worksheets) or None
        processed_rows = 0
        chunk_idx = 0

        for sheet in wb.worksheets:
            emitter = _TabularEmitter(
                source_label=source_label,
                group_key=f"sheet:{sheet.title}",
                tracker=_SectionMetadataTracker(),
                start_index=chunk_idx,
            )

            for row_num, row in enumerate(sheet.iter_rows(values_only=True), start=1):
                processed_rows += 1
                values = [_cell_to_str(cell) for cell in row]
                # Remove células vazias sobressalentes ao final da linha.
                while values and not values[-1]:
                    values.pop()

                chunk = emitter.process_row(f"Aba '{sheet.title}' - Linha {row_num}", values)
                if chunk is not None:
                    yield chunk
                _report_progress(progress_callback, processed_rows, total_rows_est)
            chunk_idx = emitter.chunk_idx
    finally:
        wb.close()


def _detect_csv_delimiter(sample_text: str, default: str = ",") -> str:
    """Detecta o delimitador de um CSV/TSV a partir de uma amostra inicial."""
    try:
        dialect = csv.Sniffer().sniff(sample_text, delimiters=",;\t|")
        return dialect.delimiter
    except csv.Error:
        first_line = sample_text.splitlines()[0] if sample_text.splitlines() else ""
        for candidate in (";", "\t", "|", ","):
            if candidate in first_line:
                return candidate
        return default


def _extract_csv_from_text_stream(
    text_stream: io.TextIOBase,
    source_label: str,
    delimiter: str,
    total_bytes: int | None = None,
    byte_stream: BinaryIO | None = None,
    progress_callback: ProgressCallback | None = None,
) -> Iterator[DocumentChunk]:
    """Extrai linhas de um arquivo CSV/TSV com seus respectivos cabeçalhos."""
    reader = csv.reader(text_stream, delimiter=delimiter)
    emitter = _TabularEmitter(
        source_label=source_label,
        group_key="csv",
        tracker=_SectionMetadataTracker(),
    )

    for row_num, row in enumerate(reader, start=1):
        values = [" ".join(cell.split()) for cell in row]
        chunk = emitter.process_row(f"Linha {row_num}", values)
        if chunk is not None:
            yield chunk
            if chunk.chunk_type == "table_row" and byte_stream is not None and total_bytes:
                _report_progress(progress_callback, byte_stream.tell(), total_bytes)

    if total_bytes:
        _report_progress(progress_callback, total_bytes, total_bytes)


def _extract_csv_path(
    file_path: Path,
    source_label: str,
    default_delimiter: str = ",",
    progress_callback: ProgressCallback | None = None,
) -> Iterator[DocumentChunk]:
    """Lê CSV/TSV em streaming direto do disco com suporte a arquivos grandes."""
    encoding, sample_text, total_bytes = _read_sample_encoding(file_path)
    delimiter = _detect_csv_delimiter(sample_text, default=default_delimiter)

    with file_path.open("rb") as bin_f:
        text_wrapper = io.TextIOWrapper(bin_f, encoding=encoding, errors="replace", newline="")
        yield from _extract_csv_from_text_stream(
            text_wrapper,
            source_label=source_label,
            delimiter=delimiter,
            total_bytes=total_bytes,
            byte_stream=bin_f,
            progress_callback=progress_callback,
        )


_MD_STRUCTURE_RE = re.compile(r"^\s*(?:#{1,6}\s+|[-*+>]\s+|\d+\.\s+|\||[-*_]{3,}\s*$)")


def _extract_txt_stream(
    text_stream: io.TextIOBase,
    source_label: str,
    total_bytes: int | None = None,
    byte_stream: BinaryIO | None = None,
    progress_callback: ProgressCallback | None = None,
    is_markdown: bool = False,
) -> Iterator[DocumentChunk]:
    """Extrai parágrafos ou linhas de arquivos TXT/MD em streaming linha a linha."""
    buffer: list[str] = []
    block_start_line = 1
    dense_mode = False
    chunk_idx = 0
    tracker = _SectionMetadataTracker()

    def _emit_paragraph(lines: list[str], start_line: int, end_line: int) -> DocumentChunk:
        nonlocal chunk_idx
        loc = f"Linha {start_line}" if start_line == end_line else f"Linhas {start_line}-{end_line}"
        chunk = DocumentChunk(
            source=source_label,
            location=loc,
            chunk_type="paragraph",
            text=" ".join(lines),
            group_key="txt",
            section_info=tracker.format(),
            index=chunk_idx,
        )
        chunk_idx += 1
        return chunk

    for line_num, raw_line in enumerate(text_stream, start=1):
        stripped = " ".join(raw_line.split())
        if not stripped:
            if buffer:
                yield _emit_paragraph(buffer, block_start_line, line_num - 1)
                buffer.clear()
            dense_mode = False
            continue

        is_meta = bool(_extract_metadata_pairs([stripped]))
        is_md_boundary = is_markdown and bool(_MD_STRUCTURE_RE.match(raw_line))

        if is_meta or is_md_boundary:
            if buffer:
                yield _emit_paragraph(buffer, block_start_line, line_num - 1)
                buffer.clear()
            if is_meta:
                tracker.update_from_lines([stripped])
            yield _emit_paragraph([stripped], line_num, line_num)
        elif dense_mode:
            yield _emit_paragraph([stripped], line_num, line_num)
        else:
            if not buffer:
                block_start_line = line_num
            buffer.append(stripped)

            # Listas densas sem linhas em branco viram linhas individuais para não perder granularidade.
            if len(buffer) > 15:
                for offset, buffered_line in enumerate(buffer):
                    yield _emit_paragraph(
                        [buffered_line],
                        block_start_line + offset,
                        block_start_line + offset,
                    )
                buffer.clear()
                dense_mode = True

        if byte_stream is not None and total_bytes and line_num % 200 == 0:
            _report_progress(progress_callback, byte_stream.tell(), total_bytes)

    if buffer:
        last_line = block_start_line + len(buffer) - 1
        yield _emit_paragraph(buffer, block_start_line, last_line)

    if total_bytes:
        _report_progress(progress_callback, total_bytes, total_bytes)


def _extract_txt_path(
    file_path: Path,
    source_label: str,
    progress_callback: ProgressCallback | None = None,
) -> Iterator[DocumentChunk]:
    """Lê arquivos TXT/MD/LOG em streaming com detecção automática de encoding."""
    encoding, _, total_bytes = _read_sample_encoding(file_path)
    is_markdown = file_path.suffix.lower() == ".md"

    with file_path.open("rb") as bin_f:
        text_wrapper = io.TextIOWrapper(bin_f, encoding=encoding, errors="replace")
        yield from _extract_txt_stream(
            text_wrapper,
            source_label=source_label,
            total_bytes=total_bytes,
            byte_stream=bin_f,
            progress_callback=progress_callback,
            is_markdown=is_markdown,
        )


def _extract_tag_lines(tag: Tag) -> list[str]:
    """Extrai linhas de um nó HTML preservando quebras `<br>` sem quebrar tags inline."""
    parts: list[str] = []
    for elem in tag.descendants:
        if isinstance(elem, str):
            parts.append(elem)
        elif getattr(elem, "name", None) == "br":
            parts.append("\n")
    raw_text = "".join(parts)
    lines = [" ".join(line.split()) for line in raw_text.splitlines()]
    return [line for line in lines if line]


def _extract_html_chunks(
    html_content: str | bytes,
    source_label: str,
    progress_callback: ProgressCallback | None = None,
    soup: BeautifulSoup | None = None,
) -> Iterator[DocumentChunk]:
    """Extrai parágrafos, blocos pré-formatados e tabelas HTML com seus cabeçalhos."""
    if soup is None:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html_content, "html.parser")
        for tag in soup(["script", "style", "noscript", "svg", "template"]):
            tag.decompose()

    root: Tag = soup.body if soup.body else soup
    block_tags = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "blockquote", "pre"}
    candidate_nodes = root.find_all(["table", *block_tags])

    total_nodes = len(candidate_nodes) or 1
    chunk_idx = 0
    para_num = 0
    table_num = 0
    tracker = _SectionMetadataTracker()

    for node_idx, node in enumerate(candidate_nodes, start=1):
        if node.name == "table":
            # Tabelas externas usadas apenas para layout (contendo outra <table>) são ignoradas.
            if node.find("table") is not None:
                _report_progress(progress_callback, node_idx, total_nodes)
                continue

            table_num += 1
            headers: list[str] | None = None
            group_key = f"html_table_{table_num}"

            thead = node.find("thead")
            if thead:
                header_tr = thead.find("tr")
                if header_tr:
                    cells = header_tr.find_all(["th", "td"], recursive=False)
                    headers = [
                        " ".join(c.get_text(" ", strip=True).split()) or f"Coluna {i + 1}"
                        for i, c in enumerate(cells)
                    ]

            direct_rows = [
                tr
                for tr in node.find_all("tr")
                if tr.find_parent("table") is node
                and not (thead and tr.find_parent("thead") is not None)
            ]
            non_empty_rows = []
            for tr in direct_rows:
                cells = tr.find_all(["th", "td"], recursive=False)
                values = [" ".join(c.get_text(" ", strip=True).split()) for c in cells]
                if any(values):
                    non_empty_rows.append((cells, values))

            # Tabelas informativas de 1 linha (ex.: cabeçalho de cidade/curso/edital) viram parágrafo.
            if headers is None and len(non_empty_rows) == 1:
                single_cells, single_values = non_empty_rows[0]
                meta_lines: list[str] = []
                for cell in single_cells:
                    meta_lines.extend(_extract_tag_lines(cell))
                tracker.update_from_lines(meta_lines)

                text = " | ".join(v for v in single_values if v)
                if text:
                    para_num += 1
                    yield DocumentChunk(
                        source=source_label,
                        location=f"Bloco {para_num}",
                        chunk_type="paragraph",
                        text=text,
                        group_key="html_text",
                        section_info=tracker.format(),
                        index=chunk_idx,
                    )
                    chunk_idx += 1
                _report_progress(progress_callback, node_idx, total_nodes)
                continue

            for row_idx, (cells, values) in enumerate(non_empty_rows, start=1):
                is_header_row = all(c.name == "th" for c in cells)
                has_colspan = any(
                    str(c.get("colspan", "1")).isdigit() and int(str(c.get("colspan", "1"))) > 1
                    for c in cells
                )
                if headers is None and has_colspan and len(values) == 1:
                    tracker.update_from_lines([values[0]])
                    para_num += 1
                    yield DocumentChunk(
                        source=source_label,
                        location=f"Bloco {para_num}",
                        chunk_type="paragraph",
                        text=values[0],
                        group_key="html_text",
                        section_info=tracker.format(),
                        index=chunk_idx,
                    )
                    chunk_idx += 1
                    continue

                if headers is None and (is_header_row or row_idx == 1):
                    headers = [
                        val if val else f"Coluna {i + 1}"
                        for i, val in enumerate(values)
                    ]
                    continue

                if headers and len(values) < len(headers):
                    values.extend([""] * (len(headers) - len(values)))

                formatted, _, _ = format_table_row(headers, values)
                extra_meta = _extract_row_location_metadata(headers, values)
                yield DocumentChunk(
                    source=source_label,
                    location=f"Tabela {table_num} - Linha {row_idx}",
                    chunk_type="table_row",
                    text=formatted,
                    table_headers=headers,
                    table_values=values,
                    group_key=group_key,
                    section_info=tracker.format(extra_meta),
                    index=chunk_idx,
                )
                chunk_idx += 1
        else:
            # Ignora blocos aninhados dentro de tabelas folha ou dentro de outro bloco (<pre><p>).
            parent_table = node.find_parent("table")
            if parent_table is not None and parent_table.find("table") is None:
                _report_progress(progress_callback, node_idx, total_nodes)
                continue
            if any(node.find_parent(tag_name) is not None for tag_name in block_tags):
                _report_progress(progress_callback, node_idx, total_nodes)
                continue

            if node.name == "pre":
                raw_pre = node.get_text("\n")
                pre_lines = [" ".join(ln.split()) for ln in raw_pre.splitlines()]
                pre_lines = [ln for ln in pre_lines if ln]
                if pre_lines:
                    para_num += 1
                    for line_idx, pre_line in enumerate(pre_lines, start=1):
                        tracker.update_from_lines([pre_line])
                        yield DocumentChunk(
                            source=source_label,
                            location=f"Bloco {para_num} - Linha {line_idx}",
                            chunk_type="paragraph",
                            text=pre_line,
                            group_key=f"html_pre_{para_num}",
                            section_info=tracker.format(),
                            index=chunk_idx,
                        )
                        chunk_idx += 1
            else:
                node_lines = _extract_tag_lines(node)
                tracker.update_from_lines(node_lines)

                text = " ".join(node.get_text(" ", strip=True).split())
                if text:
                    para_num += 1
                    yield DocumentChunk(
                        source=source_label,
                        location=f"Bloco {para_num}",
                        chunk_type="paragraph",
                        text=text,
                        group_key="html_text",
                        section_info=tracker.format(),
                        index=chunk_idx,
                    )
                    chunk_idx += 1

        _report_progress(progress_callback, node_idx, total_nodes)


_LINKED_DOC_EXTENSIONS = tuple(sorted(SUPPORTED_EXTENSIONS))

_CONTENT_TYPE_EXT_MAP = (
    ("application/pdf", ".pdf"),
    ("wordprocessingml", ".docx"),
    ("spreadsheetml", ".xlsx"),
    ("text/tab-separated-values", ".tsv"),
    ("text/csv", ".csv"),
    ("text/markdown", ".md"),
    ("text/plain", ".txt"),
)

_IGNORED_LINK_HINTS = (
    "/tag/",
    "/tags/",
    "/category/",
    "/categoria/",
    "/login",
    "/busca",
    "/search",
    "format=feed",
    "tmpl=component",
)


def _same_domain(host_a: str, host_b: str) -> bool:
    """Verifica se dois hosts pertencem ao mesmo domínio ou subdomínio direto."""
    a = host_a.lower().split(":")[0]
    b = host_b.lower().split(":")[0]
    return a == b or a.endswith(f".{b}") or b.endswith(f".{a}")


def _collect_linked_document_urls(
    soup: BeautifulSoup,
    base_url: str,
    max_links: int = 250,
) -> list[tuple[str, str]]:
    """Coleta links internos relevantes (anexos/listagens) evitando menus de navegação."""
    base_parsed = urlparse(base_url)
    base_clean, _ = urldefrag(base_url)

    content_root = (
        soup.select_one("section#content-section")
        or soup.select_one("[role='main']")
        or soup.select_one("article")
        or soup.select_one("main")
        or soup.select_one("#content")
        or soup.body
        or soup
    )

    doc_links: list[tuple[str, str]] = []
    fallback_links: list[tuple[str, str]] = []
    seen_urls: set[str] = {base_clean}

    for anchor in content_root.find_all("a", href=True):
        if anchor.find_parent(["nav", "header", "footer", "aside"]) is not None:
            continue

        raw_href = str(anchor["href"]).strip()
        if not raw_href or raw_href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue

        resolved = urljoin(base_url, raw_href).replace(" ", "%20")
        clean_url, _ = urldefrag(resolved)
        parsed = urlparse(clean_url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            continue
        if not _same_domain(parsed.netloc, base_parsed.netloc):
            continue
        if clean_url in seen_urls:
            continue

        lower_url = clean_url.lower()
        if any(hint in lower_url for hint in _IGNORED_LINK_HINTS):
            continue

        seen_urls.add(clean_url)
        label = " ".join(anchor.get_text(" ", strip=True).split())
        if parsed.path.lower().endswith(_LINKED_DOC_EXTENSIONS):
            doc_links.append((clean_url, label))
        elif content_root is not soup.body and content_root is not soup:
            fallback_links.append((clean_url, label))

    selected = doc_links if doc_links else fallback_links[:50]
    return selected[:max_links]


def _resolve_response_ext(content_type: str, url_path: str) -> str:
    """Resolve a extensão lógica de uma resposta HTTP pela URL ou Content-Type."""
    url_ext = Path(url_path).suffix.lower()
    if url_ext in SUPPORTED_EXTENSIONS:
        return url_ext
    for mime_hint, ext in _CONTENT_TYPE_EXT_MAP:
        if mime_hint in content_type:
            return ext
    return ".html"


def _extract_bytes_by_ext(
    data: bytes,
    ext: str,
    source_label: str,
    progress_callback: ProgressCallback | None = None,
) -> Iterator[DocumentChunk]:
    """Extrai chunks a partir de bytes em memória usando a extensão já normalizada."""
    if ext == ".pdf":
        yield from _extract_pdf_stream(io.BytesIO(data), source_label, progress_callback)
    elif ext == ".docx":
        yield from _extract_docx_stream(io.BytesIO(data), source_label, progress_callback)
    elif ext in {".xlsx", ".xlsm"}:
        yield from _extract_xlsx_stream(io.BytesIO(data), source_label, progress_callback)
    elif ext in {".csv", ".tsv"}:
        encoding = _detect_encoding_from_sample(data[:65536])
        text = data.decode(encoding, errors="replace")
        default_delim = "\t" if ext == ".tsv" else ","
        delimiter = _detect_csv_delimiter(text[:8192], default=default_delim)
        yield from _extract_csv_from_text_stream(
            io.StringIO(text, newline=""),
            source_label=source_label,
            delimiter=delimiter,
            progress_callback=progress_callback,
        )
    elif ext in {".txt", ".md", ".log"}:
        encoding = _detect_encoding_from_sample(data[:65536])
        text = data.decode(encoding, errors="replace")
        yield from _extract_txt_stream(
            io.StringIO(text),
            source_label=source_label,
            progress_callback=progress_callback,
            is_markdown=(ext == ".md"),
        )
    elif ext in {".html", ".htm"}:
        yield from _extract_html_chunks(data, source_label, progress_callback)
    else:
        raise DocumentExtractionError(
            f"Formato não suportado '{ext}' para o arquivo '{source_label}'."
        )


def _extract_response_chunks(
    response: httpx.Response,
    source_label: str,
    progress_callback: ProgressCallback | None = None,
    soup: BeautifulSoup | None = None,
) -> Iterator[DocumentChunk]:
    """Extrai chunks de uma resposta HTTP conforme o Content-Type/extensão."""
    if soup is not None:
        yield from _extract_html_chunks(
            response.content,
            source_label=source_label,
            progress_callback=progress_callback,
            soup=soup,
        )
        return

    content_type = response.headers.get("content-type", "").lower()
    url_path = urlparse(str(response.url)).path.lower()
    ext = _resolve_response_ext(content_type, url_path)
    yield from _extract_bytes_by_ext(
        response.content,
        ext=ext,
        source_label=source_label,
        progress_callback=progress_callback,
    )


def _extract_from_url(
    url: str,
    progress_callback: ProgressCallback | None = None,
    timeout: float = 20.0,
    follow_links: bool = False,
    max_linked_docs: int = 250,
    allow_private_hosts: bool = False,
    max_response_bytes: int = MAX_RESPONSE_BYTES,
) -> Iterator[DocumentChunk]:
    """Baixa e extrai texto/tabelas de uma URL e, opcionalmente, de seus anexos/subpáginas."""
    from bs4 import BeautifulSoup

    httpx_mod = globals().get("httpx") or __getattr__("httpx")
    _validate_url_target(url, allow_private_hosts=allow_private_hosts, resolve_dns=False)
    limits = httpx_mod.Limits(max_connections=10, max_keepalive_connections=10)

    def _on_request(request: Any) -> None:
        _validate_url_target(
            str(request.url),
            allow_private_hosts=allow_private_hosts,
            resolve_dns=True,
        )

    with httpx_mod.Client(
        timeout=timeout,
        follow_redirects=True,
        limits=limits,
        headers={"User-Agent": DEFAULT_USER_AGENT},
        event_hooks={"request": [_on_request]},
    ) as client:
        try:
            response = _fetch_bounded(
                client=client,
                httpx_mod=httpx_mod,
                url=url,
                max_bytes=max_response_bytes,
                allow_private_hosts=allow_private_hosts,
            )
        except DocumentExtractionError:
            raise
        except httpx_mod.TimeoutException as exc:
            raise DocumentExtractionError(
                f"Tempo limite esgotado ao acessar a URL: {url}"
            ) from exc
        except httpx_mod.HTTPStatusError as exc:
            raise DocumentExtractionError(
                f"Erro HTTP {exc.response.status_code} ao acessar a URL: {url}"
            ) from exc
        except httpx_mod.RequestError as exc:
            raise DocumentExtractionError(
                f"Link offline ou erro de conexão para '{url}': {exc}"
            ) from exc

        content_type = response.headers.get("content-type", "").lower()
        url_path = urlparse(str(response.url)).path.lower()
        resolved_ext = _resolve_response_ext(content_type, url_path)
        is_html_page = resolved_ext in {".html", ".htm"}

        soup: BeautifulSoup | None = None
        linked_urls: list[tuple[str, str]] = []
        if is_html_page:
            soup = BeautifulSoup(response.content, "html.parser")
            if follow_links:
                linked_urls = _collect_linked_document_urls(
                    soup, str(response.url), max_links=max_linked_docs
                )
            for tag in soup(["script", "style", "noscript", "svg", "template"]):
                tag.decompose()

        yield from _extract_response_chunks(
            response,
            source_label=url,
            progress_callback=None if linked_urls else progress_callback,
            soup=soup,
        )

        if not linked_urls:
            return

        total_linked = len(linked_urls)

        def _fetch_child(item: tuple[str, str]) -> list[DocumentChunk]:
            child_url, link_label = item
            label = f"{link_label} ({child_url})" if link_label else child_url
            try:
                child_resp = _fetch_bounded(
                    client=client,
                    httpx_mod=httpx_mod,
                    url=child_url,
                    max_bytes=max_response_bytes,
                    allow_private_hosts=allow_private_hosts,
                )
                return list(_extract_response_chunks(child_resp, source_label=label))
            except (httpx_mod.HTTPError, DocumentExtractionError):
                return []

        with ThreadPoolExecutor(max_workers=8) as executor:
            for done_idx, child_chunks in enumerate(
                executor.map(_fetch_child, linked_urls), start=1
            ):
                yield from child_chunks
                _report_progress(progress_callback, done_idx, total_linked)


def extract_chunks_from_bytes(
    data: bytes,
    filename: str,
    progress_callback: ProgressCallback | None = None,
) -> Iterator[DocumentChunk]:
    """Extrai chunks a partir de bytes em memória (útil para uploads no modo Web/PWA)."""
    ext = Path(filename).suffix.lower()
    yield from _extract_bytes_by_ext(
        data,
        ext=ext,
        source_label=filename,
        progress_callback=progress_callback,
    )


def extract_chunks_from_source(
    source: str | Path,
    progress_callback: ProgressCallback | None = None,
    follow_links: bool = False,
    max_linked_docs: int = 250,
    allow_private_hosts: bool = False,
    max_response_bytes: int = MAX_RESPONSE_BYTES,
) -> Iterator[DocumentChunk]:
    """Identifica o tipo de origem (arquivo local ou URL) e retorna chunks em streaming."""
    if isinstance(source, str) and is_url(source):
        yield from _extract_from_url(
            source.strip(),
            progress_callback=progress_callback,
            follow_links=follow_links,
            max_linked_docs=max_linked_docs,
            allow_private_hosts=allow_private_hosts,
            max_response_bytes=max_response_bytes,
        )
        return

    file_path = Path(source)
    if not file_path.exists():
        raise DocumentExtractionError(f"Arquivo não encontrado: {file_path}")
    if not file_path.is_file():
        raise DocumentExtractionError(f"O caminho informado não é um arquivo: {file_path}")

    ext = file_path.suffix.lower()
    source_label = file_path.name

    if ext == ".pdf":
        with file_path.open("rb") as f:
            yield from _extract_pdf_stream(f, source_label, progress_callback)
    elif ext == ".docx":
        with file_path.open("rb") as f:
            yield from _extract_docx_stream(f, source_label, progress_callback)
    elif ext in {".xlsx", ".xlsm"}:
        with file_path.open("rb") as f:
            yield from _extract_xlsx_stream(f, source_label, progress_callback)
    elif ext in {".csv", ".tsv"}:
        default_delim = "\t" if ext == ".tsv" else ","
        yield from _extract_csv_path(
            file_path,
            source_label,
            default_delimiter=default_delim,
            progress_callback=progress_callback,
        )
    elif ext in {".txt", ".md", ".log"}:
        yield from _extract_txt_path(file_path, source_label, progress_callback)
    elif ext in {".html", ".htm"}:
        from bs4 import BeautifulSoup

        with file_path.open("rb") as f:
            soup = BeautifulSoup(f, "html.parser")
            for tag in soup(["script", "style", "noscript", "svg", "template"]):
                tag.decompose()
            yield from _extract_html_chunks(
                b"",
                source_label,
                progress_callback,
                soup=soup,
            )
    else:
        supported = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        raise DocumentExtractionError(
            f"Extensão '{ext or '(sem extensão)'}' não suportada em '{file_path.name}'. "
            f"Formatos aceitos: {supported}"
        )


def get_source_progress_unit(source: str | Path) -> tuple[str, int | None]:
    """Retorna rótulo da unidade de progresso e total estimado quando disponível."""
    if isinstance(source, str) and is_url(source):
        return ("blocos", None)
    file_path = Path(source)
    if not file_path.exists():
        return ("itens", None)
    ext = file_path.suffix.lower()
    if ext == ".pdf":
        return ("páginas", None)
    if ext in {".csv", ".tsv", ".txt", ".md", ".log"}:
        return ("bytes", os.path.getsize(file_path))
    if ext in {".xlsx", ".xlsm"}:
        return ("linhas", None)
    return ("blocos", None)
