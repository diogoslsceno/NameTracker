"""Interface gráfica multiplataforma em Flet (Desktop, Mobile e Web/PWA)."""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path

import flet as ft

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core import SearchSource, search_sources
from core.context_finder import (  # noqa: E402
    SearchMatch,
    SearchMode,
    _merge_spans,
    load_names_from_file,
    parse_names_input,
)
from core.exporter import ExportFormat, export_to_bytes, export_to_string  # noqa: E402
from core.extractors import SUPPORTED_EXTENSIONS  # noqa: E402

DOCUMENT_EXTENSIONS = [ext.lstrip(".") for ext in sorted(SUPPORTED_EXTENSIONS)]


@dataclass(slots=True)
class SelectedFileSource:
    """Arquivo escolhido pelo usuário (caminho local ou bytes no modo Web)."""

    name: str
    path: str | None = None
    data: bytes | None = None


@dataclass(frozen=True, slots=True)
class _Palette:
    """Cores adaptadas ao tema claro ou escuro."""

    muted_text: str
    card_title: str
    block_bg: str
    block_border: str


def _get_palette(is_dark: bool) -> _Palette:
    """Retorna a paleta visual correspondente ao tema ativo."""
    if is_dark:
        return _Palette(
            muted_text=ft.Colors.GREY_400,
            card_title=ft.Colors.INDIGO_200,
            block_bg=ft.Colors.with_opacity(0.16, ft.Colors.INDIGO_200),
            block_border=ft.Colors.INDIGO_400,
        )
    return _Palette(
        muted_text=ft.Colors.GREY_700,
        card_title=ft.Colors.INDIGO_800,
        block_bg=ft.Colors.INDIGO_50,
        block_border=ft.Colors.INDIGO_200,
    )


def _build_highlighted_spans(
    text: str,
    match_spans: list[tuple[int, int]],
) -> list[ft.TextSpan]:
    """Constrói `ft.TextSpan` destacando visualmente os trechos encontrados."""
    merged = _merge_spans(match_spans)
    if not merged:
        return [ft.TextSpan(text=text)]

    spans: list[ft.TextSpan] = []
    cursor = 0
    highlight_style = ft.TextStyle(
        weight=ft.FontWeight.BOLD,
        color=ft.Colors.BLACK,
        bgcolor=ft.Colors.AMBER_300,
    )

    for start, end in merged:
        if start > cursor:
            spans.append(ft.TextSpan(text=text[cursor:start]))
        spans.append(ft.TextSpan(text=text[start:end], style=highlight_style))
        cursor = end

    if cursor < len(text):
        spans.append(ft.TextSpan(text=text[cursor:]))
    return spans


def _run_search_sync(
    file_sources: list[SelectedFileSource],
    url_text: str,
    names: list[str],
    mode: SearchMode,
    context_window: int,
    follow_links: bool = True,
) -> tuple[list[SearchMatch], list[str]]:
    """Executa a busca determinística em thread separada via pipeline unificado do núcleo."""
    sources: list[SearchSource] = []
    warnings: list[str] = []

    for item in file_sources:
        if item.path:
            sources.append(item.path)
        elif item.data is not None:
            sources.append((item.name, item.data))
        else:
            warnings.append(f"Não foi possível ler '{item.name}'.")

    clean_url = url_text.strip()
    if clean_url:
        sources.append(clean_url)

    matches, search_warnings = search_sources(
        sources=sources,
        names=names,
        mode=mode,
        context_before=context_window,
        context_after=context_window,
        follow_links=follow_links,
    )
    warnings.extend(search_warnings)
    return matches, warnings


def main(page: ft.Page) -> None:
    """Constrói e gerencia a aplicação multiplataforma Flet."""
    page.title = "NameTracker"
    page.theme_mode = ft.ThemeMode.LIGHT
    page.theme = ft.Theme(color_scheme_seed=ft.Colors.INDIGO)
    page.dark_theme = ft.Theme(color_scheme_seed=ft.Colors.INDIGO)
    page.padding = ft.Padding.symmetric(horizontal=16, vertical=12)
    page.scroll = ft.ScrollMode.AUTO

    selected_files: list[SelectedFileSource] = []
    current_matches: list[SearchMatch] = []
    input_focused = False
    scroll_pixels = 0.0
    scroll_min = 0.0
    scroll_max: float | None = None
    scroll_busy = False

    def _on_input_focus(e: ft.ControlEvent) -> None:
        nonlocal input_focused
        input_focused = True

    def _on_input_blur(e: ft.ControlEvent) -> None:
        nonlocal input_focused
        input_focused = False

    file_picker = ft.FilePicker()
    names_picker = ft.FilePicker()
    save_picker = ft.FilePicker()
    clipboard = ft.Clipboard()
    page.services.extend([file_picker, names_picker, save_picker, clipboard])

    def is_dark_mode() -> bool:
        return page.theme_mode == ft.ThemeMode.DARK

    def notify(message: str, is_error: bool = False) -> None:
        page.show_dialog(
            ft.SnackBar(
                content=ft.Text(message, color=ft.Colors.WHITE),
                bgcolor=ft.Colors.RED_700 if is_error else ft.Colors.INDIGO_700,
                show_close_icon=True,
            )
        )

    # --- Cabeçalho + Logo + Alternador de Tema ---
    initial_palette = _get_palette(False)
    logo_icon = ft.Icon(
        ft.Icons.MANAGE_SEARCH_ROUNDED,
        size=26,
        color=initial_palette.card_title,
    )
    logo_badge = ft.Container(
        width=46,
        height=46,
        border_radius=12,
        bgcolor=initial_palette.block_bg,
        border=ft.Border.all(1, initial_palette.block_border),
        alignment=ft.Alignment.CENTER,
        content=logo_icon,
    )
    subtitle_text = ft.Text(
        "Busca determinística de nomes e contexto",
        size=12,
        color=initial_palette.muted_text,
        style=ft.TextStyle(height=1.15),
    )
    theme_button = ft.IconButton(
        icon=ft.Icons.DARK_MODE_OUTLINED,
        tooltip="Ativar tema escuro",
    )

    # --- 1. Origem (Arquivos ou URL) ---
    files_chips_row = ft.Row(wrap=True, spacing=8, run_spacing=8, visible=False)
    url_field = ft.TextField(
        label="URL",
        hint_text="https://...",
        prefix_icon=ft.Icons.LINK,
        border=ft.OutlineInputBorder(border_radius=10),
        dense=True,
        on_focus=_on_input_focus,
        on_blur=_on_input_blur,
    )
    follow_links_switch = ft.Switch(
        label="Seguir subpáginas/anexos da URL",
        value=True,
    )

    def refresh_file_chips() -> None:
        files_chips_row.controls.clear()
        for idx, item in enumerate(selected_files):

            def remove_file(e: ft.ControlEvent, remove_idx: int = idx) -> None:
                del selected_files[remove_idx]
                refresh_file_chips()
                page.update()

            files_chips_row.controls.append(
                ft.Chip(
                    label=ft.Text(item.name, size=12),
                    leading=ft.Icon(ft.Icons.DESCRIPTION, size=16),
                    on_delete=remove_file,
                )
            )
        files_chips_row.visible = bool(selected_files)

    async def on_pick_documents(e: ft.ControlEvent) -> None:
        picked = await file_picker.pick_files(
            dialog_title="Selecionar documentos",
            allow_multiple=True,
            with_data=bool(page.web),
            file_type=ft.FilePickerFileType.CUSTOM,
            allowed_extensions=DOCUMENT_EXTENSIONS,
        )
        if not picked:
            return
        for f in picked:
            selected_files.append(
                SelectedFileSource(name=f.name, path=f.path, data=f.bytes)
            )
        refresh_file_chips()
        page.update()

    def _build_mode_segment(
        value: str,
        title: str,
        description: str,
    ) -> ft.Segment:
        return ft.Segment(
            value=value,
            label=ft.Container(
                padding=ft.Padding.symmetric(horizontal=6, vertical=4),
                content=ft.Text(title),
                tooltip=ft.Tooltip(
                    message=description,
                    prefer_below=False,
                    wait_duration=150,
                    vertical_offset=18,
                    size_constraints=ft.BoxConstraints(max_width=270),
                ),
            ),
        )

    # --- 2. Nomes e Contexto ---
    names_field = ft.TextField(
        label="Nome(s)",
        hint_text="Digite um nome ou vários separados por ';'",
        multiline=False,
        expand=True,
        text_vertical_align=ft.VerticalAlignment.CENTER,
        prefix_icon=ft.Icons.PERSON_SEARCH,
        border=ft.OutlineInputBorder(border_radius=10),
        on_focus=_on_input_focus,
        on_blur=_on_input_blur,
    )

    mode_selector = ft.SegmentedButton(
        selected=[SearchMode.FLEXIBLE.value],
        allow_empty_selection=False,
        allow_multiple_selection=False,
        segments=[
            _build_mode_segment(
                SearchMode.FLEXIBLE.value,
                "Flexível",
                "Aceita nomes do meio (ex.: 'João Silva' encontra 'João Pedro da Silva'). Recomendado para listões.",
            ),
            _build_mode_segment(
                SearchMode.EXACT.value,
                "Exata",
                "Busca o nome completo exato informado, ignorando apenas acentos e maiúsculas. Evita homônimos parciais.",
            ),
            _build_mode_segment(
                SearchMode.PARTIAL.value,
                "Parcial",
                "Encontra qualquer trecho parecido ou incompleto (ex.: 'Silv' encontra 'Silva'). Útil com nome incompleto.",
            ),
        ],
    )

    context_label = ft.Text(
        "Contexto: 1 bloco antes e depois",
        size=13,
        color=_get_palette(False).muted_text,
    )
    context_slider = ft.Slider(
        min=0,
        max=5,
        divisions=5,
        value=1,
        label="{value}",
    )

    def on_context_change(e: ft.ControlEvent) -> None:
        val = int(round(context_slider.value or 0))
        unit = "bloco" if val == 1 else "blocos"
        context_label.value = f"Contexto: {val} {unit} antes e depois"
        page.update()

    context_slider.on_change = on_context_change

    async def on_pick_names_txt(e: ft.ControlEvent) -> None:
        picked = await names_picker.pick_files(
            dialog_title="Selecionar .txt com nomes",
            allow_multiple=False,
            with_data=bool(page.web),
            file_type=ft.FilePickerFileType.CUSTOM,
            allowed_extensions=["txt"],
        )
        if not picked:
            return
        picked_file = picked[0]
        try:
            if picked_file.path:
                loaded = load_names_from_file(picked_file.path)
            elif picked_file.bytes is not None:
                loaded = parse_names_input(
                    picked_file.bytes.decode("utf-8", errors="replace")
                )
            else:
                notify("Não foi possível ler o arquivo de nomes.", is_error=True)
                return
        except Exception as exc:
            notify(f"Erro ao ler nomes: {exc}", is_error=True)
            return

        if not loaded:
            notify("Nenhum nome válido encontrado.", is_error=True)
            return

        existing = parse_names_input(names_field.value or "")
        combined = list(dict.fromkeys([*existing, *loaded]))
        names_field.value = "; ".join(combined)
        notify(f"{len(loaded)} nome(s) carregado(s).")
        page.update()

    # --- 3. Resultados e Exportação ---
    progress_bar = ft.ProgressBar(visible=False)
    summary_text = ft.Text(
        "Aguardando busca.",
        size=13,
        color=_get_palette(False).muted_text,
    )
    results_column = ft.Column(spacing=10)

    async def copy_text_to_clipboard(text_to_copy: str, feedback: str) -> None:
        await clipboard.set(text_to_copy)
        notify(feedback)

    async def on_copy_all(e: ft.ControlEvent) -> None:
        if not current_matches:
            notify("Nenhum resultado para copiar.", is_error=True)
            return
        await copy_text_to_clipboard(
            export_to_string(current_matches, "txt"),
            "Resultados copiados.",
        )

    async def export_format(fmt: ExportFormat) -> None:
        if not current_matches:
            notify("Nenhum resultado para exportar.", is_error=True)
            return
        raw_bytes = export_to_bytes(current_matches, fmt)
        save_path = await save_picker.save_file(
            dialog_title=f"Salvar em {fmt.upper()}",
            file_name=f"resultados_nametracker.{fmt}",
            file_type=ft.FilePickerFileType.CUSTOM,
            allowed_extensions=[fmt],
            src_bytes=raw_bytes,
        )
        if save_path:
            try:
                Path(save_path).write_bytes(raw_bytes)
                notify(f"Exportado para {save_path}")
            except OSError as exc:
                notify(f"Erro ao salvar: {exc}", is_error=True)
        elif page.web or page.platform.is_mobile():
            notify(f"Exportação {fmt.upper()} concluída.")

    def _make_export_handler(fmt: ExportFormat):
        async def _handler(e: ft.ControlEvent) -> None:
            await export_format(fmt)

        return _handler

    _export_specs: tuple[tuple[ExportFormat, str, str], ...] = (
        ("txt", "TXT", ft.Icons.TEXT_SNIPPET),
        ("docx", "DOCX", ft.Icons.ARTICLE),
        ("csv", "CSV", ft.Icons.TABLE_VIEW),
        ("json", "JSON", ft.Icons.DATA_OBJECT),
    )
    export_actions_row = ft.Row(
        wrap=True,
        spacing=8,
        visible=False,
        controls=[
            ft.OutlinedButton("Copiar", icon=ft.Icons.COPY_ALL, on_click=on_copy_all),
            *[
                ft.OutlinedButton(
                    label, icon=icon, on_click=_make_export_handler(fmt)
                )
                for fmt, label, icon in _export_specs
            ],
        ],
    )

    def render_results() -> None:
        nonlocal scroll_pixels, scroll_min, scroll_max
        scroll_pixels = 0.0
        scroll_min = 0.0
        scroll_max = None
        palette = _get_palette(is_dark_mode())
        results_column.controls.clear()
        export_actions_row.visible = bool(current_matches)

        for idx, match in enumerate(current_matches, start=1):

            async def on_copy_single(
                e: ft.ControlEvent,
                item: SearchMatch = match,
                item_idx: int = idx,
            ) -> None:
                section_line = f"\n{item.section_info}" if item.section_info else ""
                block_text = (
                    f"[{item.source} | {item.location}]{section_line}\n{item.full_context}"
                )
                await copy_text_to_clipboard(block_text, f"Bloco #{item_idx} copiado.")

            body_controls: list[ft.Control] = []
            if match.section_info:
                body_controls.append(
                    ft.Row(
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            ft.Icon(
                                ft.Icons.LOCATION_ON_OUTLINED,
                                size=16,
                                color=palette.card_title,
                            ),
                            ft.Text(
                                match.section_info,
                                size=13,
                                weight=ft.FontWeight.W_600,
                                color=palette.card_title,
                                expand=True,
                                selectable=True,
                            ),
                        ],
                    )
                )
            for before_line in match.context_before:
                body_controls.append(
                    ft.Text(before_line, size=13, color=palette.muted_text, selectable=True)
                )

            body_controls.append(
                ft.Container(
                    padding=ft.Padding.all(10),
                    bgcolor=palette.block_bg,
                    border_radius=8,
                    border=ft.Border.all(1, palette.block_border),
                    content=ft.Text(
                        spans=_build_highlighted_spans(
                            match.matched_block, match.match_spans
                        ),
                        size=14,
                        selectable=True,
                    ),
                )
            )

            for after_line in match.context_after:
                body_controls.append(
                    ft.Text(after_line, size=13, color=palette.muted_text, selectable=True)
                )

            results_column.controls.append(
                ft.Card(
                    elevation=1,
                    content=ft.Container(
                        padding=ft.Padding.all(12),
                        content=ft.Column(
                            spacing=6,
                            controls=[
                                ft.Row(
                                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                    controls=[
                                        ft.Row(
                                            spacing=6,
                                            wrap=True,
                                            expand=True,
                                            controls=[
                                                ft.Text(
                                                    f"#{idx} • {match.query_name}",
                                                    weight=ft.FontWeight.BOLD,
                                                    color=palette.card_title,
                                                ),
                                                ft.Text(
                                                    f"{match.source} — {match.location}",
                                                    size=12,
                                                    color=palette.muted_text,
                                                ),
                                            ],
                                        ),
                                        ft.IconButton(
                                            icon=ft.Icons.CONTENT_COPY,
                                            tooltip="Copiar bloco",
                                            on_click=on_copy_single,
                                        ),
                                    ],
                                ),
                                *body_controls,
                            ],
                        ),
                    ),
                )
            )

    def on_toggle_theme(e: ft.ControlEvent) -> None:
        dark = not is_dark_mode()
        page.theme_mode = ft.ThemeMode.DARK if dark else ft.ThemeMode.LIGHT
        theme_button.icon = (
            ft.Icons.LIGHT_MODE_OUTLINED if dark else ft.Icons.DARK_MODE_OUTLINED
        )
        theme_button.tooltip = "Ativar tema claro" if dark else "Ativar tema escuro"

        palette = _get_palette(dark)
        logo_icon.color = palette.card_title
        logo_badge.bgcolor = palette.block_bg
        logo_badge.border = ft.Border.all(1, palette.block_border)
        subtitle_text.color = palette.muted_text
        context_label.color = palette.muted_text
        summary_text.color = palette.muted_text
        if current_matches:
            render_results()
        page.update()

    theme_button.on_click = on_toggle_theme

    search_button = ft.FilledButton("Rastrear", icon=ft.Icons.SEARCH)

    async def on_run_search(e: ft.ControlEvent) -> None:
        names = parse_names_input(names_field.value or "")
        has_source = bool(selected_files) or bool((url_field.value or "").strip())

        if not has_source:
            notify("Selecione um arquivo ou informe uma URL.", is_error=True)
            return
        if not names:
            notify("Informe pelo menos um nome.", is_error=True)
            return

        selected_mode_val = (
            list(mode_selector.selected)[0]
            if mode_selector.selected
            else SearchMode.FLEXIBLE.value
        )
        mode = SearchMode(selected_mode_val)
        context_window = int(round(context_slider.value or 0))

        search_button.disabled = True
        progress_bar.visible = True
        summary_text.value = "Processando..."
        results_column.controls.clear()
        export_actions_row.visible = False
        page.update()

        try:
            matches, warnings = await asyncio.to_thread(
                _run_search_sync,
                list(selected_files),
                url_field.value or "",
                names,
                mode,
                context_window,
                bool(follow_links_switch.value),
            )
            current_matches.clear()
            current_matches.extend(matches)
            render_results()

            if matches:
                summary_text.value = f"{len(matches)} ocorrência(s) encontrada(s)."
            else:
                summary_text.value = "Nenhuma ocorrência encontrada."

            if warnings:
                notify(" | ".join(warnings), is_error=True)
        finally:
            search_button.disabled = False
            progress_bar.visible = False
            page.update()
            await keyboard_listener.focus()

    search_button.on_click = on_run_search
    names_field.on_submit = on_run_search

    def on_page_scroll(e: ft.OnScrollEvent) -> None:
        nonlocal scroll_pixels, scroll_min, scroll_max
        scroll_pixels = float(e.pixels)
        scroll_min = float(e.min_scroll_extent)
        scroll_max = float(e.max_scroll_extent)

    if page.views:
        page.views[0].scroll_interval = 10
        page.views[0].on_scroll = on_page_scroll

    async def _handle_scroll_key(raw_key: str, is_repeat: bool) -> None:
        nonlocal scroll_pixels, scroll_busy
        key = raw_key.replace(" ", "").lower()
        if input_focused and key in {"arrowup", "arrowdown", "home", "end"}:
            return
        if scroll_busy:
            return

        step = 55.0 if is_repeat else 80.0
        dur = 0 if is_repeat else 60
        page_step = float(max(280, int((page.height or 640) * 0.75)))
        step_deltas = {
            "arrowup": -step,
            "pageup": -page_step,
            "arrowdown": step,
            "pagedown": page_step,
        }

        scroll_busy = True
        try:
            if key in step_deltas:
                delta = step_deltas[key]
                if delta > 0 and scroll_max is None:
                    if not is_repeat:
                        await page.scroll_to(delta=40, duration=0)
                    return
                upper = scroll_max if scroll_max is not None else scroll_pixels
                target = max(scroll_min, min(upper, scroll_pixels + delta))
                if abs(target - scroll_pixels) < 0.5:
                    return
                scroll_pixels = target
                await page.scroll_to(
                    offset=target, duration=dur, curve=ft.AnimationCurve.EASE_OUT
                )
            elif key == "home" and not is_repeat:
                if scroll_pixels <= scroll_min + 0.5:
                    return
                scroll_pixels = scroll_min
                await page.scroll_to(
                    offset=scroll_min, duration=150, curve=ft.AnimationCurve.EASE_OUT
                )
            elif key == "end" and not is_repeat:
                if scroll_max is not None and scroll_pixels >= scroll_max - 0.5:
                    return
                target_end = scroll_max if scroll_max is not None else -1
                if scroll_max is not None:
                    scroll_pixels = scroll_max
                await page.scroll_to(
                    offset=target_end, duration=150, curve=ft.AnimationCurve.EASE_OUT
                )
        finally:
            scroll_busy = False

    async def on_key_down(e: ft.KeyDownEvent) -> None:
        await _handle_scroll_key(e.key, is_repeat=False)

    async def on_key_repeat(e: ft.KeyRepeatEvent) -> None:
        await _handle_scroll_key(e.key, is_repeat=True)

    layout = ft.SafeArea(
        content=ft.Container(
            alignment=ft.Alignment.TOP_CENTER,
            content=ft.Container(
                width=900,
                content=ft.Column(
                    spacing=12,
                    controls=[
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            controls=[
                                ft.Row(
                                    spacing=12,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    controls=[
                                        logo_badge,
                                        ft.Column(
                                            spacing=2,
                                            alignment=ft.MainAxisAlignment.CENTER,
                                            controls=[
                                                ft.Text(
                                                    "NameTracker",
                                                    size=22,
                                                    weight=ft.FontWeight.BOLD,
                                                    style=ft.TextStyle(height=1.1),
                                                ),
                                                subtitle_text,
                                            ],
                                        ),
                                    ],
                                ),
                                theme_button,
                            ],
                        ),
                        # 1. Origem
                        ft.Card(
                            elevation=1,
                            content=ft.Container(
                                padding=ft.Padding.all(14),
                                content=ft.Column(
                                    spacing=10,
                                    controls=[
                                        ft.Text(
                                            "1. Documentos ou URL",
                                            weight=ft.FontWeight.W_600,
                                            size=15,
                                        ),
                                        ft.ResponsiveRow(
                                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                            spacing=10,
                                            run_spacing=10,
                                            controls=[
                                                ft.Container(
                                                    col={"xs": 12, "sm": 4},
                                                    content=ft.OutlinedButton(
                                                        "Selecionar arquivos",
                                                        icon=ft.Icons.UPLOAD_FILE,
                                                        on_click=on_pick_documents,
                                                    ),
                                                ),
                                                ft.Container(
                                                    col={"xs": 12, "sm": 8},
                                                    content=url_field,
                                                ),
                                            ],
                                        ),
                                        files_chips_row,
                                        follow_links_switch,
                                    ],
                                ),
                            ),
                        ),
                        # 2. Busca
                        ft.Card(
                            elevation=1,
                            content=ft.Container(
                                padding=ft.Padding.all(14),
                                content=ft.Column(
                                    spacing=10,
                                    controls=[
                                        ft.Text(
                                            "2. Nomes e Contexto",
                                            weight=ft.FontWeight.W_600,
                                            size=15,
                                        ),
                                        ft.Row(controls=[names_field]),
                                        ft.Row(
                                            wrap=True,
                                            spacing=10,
                                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                            controls=[
                                                ft.OutlinedButton(
                                                    "Lista .txt",
                                                    icon=ft.Icons.LIST_ALT,
                                                    on_click=on_pick_names_txt,
                                                ),
                                                mode_selector,
                                            ],
                                        ),
                                        ft.ResponsiveRow(
                                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                            spacing=10,
                                            run_spacing=6,
                                            controls=[
                                                ft.Column(
                                                    col={"xs": 12, "sm": 9},
                                                    spacing=0,
                                                    controls=[
                                                        context_label,
                                                        context_slider,
                                                    ],
                                                ),
                                                ft.Container(
                                                    col={"xs": 12, "sm": 3},
                                                    alignment=ft.Alignment.CENTER_RIGHT,
                                                    content=search_button,
                                                ),
                                            ],
                                        ),
                                    ],
                                ),
                            ),
                        ),
                        # 3. Resultados
                        ft.Card(
                            elevation=1,
                            content=ft.Container(
                                padding=ft.Padding.all(14),
                                content=ft.Column(
                                    spacing=10,
                                    controls=[
                                        ft.Row(
                                            wrap=True,
                                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                            controls=[
                                                ft.Text(
                                                    "3. Resultados",
                                                    weight=ft.FontWeight.W_600,
                                                    size=15,
                                                ),
                                                export_actions_row,
                                            ],
                                        ),
                                        progress_bar,
                                        summary_text,
                                        results_column,
                                    ],
                                ),
                            ),
                        ),
                    ],
                ),
            ),
        )
    )

    keyboard_listener = ft.KeyboardListener(
        content=layout,
        autofocus=True,
        on_key_down=on_key_down,
        on_key_repeat=on_key_repeat,
    )
    page.add(keyboard_listener)


if __name__ == "__main__":
    ft.run(main)
