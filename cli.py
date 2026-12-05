#!/usr/bin/env python3
"""Interface de linha de comando (CLI) determinística para o NameTracker."""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
import time
from pathlib import Path
from typing import Sequence

from core import search_source
from core.context_finder import (
    SearchMatch,
    SearchMode,
    highlight_spans,
    load_names_from_file,
    parse_names_input,
)
from core.exporter import ExportFormat, export_results
from core.extractors import (
    DocumentExtractionError,
    get_source_progress_unit,
    is_url,
)


class _ProgressBar:
    """Barra de progresso leve em stdlib para o terminal (sem dependências externas)."""

    def __init__(self, total: int | None, desc: str, unit: str) -> None:
        self.total = total
        self.desc = desc
        self.unit = unit.strip()
        self.n = 0
        self._is_tty = sys.stderr.isatty()
        self._last_draw = 0.0

    def update(self, delta: int) -> None:
        if delta <= 0:
            return
        self.n += delta
        if not self._is_tty:
            return
        now = time.monotonic()
        if (now - self._last_draw) < 0.08 and (self.total is None or self.n < self.total):
            return
        self._last_draw = now
        self._render()

    def refresh(self) -> None:
        if self._is_tty:
            self._render()

    def _render(self) -> None:
        if self.total and self.total > 0:
            pct = min(100, int((self.n / self.total) * 100))
            msg = f"\r{self.desc}: {pct}% ({self.n}/{self.total} {self.unit})"
        else:
            msg = f"\r{self.desc}: {self.n} {self.unit}"
        sys.stderr.write(msg)
        sys.stderr.flush()

    def close(self) -> None:
        if self._is_tty and (self.n > 0 or self._last_draw > 0):
            sys.stderr.write("\r" + " " * 72 + "\r")
            sys.stderr.flush()


def _format_match_for_terminal(match: SearchMatch, index: int, use_ansi: bool) -> str:
    """Formata uma ocorrência encontrada para exibição clara no terminal."""
    if use_ansi:
        bold_yellow = "\033[1;33;40m"
        cyan = "\033[1;36m"
        dim = "\033[2m"
        reset = "\033[0m"
        block_text = highlight_spans(
            match.matched_block,
            match.match_spans,
            prefix=bold_yellow,
            suffix=reset,
        )
        header = (
            f"{cyan}[{index}] {match.query_name}{reset} "
            f"({match.source} — {match.location})"
        )
        lines = [header]
        if match.section_info:
            lines.append(f"  {cyan}📍 {match.section_info}{reset}")
        for ctx in match.context_before:
            lines.append(f"  {dim}↑ {ctx}{reset}")
        lines.append(f"  ● {block_text}")
        for ctx in match.context_after:
            lines.append(f"  {dim}↓ {ctx}{reset}")
        return "\n".join(lines)

    header = f"[{index}] {match.query_name} ({match.source} — {match.location})"
    lines = [header]
    if match.section_info:
        lines.append(f"  📍 {match.section_info}")
    for ctx in match.context_before:
        lines.append(f"  ↑ {ctx}")
    lines.append(f"  ● {match.highlighted_block or match.matched_block}")
    for ctx in match.context_after:
        lines.append(f"  ↓ {ctx}")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    """Cria o parser de argumentos da CLI."""
    parser = argparse.ArgumentParser(
        prog="nametracker",
        description=(
            "Busca determinística de nomes em documentos (PDF, DOCX, XLSX, CSV, TXT) "
            "e URLs com extração automática de contexto."
        ),
    )
    parser.add_argument(
        "sources",
        nargs="+",
        help="Caminhos de arquivos locais ou URLs (http/https) para analisar.",
    )
    parser.add_argument(
        "-n",
        "--name",
        action="append",
        default=[],
        help="Nome (ou lista separada por ';') a buscar. Pode ser repetido.",
    )
    parser.add_argument(
        "-f",
        "--names-file",
        type=Path,
        default=None,
        help="Arquivo .txt contendo um nome por linha para busca em lote.",
    )
    parser.add_argument(
        "-m",
        "--mode",
        choices=[m.value for m in SearchMode],
        default=SearchMode.FLEXIBLE.value,
        help="Modo de busca: exata, parcial ou flexivel (padrão: flexivel).",
    )
    parser.add_argument(
        "-b",
        "--before",
        type=int,
        default=1,
        help="Quantidade de parágrafos/linhas anteriores para capturar (padrão: 1).",
    )
    parser.add_argument(
        "-a",
        "--after",
        type=int,
        default=1,
        help="Quantidade de parágrafos/linhas posteriores para capturar (padrão: 1).",
    )
    parser.add_argument(
        "-c",
        "--context",
        type=int,
        default=None,
        help="Atalho para definir simultaneamente --before e --after.",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Arquivo de saída para exportação (.txt, .csv, .json ou .docx).",
    )
    parser.add_argument(
        "--format",
        choices=["txt", "csv", "json", "docx"],
        default=None,
        help="Formato de saída explícito (txt, csv, json ou docx).",
    )
    parser.add_argument(
        "--follow-links",
        action="store_true",
        help="Para URLs, segue também links internos de anexos/subpáginas (ex.: listões por curso ou PDFs).",
    )
    parser.add_argument(
        "--allow-private-urls",
        action="store_true",
        help="Permite acessar URLs em localhost/redes privadas (desativado por padrão).",
    )
    parser.add_argument(
        "--no-progress",
        action="store_true",
        help="Desativa a barra de progresso durante o processamento.",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suprime a listagem detalhada no terminal (útil ao exportar para arquivo).",
    )
    return parser


def _collect_names(args: argparse.Namespace) -> list[str]:
    """Reúne e normaliza os nomes vindos de --name e --names-file."""
    collected: list[str] = []
    for raw_name in args.name:
        collected.extend(parse_names_input(raw_name))
    if args.names_file is not None:
        collected.extend(load_names_from_file(args.names_file))
    # Remove duplicatas preservando a ordem informada.
    deduped = list(dict.fromkeys(collected))
    return deduped


def _configure_console_encoding() -> None:
    """Garante saída UTF-8 em consoles Windows/Linux/macOS."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(AttributeError, OSError, ValueError):
                reconfigure(encoding="utf-8", errors="replace")


def _supports_ansi() -> bool:
    """Detecta suporte seguro a cores ANSI no terminal atual."""
    if not sys.stdout.isatty():
        return False
    if os.name != "nt":
        return True
    return any(var in os.environ for var in ("WT_SESSION", "TERM", "ANSICON"))


def main(argv: Sequence[str] | None = None) -> int:
    """Ponto de entrada da CLI."""
    _configure_console_encoding()
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        names = _collect_names(args)
    except (FileNotFoundError, UnicodeDecodeError) as exc:
        print(f"Erro ao ler arquivo de nomes: {exc}", file=sys.stderr)
        return 1

    if not names:
        print(
            "Erro: informe pelo menos um nome com --name (-n) ou --names-file (-f).",
            file=sys.stderr,
        )
        return 1

    context_before = args.context if args.context is not None else args.before
    context_after = args.context if args.context is not None else args.after
    mode = SearchMode(args.mode)

    all_matches: list[SearchMatch] = []
    had_errors = False
    use_ansi = _supports_ansi()

    for source in args.sources:
        label = source if is_url(source) else Path(source).name
        unit, total_est = get_source_progress_unit(source)
        pbar = None
        if not args.no_progress:
            pbar = _ProgressBar(total=total_est, desc=f"Lendo {label}", unit=unit)

        def on_progress(
            current: int,
            total: int | None,
            bar: _ProgressBar | None = pbar,
        ) -> None:
            if bar is None:
                return
            if total is not None and bar.total != total:
                bar.total = total
                bar.refresh()
            delta = current - bar.n
            if delta > 0:
                bar.update(delta)

        try:
            all_matches.extend(
                search_source(
                    source=source,
                    names=names,
                    mode=mode,
                    context_before=context_before,
                    context_after=context_after,
                    follow_links=args.follow_links,
                    progress_callback=on_progress,
                    allow_private_hosts=args.allow_private_urls,
                )
            )
        except DocumentExtractionError as exc:
            had_errors = True
            if pbar is not None:
                pbar.close()
                pbar = None
            print(f"Aviso: {exc}", file=sys.stderr)
        finally:
            if pbar is not None:
                pbar.close()

    if not args.quiet:
        if not all_matches:
            print("Nenhuma ocorrência encontrada para os nomes informados.")
        else:
            print(f"\nTotal de ocorrências encontradas: {len(all_matches)}\n")
            for idx, match in enumerate(all_matches, start=1):
                print(_format_match_for_terminal(match, idx, use_ansi=use_ansi))
                print()

    if args.output is not None:
        try:
            fmt: ExportFormat | None = args.format
            saved = export_results(all_matches, args.output, fmt=fmt)
            print(f"Resultados exportados para: {saved}")
        except (ValueError, OSError) as exc:
            print(f"Erro ao exportar resultados: {exc}", file=sys.stderr)
            return 1

    if had_errors and not all_matches:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
