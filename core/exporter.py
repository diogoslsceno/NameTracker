"""Exportação determinística dos blocos encontrados para TXT, CSV e JSON."""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Sequence

from core.context_finder import SearchMatch

ExportFormat = Literal["txt", "csv", "json", "docx"]


def export_to_txt_string(matches: Sequence[SearchMatch]) -> str:
    """Formata todos os resultados encontrados em relatório TXT legível."""
    if not matches:
        return "Nenhum resultado encontrado.\n"

    lines: list[str] = [
        "=" * 72,
        f"NAMETRACKER — {len(matches)} ocorrência(s) encontrada(s)",
        f"Gerado em: {datetime.now(timezone.utc).astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')}",
        "=" * 72,
        "",
    ]

    for idx, match in enumerate(matches, start=1):
        lines.append(f"[{idx}] Nome buscado: {match.query_name}")
        lines.append(f"    Trecho localizado: {match.matched_text}")
        lines.append(f"    Origem: {match.source} | Localização: {match.location}")
        if match.section_info:
            lines.append(f"    Contexto/Cabeçalho: {match.section_info}")
        lines.append("-" * 72)

        if match.context_before:
            lines.append("  [Contexto anterior]")
            for ctx in match.context_before:
                lines.append(f"    {ctx}")

        lines.append("  [Bloco encontrado]")
        lines.append(f"    {match.highlighted_block or match.matched_block}")

        if match.context_after:
            lines.append("  [Contexto posterior]")
            for ctx in match.context_after:
                lines.append(f"    {ctx}")

        lines.append("")

    return "\n".join(lines)


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_csv_cell(value: str) -> str:
    """Neutraliza prefixos interpretáveis como fórmula por planilhas (CWE-1236)."""
    if not value:
        return value
    stripped = value.lstrip(" ")
    if value[0] in _CSV_FORMULA_PREFIXES or (
        stripped and stripped[0] in ("=", "+", "-", "@")
    ):
        return f"'{value}"
    return value


def export_to_csv_string(matches: Sequence[SearchMatch]) -> str:
    """Serializa os resultados encontrados em CSV compatível com planilhas."""
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";")
    writer.writerow(
        [
            "nome_buscado",
            "trecho_localizado",
            "origem",
            "localizacao",
            "cabecalho_secao",
            "tipo_bloco",
            "contexto_anterior",
            "bloco_encontrado",
            "bloco_destacado",
            "contexto_posterior",
            "dados_tabela_json",
        ]
    )

    for match in matches:
        writer.writerow(
            [
                _sanitize_csv_cell(match.query_name),
                _sanitize_csv_cell(match.matched_text),
                _sanitize_csv_cell(match.source),
                _sanitize_csv_cell(match.location),
                _sanitize_csv_cell(match.section_info or ""),
                _sanitize_csv_cell(match.chunk_type),
                _sanitize_csv_cell("\n".join(match.context_before)),
                _sanitize_csv_cell(match.matched_block),
                _sanitize_csv_cell(match.highlighted_block or match.matched_block),
                _sanitize_csv_cell("\n".join(match.context_after)),
                _sanitize_csv_cell(
                    json.dumps(match.table_data, ensure_ascii=False)
                    if match.table_data
                    else ""
                ),
            ]
        )

    return output.getvalue()


def export_to_json_string(matches: Sequence[SearchMatch]) -> str:
    """Serializa os resultados encontrados em JSON estruturado (UTF-8)."""
    payload = {
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(),
        "total_matches": len(matches),
        "matches": [
            {
                "query_name": match.query_name,
                "matched_text": match.matched_text,
                "source": match.source,
                "location": match.location,
                "section_info": match.section_info,
                "chunk_type": match.chunk_type,
                "context_before": match.context_before,
                "matched_block": match.matched_block,
                "highlighted_block": match.highlighted_block or match.matched_block,
                "context_after": match.context_after,
                "match_spans": match.match_spans,
                "table_data": match.table_data,
            }
            for match in matches
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def export_to_docx_bytes(matches: Sequence[SearchMatch]) -> bytes:
    """Gera um documento Word (.docx) formatado com destaque visual nos nomes encontrados."""
    from docx import Document
    from docx.enum.text import WD_COLOR_INDEX
    from docx.shared import Pt, RGBColor

    doc = Document()
    doc.add_heading(
        f"NameTracker — {len(matches)} ocorrência(s) encontrada(s)",
        level=1,
    )
    meta_p = doc.add_paragraph(
        f"Gerado em: {datetime.now(timezone.utc).astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')}"
    )
    if meta_p.runs:
        meta_p.runs[0].font.size = Pt(9)
        meta_p.runs[0].font.color.rgb = RGBColor(0x66, 0x66, 0x66)

    if not matches:
        doc.add_paragraph("Nenhum resultado encontrado.")
    else:
        for idx, match in enumerate(matches, start=1):
            doc.add_heading(f"[{idx}] {match.query_name}", level=2)

            origin_p = doc.add_paragraph()
            origin_run = origin_p.add_run(
                f"Origem: {match.source} | Localização: {match.location}"
            )
            origin_run.font.size = Pt(9)
            origin_run.font.color.rgb = RGBColor(0x55, 0x55, 0x55)

            if match.section_info:
                sec_p = doc.add_paragraph()
                sec_run = sec_p.add_run(match.section_info)
                sec_run.bold = True
                sec_run.font.size = Pt(10)

            for ctx in match.context_before:
                ctx_p = doc.add_paragraph(ctx)
                if ctx_p.runs:
                    ctx_p.runs[0].font.color.rgb = RGBColor(0x66, 0x66, 0x66)

            block_p = doc.add_paragraph()
            text = match.matched_block
            spans = sorted(match.match_spans)
            if not spans:
                block_p.add_run(text)
            else:
                cursor = 0
                for start, end in spans:
                    if start > cursor:
                        block_p.add_run(text[cursor:start])
                    hl_run = block_p.add_run(text[start:end])
                    hl_run.bold = True
                    hl_run.font.highlight_color = WD_COLOR_INDEX.YELLOW
                    cursor = end
                if cursor < len(text):
                    block_p.add_run(text[cursor:])

            for ctx in match.context_after:
                ctx_p = doc.add_paragraph(ctx)
                if ctx_p.runs:
                    ctx_p.runs[0].font.color.rgb = RGBColor(0x66, 0x66, 0x66)

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def export_to_string(matches: Sequence[SearchMatch], fmt: ExportFormat) -> str:
    """Gera representação textual dos resultados para formatos baseados em texto (txt, csv, json)."""
    normalized_fmt = fmt.lower()
    if normalized_fmt == "txt":
        return export_to_txt_string(matches)
    if normalized_fmt == "csv":
        return export_to_csv_string(matches)
    if normalized_fmt == "json":
        return export_to_json_string(matches)
    raise ValueError(
        f"Formato '{fmt}' não é textual. Use export_to_bytes() para docx ou txt|csv|json."
    )


def export_to_bytes(matches: Sequence[SearchMatch], fmt: ExportFormat) -> bytes:
    """Serializa os resultados em bytes para qualquer formato (txt, csv, json ou docx)."""
    normalized_fmt = fmt.lower()
    if normalized_fmt == "docx":
        return export_to_docx_bytes(matches)
    if normalized_fmt in {"txt", "csv", "json"}:
        content = export_to_string(matches, normalized_fmt)  # type: ignore[arg-type]
        encoding = "utf-8-sig" if normalized_fmt == "csv" else "utf-8"
        return content.encode(encoding)
    raise ValueError(
        f"Formato de exportação não suportado: '{fmt}'. Use txt, csv, json ou docx."
    )


def export_results(
    matches: Sequence[SearchMatch],
    output_path: str | Path,
    fmt: ExportFormat | None = None,
) -> Path:
    """Grava os resultados em disco no formato especificado ou inferido pela extensão."""
    path = Path(output_path)
    resolved_fmt: ExportFormat
    if fmt is not None:
        resolved_fmt = fmt
    else:
        ext = path.suffix.lower().lstrip(".")
        if ext not in {"txt", "csv", "json", "docx"}:
            raise ValueError(
                f"Não foi possível inferir o formato pela extensão '{path.suffix}'. "
                "Informe --format txt|csv|json|docx."
            )
        resolved_fmt = ext  # type: ignore[assignment]

    raw_bytes = export_to_bytes(matches, resolved_fmt)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw_bytes)
    return path
