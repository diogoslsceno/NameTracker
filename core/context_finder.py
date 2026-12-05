"""Motor determinístico de normalização, busca de nomes e captura de contexto."""

from __future__ import annotations

import re
import unicodedata
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Iterable, Iterator, Literal, Sequence

_TRANSLIT_MAP: dict[str, str] = {
    "ß": "ss",
    "ẞ": "ss",
    "æ": "ae",
    "Æ": "ae",
    "œ": "oe",
    "Œ": "oe",
    "ø": "o",
    "Ø": "o",
    "ł": "l",
    "Ł": "l",
    "đ": "d",
    "Đ": "d",
    "ð": "d",
    "Ð": "d",
    "þ": "th",
    "Þ": "th",
    "–": "-",
    "—": "--",
    "‘": "'",
    "’": "'",
    "“": '"',
    "”": '"',
    "€": "eur",
    "§": "ss",
}
_TRANSLIT_TABLE = str.maketrans(_TRANSLIT_MAP)


class SearchMode(str, Enum):
    """Modos determinísticos de correspondência de nomes."""

    EXACT = "exata"
    PARTIAL = "parcial"
    FLEXIBLE = "flexivel"


@dataclass(slots=True)
class DocumentChunk:
    """Unidade de texto ou linha tabular produzida em streaming por um extrator."""

    source: str
    location: str
    chunk_type: Literal["paragraph", "table_row"]
    text: str
    table_headers: list[str] | None = None
    table_values: list[str] | None = None
    group_key: str | None = None
    section_info: str | None = None
    index: int = 0


@dataclass(slots=True)
class SearchMatch:
    """Resultado encontrado com bloco principal, contexto vizinho e destaque visual."""

    query_name: str
    matched_text: str
    source: str
    location: str
    chunk_type: Literal["paragraph", "table_row"]
    context_before: list[str]
    matched_block: str
    context_after: list[str]
    match_spans: list[tuple[int, int]] = field(default_factory=list)
    highlighted_block: str = ""
    table_data: dict[str, str] | None = None
    section_info: str | None = None

    @property
    def full_context(self) -> str:
        """Retorna o contexto completo (antes + bloco encontrado + depois)."""
        separator = "\n" if self.chunk_type == "table_row" else "\n\n"
        parts = [*self.context_before, self.matched_block, *self.context_after]
        return separator.join(part for part in parts if part)


def _transliterate_char(ch: str) -> str:
    """Converte um único caractere Unicode em texto ASCII minúsculo equivalente."""
    if ch in _TRANSLIT_MAP:
        return _TRANSLIT_MAP[ch]
    if ch.isascii():
        return ch.lower()
    decomposed = unicodedata.normalize("NFKD", ch)
    parts: list[str] = []
    for sub in decomposed:
        if unicodedata.category(sub).startswith("M"):
            continue
        mapped = _TRANSLIT_MAP.get(sub)
        parts.append(mapped if mapped is not None else sub.lower())
    return "".join(parts)


def normalize_with_mapping(text: str) -> tuple[str, list[tuple[int, int]]]:
    """Normaliza texto removendo acentos, cedilha, caixa e espaços extras.

    Retorna a string normalizada e uma lista paralela mapeando cada índice
    da string normalizada para o intervalo `(inicio, fim)` na string original.
    """
    norm_chars: list[str] = []
    spans: list[tuple[int, int]] = []
    pending_space_span: tuple[int, int] | None = None

    for idx, ch in enumerate(text):
        # Marcas combinantes (ex.: texto Unicode NFD) pertencem ao caractere anterior.
        if unicodedata.category(ch).startswith("M"):
            if spans and pending_space_span is None:
                start, _ = spans[-1]
                spans[-1] = (start, idx + 1)
            continue

        if ch.isspace():
            if norm_chars:
                if pending_space_span is None:
                    pending_space_span = (idx, idx + 1)
                else:
                    pending_space_span = (pending_space_span[0], idx + 1)
            continue

        transliterated = _transliterate_char(ch)
        if not transliterated:
            continue

        for nch in transliterated:
            if nch.isspace():
                if norm_chars:
                    if pending_space_span is None:
                        pending_space_span = (idx, idx + 1)
                    else:
                        pending_space_span = (pending_space_span[0], idx + 1)
                continue

            if pending_space_span is not None:
                norm_chars.append(" ")
                spans.append(pending_space_span)
                pending_space_span = None

            norm_chars.append(nch)
            spans.append((idx, idx + 1))

    return "".join(norm_chars), spans


def normalize_text(text: str) -> str:
    """Normaliza texto removendo acentos, cedilha, maiúsculas e espaços redundantes."""
    if not text:
        return ""
    if text.isascii():
        return " ".join(text.lower().split())
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(
        ch for ch in decomposed if not unicodedata.category(ch).startswith("M")
    )
    return " ".join(stripped.translate(_TRANSLIT_TABLE).lower().split())


def build_search_pattern(
    query_name: str,
    mode: SearchMode = SearchMode.FLEXIBLE,
    max_middle_words: int = 4,
) -> re.Pattern[str] | None:
    """Compila o padrão regex determinístico para um nome e modo de busca."""
    norm_query = normalize_text(query_name)
    if not norm_query:
        return None

    if mode == SearchMode.PARTIAL:
        return re.compile(re.escape(norm_query))

    if mode == SearchMode.EXACT:
        prefix = r"(?<!\w)" if norm_query[0].isalnum() else ""
        suffix = r"(?!\w)" if norm_query[-1].isalnum() else ""
        return re.compile(f"{prefix}{re.escape(norm_query)}{suffix}")

    # Modo FLEXIBLE: permite nomes/preposições intermediários entre os termos.
    tokens = norm_query.split()
    if len(tokens) == 1:
        token = tokens[0]
        prefix = r"(?<!\w)" if token[0].isalnum() else ""
        suffix = r"(?!\w)" if token[-1].isalnum() else ""
        return re.compile(f"{prefix}{re.escape(token)}{suffix}")

    middle_gap = rf"(?:\s+[a-z0-9'-]+\.?){{0,{max(0, max_middle_words)}}}\s+"
    joined_tokens = middle_gap.join(re.escape(token) for token in tokens)
    prefix = r"(?<!\w)" if tokens[0][0].isalnum() else ""
    suffix = r"(?!\w)" if tokens[-1][-1].isalnum() else ""
    return re.compile(f"{prefix}{joined_tokens}{suffix}")


def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Ordena e mescla intervalos de destaque sobrepostos ou adjacentes."""
    if not spans:
        return []
    ordered = sorted(spans)
    merged: list[tuple[int, int]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def highlight_spans(
    text: str,
    spans: list[tuple[int, int]],
    prefix: str = "[[",
    suffix: str = "]]",
) -> str:
    """Insere marcadores visuais ao redor dos trechos correspondentes."""
    merged = _merge_spans(spans)
    if not merged:
        return text

    parts: list[str] = []
    cursor = 0
    for start, end in merged:
        parts.append(text[cursor:start])
        parts.append(f"{prefix}{text[start:end]}{suffix}")
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)


def _extract_orig_spans(
    norm_text: str,
    mapping: list[tuple[int, int]],
    pattern: re.Pattern[str],
) -> list[tuple[int, int]]:
    """Mapeia ocorrências de `pattern` em `norm_text` para offsets na string original."""
    orig_spans: list[tuple[int, int]] = []
    for match in pattern.finditer(norm_text):
        start_idx, end_idx = match.start(), match.end()
        if start_idx >= len(mapping) or end_idx <= start_idx:
            continue
        orig_spans.append((mapping[start_idx][0], mapping[end_idx - 1][1]))
    return _merge_spans(orig_spans)


def find_spans_in_text(text: str, pattern: re.Pattern[str]) -> list[tuple[int, int]]:
    """Encontra todas as ocorrências do padrão e retorna os intervalos no texto original."""
    if not text:
        return []
    norm_fast = normalize_text(text)
    if not norm_fast or pattern.search(norm_fast) is None:
        return []
    norm_text, mapping = normalize_with_mapping(text)
    if not norm_text:
        return []
    return _extract_orig_spans(norm_text, mapping, pattern)


def format_table_row(
    headers: Sequence[str] | None,
    values: Sequence[str],
) -> tuple[str, dict[str, str], list[tuple[int, int]]]:
    """Formata uma linha tabular como `Cabeçalho: Valor | ...`.

    Retorna o texto formatado, o dicionário estruturado `{cabeçalho: valor}` e
    os offsets `(inicio_valor, fim_valor)` de cada célula no texto formatado.
    """
    normalized_headers: list[str] = []
    seen_headers: dict[str, int] = {}

    for col_idx in range(len(values)):
        raw_header = (
            headers[col_idx].strip()
            if headers and col_idx < len(headers) and headers[col_idx].strip()
            else f"Coluna {col_idx + 1}"
        )
        count = seen_headers.get(raw_header, 0) + 1
        seen_headers[raw_header] = count
        header_label = raw_header if count == 1 else f"{raw_header} ({count})"
        normalized_headers.append(header_label)

    table_data: dict[str, str] = {}
    parts: list[str] = []
    value_offsets: list[tuple[int, int]] = []
    cursor = 0

    for col_idx, raw_value in enumerate(values):
        header_label = normalized_headers[col_idx]
        clean_value = raw_value.strip()
        table_data[header_label] = clean_value

        prefix = f"{header_label}: "
        segment = f"{prefix}{clean_value}"
        if col_idx > 0:
            parts.append(" | ")
            cursor += 3

        val_start = cursor + len(prefix)
        val_end = val_start + len(clean_value)
        value_offsets.append((val_start, val_end))
        parts.append(segment)
        cursor += len(segment)

    return "".join(parts), table_data, value_offsets


def parse_names_input(raw_text: str) -> list[str]:
    """Extrai uma lista única de nomes a partir de texto multilinha ou separado por `;`."""
    names: list[str] = []
    seen: set[str] = set()

    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        for item in stripped.split(";"):
            candidate = " ".join(item.split())
            key = normalize_text(candidate)
            if candidate and key and key not in seen:
                seen.add(key)
                names.append(candidate)
    return names


def parse_names_bytes(raw: bytes, source_label: str = "<bytes>") -> list[str]:
    """Decodifica bytes de uma lista de nomes testando encodings comuns (UTF-8/CP1252/Latin-1)."""
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return parse_names_input(raw.decode(encoding))
        except UnicodeDecodeError:
            continue
    raise UnicodeDecodeError(
        "utf-8", b"", 0, 1, f"Não foi possível decodificar o arquivo: {source_label}"
    )


def load_names_from_file(path: str | Path) -> list[str]:
    """Carrega uma lista de nomes de um arquivo `.txt` (um por linha)."""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"Arquivo de nomes não encontrado: {file_path}")
    return parse_names_bytes(file_path.read_bytes(), str(file_path))


@dataclass(slots=True)
class _PendingMatch:
    """Match aguardando os próximos blocos para completar `context_after`."""

    match: SearchMatch
    remaining_after: int


def _compile_queries(
    names: Sequence[str] | str,
    mode: SearchMode,
    max_middle_words: int,
) -> list[tuple[str, re.Pattern[str]]]:
    """Compila todas as consultas válidas preservando a ordem sem duplicatas."""
    raw_names = [names] if isinstance(names, str) else list(names)
    compiled: list[tuple[str, re.Pattern[str]]] = []
    seen: set[str] = set()

    for raw in raw_names:
        clean = " ".join(raw.split())
        norm = normalize_text(clean)
        if not norm or norm in seen:
            continue
        pattern = build_search_pattern(clean, mode=mode, max_middle_words=max_middle_words)
        if pattern is not None:
            seen.add(norm)
            compiled.append((clean, pattern))
    return compiled


def _build_match(
    chunk: DocumentChunk,
    query_name: str,
    matched_block: str,
    spans: list[tuple[int, int]],
    context_before_snapshot: list[str],
    highlight_prefix: str,
    highlight_suffix: str,
    table_data: dict[str, str] | None = None,
) -> SearchMatch:
    """Constrói um `SearchMatch` a partir dos spans encontrados no bloco."""
    first_s, first_e = spans[0]
    return SearchMatch(
        query_name=query_name,
        matched_text=matched_block[first_s:first_e],
        source=chunk.source,
        location=chunk.location,
        chunk_type=chunk.chunk_type,
        context_before=list(context_before_snapshot),
        matched_block=matched_block,
        context_after=[],
        match_spans=spans,
        highlighted_block=highlight_spans(
            matched_block,
            spans,
            prefix=highlight_prefix,
            suffix=highlight_suffix,
        ),
        table_data=table_data,
        section_info=chunk.section_info,
    )


def _match_chunk(
    chunk: DocumentChunk,
    compiled_queries: list[tuple[str, re.Pattern[str]]],
    context_before_snapshot: list[str],
    highlight_prefix: str,
    highlight_suffix: str,
    formatted_table: tuple[str, dict[str, str], list[tuple[int, int]]] | None = None,
) -> list[SearchMatch]:
    """Verifica todas as consultas contra um único `DocumentChunk` normalizando-o uma só vez."""
    results: list[SearchMatch] = []

    if chunk.chunk_type == "table_row" and chunk.table_values is not None:
        formatted_row, table_data, value_offsets = (
            formatted_table
            if formatted_table is not None
            else format_table_row(chunk.table_headers, chunk.table_values)
        )
        # Normaliza cada célula não vazia uma única vez para todas as consultas.
        cells_norm: list[tuple[int, str, str]] = []
        for cell_idx, raw_value in enumerate(chunk.table_values):
            clean_val = raw_value.strip()
            if not clean_val:
                continue
            norm_val = normalize_text(clean_val)
            if norm_val:
                cells_norm.append((cell_idx, clean_val, norm_val))

        if not cells_norm:
            return results

        cell_maps: dict[int, tuple[str, list[tuple[int, int]]]] = {}
        for query_name, pattern in compiled_queries:
            row_spans: list[tuple[int, int]] = []
            for cell_idx, clean_val, norm_val in cells_norm:
                if pattern.search(norm_val) is None:
                    continue
                mapped = cell_maps.get(cell_idx)
                if mapped is None:
                    mapped = normalize_with_mapping(clean_val)
                    cell_maps[cell_idx] = mapped
                cell_spans = _extract_orig_spans(mapped[0], mapped[1], pattern)
                if cell_spans:
                    val_offset = value_offsets[cell_idx][0]
                    for s, e in cell_spans:
                        row_spans.append((val_offset + s, val_offset + e))

            if row_spans:
                results.append(
                    _build_match(
                        chunk=chunk,
                        query_name=query_name,
                        matched_block=formatted_row,
                        spans=_merge_spans(row_spans),
                        context_before_snapshot=context_before_snapshot,
                        highlight_prefix=highlight_prefix,
                        highlight_suffix=highlight_suffix,
                        table_data=table_data,
                    )
                )
        return results

    # Bloco de texto corrido (parágrafo): normaliza o texto uma única vez.
    norm_fast = normalize_text(chunk.text)
    if not norm_fast:
        return results

    mapped_chunk: tuple[str, list[tuple[int, int]]] | None = None
    for query_name, pattern in compiled_queries:
        if pattern.search(norm_fast) is None:
            continue
        if mapped_chunk is None:
            mapped_chunk = normalize_with_mapping(chunk.text)
        spans = _extract_orig_spans(mapped_chunk[0], mapped_chunk[1], pattern)
        if spans:
            results.append(
                _build_match(
                    chunk=chunk,
                    query_name=query_name,
                    matched_block=chunk.text,
                    spans=spans,
                    context_before_snapshot=context_before_snapshot,
                    highlight_prefix=highlight_prefix,
                    highlight_suffix=highlight_suffix,
                )
            )
    return results


def stream_search_chunks(
    chunks: Iterable[DocumentChunk],
    names: Sequence[str] | str,
    mode: SearchMode = SearchMode.FLEXIBLE,
    context_before: int = 1,
    context_after: int = 1,
    max_middle_words: int = 4,
    highlight_prefix: str = "[[",
    highlight_suffix: str = "]]",
) -> Iterator[SearchMatch]:
    """Processa chunks em streaming mantendo consumo de memória constante O(N).

    Para cada correspondência encontrada, captura até `context_before` blocos
    anteriores e até `context_after` blocos posteriores dentro do mesmo grupo
    (ex.: mesma aba de planilha ou mesmo documento).
    """
    compiled = _compile_queries(names, mode=mode, max_middle_words=max_middle_words)
    if not compiled:
        return

    before_limit = max(0, context_before)
    after_limit = max(0, context_after)

    prev_buffer: deque[str] = deque(maxlen=before_limit)
    pending: deque[_PendingMatch] = deque()
    current_group: tuple[str, str | None] | None = None

    for chunk in chunks:
        chunk_group = (chunk.source, chunk.group_key)
        if chunk_group != current_group:
            # Ao mudar de origem, aba ou seção isolada, finaliza pendências sem vazar contexto.
            while pending:
                yield pending.popleft().match
            prev_buffer.clear()
            current_group = chunk_group

        formatted_table: tuple[str, dict[str, str], list[tuple[int, int]]] | None = None
        if chunk.chunk_type == "table_row" and chunk.table_values is not None:
            formatted_table = format_table_row(chunk.table_headers, chunk.table_values)
            chunk_display = formatted_table[0]
        else:
            chunk_display = chunk.text

        # Atualiza matches anteriores que ainda aguardam contexto posterior.
        for item in pending:
            if item.remaining_after > 0:
                item.match.context_after.append(chunk_display)
                item.remaining_after -= 1

        while pending and pending[0].remaining_after == 0:
            yield pending.popleft().match

        # Avalia o chunk atual contra todas as consultas.
        before_snapshot = list(prev_buffer) if before_limit > 0 else []
        found = _match_chunk(
            chunk=chunk,
            compiled_queries=compiled,
            context_before_snapshot=before_snapshot,
            highlight_prefix=highlight_prefix,
            highlight_suffix=highlight_suffix,
            formatted_table=formatted_table,
        )

        for match in found:
            if after_limit == 0:
                yield match
            else:
                pending.append(_PendingMatch(match=match, remaining_after=after_limit))

        if before_limit > 0:
            prev_buffer.append(chunk_display)

    # Esvazia resultados pendentes no fim do fluxo.
    while pending:
        yield pending.popleft().match
