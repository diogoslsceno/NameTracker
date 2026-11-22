"""Ponto de entrada unificado do NameTracker para App Desktop ou Navegador."""

from __future__ import annotations

import argparse

import flet as ft

from ui.app import main


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="nametracker-ui",
        description="Abre o NameTracker como aplicativo desktop ou servidor web no navegador.",
    )
    parser.add_argument(
        "--web",
        action="store_true",
        help="Abre a interface no navegador web em vez da janela desktop nativa.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8550,
        help="Porta HTTP usada no modo --web (padrão: 8550).",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = _parse_args()
    if args.web:
        ft.run(main, view=ft.AppView.WEB_BROWSER, port=args.port)
    else:
        ft.run(main)
