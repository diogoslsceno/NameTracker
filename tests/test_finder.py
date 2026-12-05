"""Testes unitários completos para o motor determinístico, extratores, exportação e CLI."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Iterator
from unittest.mock import MagicMock, patch

import openpyxl
import pytest
from docx import Document

from cli import main as cli_main
from core.context_finder import (
    DocumentChunk,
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
    export_to_json_string,
    export_to_txt_string,
)
from core.extractors import (
    DocumentExtractionError,
    extract_chunks_from_bytes,
    extract_chunks_from_source,
)


def _make_paragraph_chunks(paragraphs: list[str], source: str = "doc.txt") -> list[DocumentChunk]:
    """Cria chunks de parágrafo auxiliares para testes unitários."""
    return [
        DocumentChunk(
            source=source,
            location=f"Parágrafo {idx}",
            chunk_type="paragraph",
            text=text,
            group_key="doc",
            index=idx - 1,
        )
        for idx, text in enumerate(paragraphs, start=1)
    ]


class TestNormalizationAndSearchModes:
    """Testes de normalização rigorosa e modos exato, parcial e flexível."""

    def test_accents_cedilla_case_and_nfd_unicode(self) -> None:
        assert normalize_text("JOÃO DA CONCEIÇÃO ÁVILA") == "joao da conceicao avila"

        nfd_name = "Joa\u0303o da Conceic\u0327a\u0303o"
        chunks = _make_paragraph_chunks(
            [
                f"Portaria nº 10: Nomear {nfd_name} para o cargo de Analista.",
                "Portaria nº 11: JOÃO DA SILVA assumiu a chefia.",
            ]
        )

        matches_conceicao = list(
            stream_search_chunks(chunks, "Joao da Conceicao", mode=SearchMode.EXACT)
        )
        assert len(matches_conceicao) == 1
        assert matches_conceicao[0].matched_text == nfd_name
        assert f"[[{nfd_name}]]" in matches_conceicao[0].highlighted_block

        matches_silva = list(
            stream_search_chunks(chunks, "Joao Silva", mode=SearchMode.FLEXIBLE)
        )
        assert len(matches_silva) == 1
        assert matches_silva[0].matched_text == "JOÃO DA SILVA"

    def test_compound_names(self) -> None:
        chunks = _make_paragraph_chunks(
            [
                "A servidora Ana Paula Menezes foi designada fiscal do contrato.",
                "Maria Eduarda Vasconcelos assinou o termo de posse.",
                "Paula Fernandes não integra esta lista.",
            ]
        )

        results = list(
            stream_search_chunks(
                chunks,
                ["Ana Paula", "Maria Eduarda"],
                mode=SearchMode.FLEXIBLE,
                context_before=0,
                context_after=0,
            )
        )
        assert len(results) == 2
        assert results[0].query_name == "Ana Paula"
        assert results[0].matched_text == "Ana Paula"
        assert results[1].query_name == "Maria Eduarda"
        assert results[1].matched_text == "Maria Eduarda"

    def test_middle_names_flexible_vs_exact(self) -> None:
        chunks = _make_paragraph_chunks(
            [
                "Despacho favorável a João Pedro Almeida Silva no processo 123/2026.",
                "Despacho favorável a João Silva no processo 456/2026.",
                "João. Silva disse que o prazo encerrou.",
            ]
        )

        flexible = list(
            stream_search_chunks(
                chunks, "João Silva", mode=SearchMode.FLEXIBLE, context_before=0, context_after=0
            )
        )
        assert len(flexible) == 2
        assert flexible[0].matched_text == "João Pedro Almeida Silva"
        assert flexible[1].matched_text == "João Silva"

        exact = list(
            stream_search_chunks(
                chunks, "João Silva", mode=SearchMode.EXACT, context_before=0, context_after=0
            )
        )
        assert len(exact) == 1
        assert exact[0].matched_text == "João Silva"
        assert "456/2026" in exact[0].matched_block

    def test_partial_search_mode(self) -> None:
        chunks = _make_paragraph_chunks(
            ["Candidata: Marianna Albuquerque", "Candidato: Pedro Henrique"]
        )
        partial = list(
            stream_search_chunks(chunks, "Mariann", mode=SearchMode.PARTIAL)
        )
        assert len(partial) == 1
        assert partial[0].matched_text == "Mariann"

        exact = list(
            stream_search_chunks(chunks, "Mariann", mode=SearchMode.EXACT)
        )
        assert exact == []

    def test_homonyms_and_batch_search(self) -> None:
        chunks = _make_paragraph_chunks(
            [
                "Carlos Eduardo Lima (CPF 111.***.***-01) - Aprovado em 1º lugar.",
                "Maria Clara Souza (CPF 222.***.***-02) e Carlos Eduardo Lima (CPF 333.***.***-03) compõem a comissão.",
                "Carlos Eduardo Lima (CPF 444.***.***-04) - Suplente.",
            ]
        )

        matches = list(
            stream_search_chunks(
                chunks,
                ["Carlos Eduardo Lima", "Maria Clara Souza"],
                mode=SearchMode.EXACT,
                context_before=0,
                context_after=0,
            )
        )
        assert len(matches) == 4
        carlos_matches = [m for m in matches if m.query_name == "Carlos Eduardo Lima"]
        maria_matches = [m for m in matches if m.query_name == "Maria Clara Souza"]
        assert len(carlos_matches) == 3
        assert len(maria_matches) == 1
        assert [m.location for m in carlos_matches] == [
            "Parágrafo 1",
            "Parágrafo 2",
            "Parágrafo 3",
        ]

    def test_no_results_found(self) -> None:
        chunks = _make_paragraph_chunks(
            ["Ata de reunião extraordinária sem menção ao candidato."]
        )
        matches = list(
            stream_search_chunks(chunks, "Pessoa Inexistente", mode=SearchMode.FLEXIBLE)
        )
        assert matches == []
        assert "Nenhum resultado encontrado" in export_to_txt_string(matches)


class TestContextWindowAndStreaming:
    """Testes de janela de contexto vizinho e execução em streaming."""

    def test_neighboring_paragraphs_window(self) -> None:
        chunks = _make_paragraph_chunks(
            [
                "SEÇÃO II - NOMEAÇÕES",
                "Considerando o concurso público edital 01/2026:",
                "Fica nomeada Fernanda Costa Ribeiro para o cargo de Auditora.",
                "A posse ocorrerá em até 30 dias.",
                "Publique-se e cumpra-se.",
            ]
        )

        matches = list(
            stream_search_chunks(
                chunks,
                "Fernanda Ribeiro",
                mode=SearchMode.FLEXIBLE,
                context_before=2,
                context_after=2,
            )
        )
        assert len(matches) == 1
        match = matches[0]
        assert match.context_before == [
            "SEÇÃO II - NOMEAÇÕES",
            "Considerando o concurso público edital 01/2026:",
        ]
        assert "Fernanda Costa Ribeiro" in match.matched_block
        assert match.context_after == [
            "A posse ocorrerá em até 30 dias.",
            "Publique-se e cumpra-se.",
        ]
        assert "SEÇÃO II - NOMEAÇÕES" in match.full_context
        assert "Publique-se e cumpra-se." in match.full_context

    def test_streaming_generator_constant_memory(self) -> None:
        consumed = 0

        def lazy_chunks() -> Iterator[DocumentChunk]:
            nonlocal consumed
            for i in range(5000):
                consumed += 1
                text = (
                    "Nomeado Roberto Teste Mendes para comissão."
                    if i == 10
                    else f"Linha genérica número {i} sem o alvo."
                )
                yield DocumentChunk(
                    source="diario_grande.txt",
                    location=f"Linha {i + 1}",
                    chunk_type="paragraph",
                    text=text,
                    group_key="txt",
                    index=i,
                )

        stream = stream_search_chunks(
            lazy_chunks(),
            "Roberto Mendes",
            mode=SearchMode.FLEXIBLE,
            context_before=1,
            context_after=1,
        )
        first_match = next(stream)
        assert first_match.location == "Linha 11"
        assert first_match.context_before == ["Linha genérica número 9 sem o alvo."]
        assert first_match.context_after == ["Linha genérica número 11 sem o alvo."]
        # Garante que o gerador não consumiu os 5.000 itens antes de entregar o match.
        assert consumed < 50


class TestDocumentExtractors:
    """Testes de extração determinística em CSV, XLSX, DOCX, TXT, HTML e tratamento de erros."""

    def test_csv_extraction_with_headers_and_no_header_false_positive(
        self, tmp_path: Path
    ) -> None:
        csv_file = tmp_path / "servidores.csv"
        with csv_file.open("w", encoding="cp1252", newline="") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(["Nome", "Cargo", "Portaria"])
            writer.writerow(["João Silva", "Analista", "123/2026"])
            writer.writerow(["Maria Souza", "Técnica", "124/2026"])

        chunks = list(extract_chunks_from_source(csv_file))
        # Buscar "Cargo" (que é apenas cabeçalho) não deve gerar falso positivo nas linhas.
        header_matches = list(stream_search_chunks(chunks, "Cargo", mode=SearchMode.EXACT))
        assert header_matches == []

        matches = list(
            stream_search_chunks(
                extract_chunks_from_source(csv_file),
                "Joao Silva",
                mode=SearchMode.EXACT,
                context_before=0,
                context_after=0,
            )
        )
        assert len(matches) == 1
        m = matches[0]
        assert m.location == "Linha 2"
        assert m.matched_block == "Nome: João Silva | Cargo: Analista | Portaria: 123/2026"
        assert m.highlighted_block == "Nome: [[João Silva]] | Cargo: Analista | Portaria: 123/2026"
        assert m.table_data == {
            "Nome": "João Silva",
            "Cargo": "Analista",
            "Portaria": "123/2026",
        }

    def test_xlsx_extraction_and_sheet_isolation(self, tmp_path: Path) -> None:
        xlsx_file = tmp_path / "listao.xlsx"
        wb = openpyxl.Workbook()
        ws1 = wb.active
        ws1.title = "Aprovados"
        ws1.append(["Candidato", "Nota", "Situação"])
        ws1.append(["Beatriz Oliveira", 95.5, "Classificada"])

        ws2 = wb.create_sheet("CadastroReserva")
        ws2.append(["Candidato", "Nota", "Situação"])
        ws2.append(["Rafael Teixeira", 82.0, "Reserva"])
        wb.save(xlsx_file)

        matches = list(
            stream_search_chunks(
                extract_chunks_from_source(xlsx_file),
                "Rafael Teixeira",
                mode=SearchMode.EXACT,
                context_before=1,
                context_after=1,
            )
        )
        assert len(matches) == 1
        assert matches[0].location == "Aba 'CadastroReserva' - Linha 2"
        # Contexto da aba anterior não vaza para a nova aba.
        assert matches[0].context_before == []
        assert matches[0].table_data == {
            "Candidato": "Rafael Teixeira",
            "Nota": "82",
            "Situação": "Reserva",
        } or matches[0].table_data == {
            "Candidato": "Rafael Teixeira",
            "Nota": "82.0",
            "Situação": "Reserva",
        }

    def test_docx_paragraphs_and_tables_extraction(self, tmp_path: Path) -> None:
        docx_file = tmp_path / "ata.docx"
        doc = Document()
        doc.add_paragraph("Ata da Sessão Pública de Julgamento.")
        doc.add_paragraph("Participou da comissão o servidor Lucas Andrade Nogueira.")
        table = doc.add_table(rows=2, cols=3)
        table.cell(0, 0).text = "Servidor"
        table.cell(0, 1).text = "Matrícula"
        table.cell(0, 2).text = "Função"
        table.cell(1, 0).text = "Camila Ferreira"
        table.cell(1, 1).text = "99881"
        table.cell(1, 2).text = "Presidente"
        doc.save(docx_file)

        matches = list(
            stream_search_chunks(
                extract_chunks_from_source(docx_file),
                ["Lucas Nogueira", "Camila Ferreira"],
                mode=SearchMode.FLEXIBLE,
                context_before=1,
                context_after=0,
            )
        )
        assert len(matches) == 2
        assert matches[0].chunk_type == "paragraph"
        assert matches[0].location == "Parágrafo 2"
        assert matches[0].context_before == ["Ata da Sessão Pública de Julgamento."]
        assert matches[1].chunk_type == "table_row"
        assert matches[1].table_data == {
            "Servidor": "Camila Ferreira",
            "Matrícula": "99881",
            "Função": "Presidente",
        }

    def test_html_and_url_extraction(self) -> None:
        html = """
        <html>
          <head><script>var ignore = "João Silva";</script></head>
          <body>
            <h1>Diário Oficial Municipal</h1>
            <p>Ato nº 42: Nomeação de servidores efetivos.</p>
            <table>
              <thead><tr><th>Nome</th><th>Cargo</th></tr></thead>
              <tbody>
                <tr><td>Gustavo Henrique Dias</td><td>Procurador</td></tr>
              </tbody>
            </table>
          </body>
        </html>
        """
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {"content-type": "text/html; charset=utf-8"}
        mock_response.url = "https://exemplo.com/diario.html"
        mock_response.content = html.encode("utf-8")
        mock_response.text = html
        mock_response.raise_for_status = MagicMock()

        with patch("core.extractors.httpx.Client") as mock_client_cls:
            mock_client = mock_client_cls.return_value.__enter__.return_value
            mock_client.get.return_value = mock_response

            matches = list(
                stream_search_chunks(
                    extract_chunks_from_source("https://exemplo.com/diario.html"),
                    ["Gustavo Dias", "João Silva"],
                    mode=SearchMode.FLEXIBLE,
                )
            )
        # Script tag deve ser ignorada ("João Silva" estava apenas no <script>).
        assert len(matches) == 1
        assert matches[0].query_name == "Gustavo Dias"
        assert matches[0].table_data == {
            "Nome": "Gustavo Henrique Dias",
            "Cargo": "Procurador",
        }

    def test_url_follow_links_and_pre_list_extraction(self) -> None:
        index_html = """
        <html>
          <body>
            <nav><a href="/images/menu.htm">Menu Ignorado</a></nav>
            <section id="content-section">
              <a href="/images/001.htm">AGROECOLOGIA</a>
              <a href="https://externo.com/outra.htm">Externo Ignorado</a>
            </section>
          </body>
        </html>
        """
        child_html = """
        <html>
          <head><meta http-equiv="Content-Type" content="text/html; charset=UTF-8"></head>
          <body>
            <table><tr><td>CIDADE: <b>ABAETETUBA</b> <br> CURSO: <b>AGROECOLOGIA</b></td></tr></table>
            <pre><p>NOME                           INSCRICAO
ANA EXEMPLO SILVA              100001
BRUNO MODELO COSTA             100002</p></pre>
          </body>
        </html>
        """

        def fake_get(target_url: str) -> MagicMock:
            resp = MagicMock()
            resp.status_code = 200
            resp.headers = {"content-type": "text/html"}
            resp.url = target_url
            resp.raise_for_status = MagicMock()
            if target_url.endswith("001.htm"):
                resp.content = child_html.encode("utf-8")
            else:
                resp.content = index_html.encode("utf-8")
            return resp

        with patch("core.extractors.httpx.Client") as mock_client_cls:
            mock_client = mock_client_cls.return_value.__enter__.return_value
            mock_client.get.side_effect = fake_get

            matches = list(
                stream_search_chunks(
                    extract_chunks_from_source(
                        "https://portal.exemplo.com/resultados",
                        follow_links=True,
                    ),
                    "Ana Silva",
                    mode=SearchMode.FLEXIBLE,
                    context_before=1,
                    context_after=1,
                )
            )

        assert len(matches) == 1
        assert "AGROECOLOGIA" in matches[0].source
        assert matches[0].section_info == "CIDADE: ABAETETUBA | CURSO: AGROECOLOGIA"
        assert "CIDADE: ABAETETUBA | CURSO: AGROECOLOGIA" in export_to_txt_string(matches)
        assert matches[0].context_before == ["NOME INSCRICAO"]
        assert matches[0].matched_block == "ANA EXEMPLO SILVA 100001"
        assert matches[0].context_after == ["BRUNO MODELO COSTA 100002"]
        # Garante que menu fora de #content-section e domínio externo não foram buscados.
        fetched_urls = [call.args[0] for call in mock_client.get.call_args_list]
        assert "https://portal.exemplo.com/images/001.htm" in fetched_urls
        assert "https://portal.exemplo.com/images/menu.htm" not in fetched_urls
        assert "https://externo.com/outra.htm" not in fetched_urls

    def test_friendly_errors_for_missing_corrupted_and_unsupported_files(
        self, tmp_path: Path
    ) -> None:
        with pytest.raises(DocumentExtractionError, match="não encontrado"):
            list(extract_chunks_from_source(tmp_path / "inexistente.pdf"))

        bad_ext = tmp_path / "arquivo.xyz"
        bad_ext.write_text("conteudo", encoding="utf-8")
        with pytest.raises(DocumentExtractionError, match="não suportada"):
            list(extract_chunks_from_source(bad_ext))

        corrupted_pdf = tmp_path / "quebrado.pdf"
        corrupted_pdf.write_bytes(b"nao e um pdf valido")
        with pytest.raises(DocumentExtractionError, match="PDF inválido"):
            list(extract_chunks_from_source(corrupted_pdf))

    def test_pdf_multipage_and_encrypted_error(self, tmp_path: Path) -> None:
        pdf_file = tmp_path / "diario.pdf"
        pdf_file.write_bytes(b"%PDF-1.4 stub")

        page1 = MagicMock()
        page1.extract_text.return_value = "CAPA DO DIÁRIO OFICIAL\n\nSumário de atos."
        page2 = MagicMock()
        page2.extract_text.return_value = (
            "Portaria 55/2026\n\n"
            "Nomear Mariana Vasconcelos Pereira para o cargo.\n\n"
            "Efeitos imediatos."
        )

        mock_reader = MagicMock()
        mock_reader.is_encrypted = False
        mock_reader.pages = [page1, page2]

        with patch("core.extractors.PdfReader", return_value=mock_reader):
            matches = list(
                stream_search_chunks(
                    extract_chunks_from_source(pdf_file),
                    "Mariana Pereira",
                    mode=SearchMode.FLEXIBLE,
                    context_before=1,
                    context_after=1,
                )
            )

        assert len(matches) == 1
        assert matches[0].location == "Página 2"
        assert matches[0].context_before == ["Portaria 55/2026"]
        assert matches[0].context_after == ["Efeitos imediatos."]

        # PDF protegido por senha
        encrypted_reader = MagicMock()
        encrypted_reader.is_encrypted = True
        encrypted_reader.decrypt.return_value = 0

        with patch("core.extractors.PdfReader", return_value=encrypted_reader):
            with pytest.raises(DocumentExtractionError, match="protegido por senha"):
                list(extract_chunks_from_source(pdf_file))

    def test_extract_from_bytes_txt(self) -> None:
        raw = "Primeiro bloco\n\nSegundo bloco com Helena Martins\n\nTerceiro bloco".encode(
            "utf-8"
        )
        chunks = list(extract_chunks_from_bytes(raw, "aviso.txt"))
        matches = list(stream_search_chunks(chunks, "Helena Martins", context_before=1, context_after=1))
        assert len(matches) == 1
        assert matches[0].context_before == ["Primeiro bloco"]
        assert matches[0].context_after == ["Terceiro bloco"]

    def test_dense_txt_list_and_local_html_charset(self, tmp_path: Path) -> None:
        dense_txt = tmp_path / "listao_denso.txt"
        lines = [f"Candidato {i}" for i in range(1, 20)]
        lines[17] = "Candidata Joana Ribeiro da Costa"
        dense_txt.write_text("\n".join(lines), encoding="utf-8")

        chunks = list(extract_chunks_from_source(dense_txt))
        assert len(chunks) == 19
        matches = list(
            stream_search_chunks(chunks, "Joana Costa", context_before=1, context_after=1)
        )
        assert len(matches) == 1
        assert matches[0].matched_block == "Candidata Joana Ribeiro da Costa"
        assert matches[0].context_after == ["Candidato 19"]

        html_latin1 = tmp_path / "ata.html"
        html_latin1.write_bytes(
            (
                '<html><head><meta charset="iso-8859-1"></head>'
                "<body><p>Nomeado Antônio Conceição.</p></body></html>"
            ).encode("iso-8859-1")
        )
        html_matches = list(
            stream_search_chunks(
                extract_chunks_from_source(html_latin1),
                "Antonio Conceicao",
                mode=SearchMode.EXACT,
            )
        )
        assert len(html_matches) == 1
        assert html_matches[0].matched_text == "Antônio Conceição"

    def test_city_metadata_generalized_across_md_txt_pdf_docx_xlsx_csv(
        self, tmp_path: Path
    ) -> None:
        # 1. Markdown (.md) com troca de cidade/curso e formatação Markdown
        md_file = tmp_path / "resultados.md"
        md_file.write_text(
            "# CIDADE: ABAETETUBA\n"
            "## **Curso:** Agroecologia\n"
            "- Ana Exemplo Silva\n"
            "- Bruno Modelo Costa\n\n"
            "## **Cidade:** Belém\n"
            "### Curso: Direito\n"
            "- João Pedro Almeida\n",
            encoding="utf-8",
        )
        md_matches = list(
            stream_search_chunks(
                extract_chunks_from_source(md_file),
                ["Ana Silva", "João Pedro Almeida"],
                mode=SearchMode.FLEXIBLE,
                context_before=0,
                context_after=0,
            )
        )
        assert len(md_matches) == 2
        assert md_matches[0].section_info == "CIDADE: ABAETETUBA | CURSO: Agroecologia"
        assert md_matches[1].section_info == "CIDADE: Belém | CURSO: Direito"

        # Bytes .md (modo Web/PWA)
        md_bytes_matches = list(
            stream_search_chunks(
                extract_chunks_from_bytes(md_file.read_bytes(), "resultados.md"),
                "Ana Silva",
                mode=SearchMode.FLEXIBLE,
            )
        )
        assert len(md_bytes_matches) == 1
        assert md_bytes_matches[0].section_info == "CIDADE: ABAETETUBA | CURSO: Agroecologia"

        # 2. PDF multipágina (cidade na página 1, candidato na página 2)
        pdf_file = tmp_path / "listao.pdf"
        pdf_file.write_bytes(b"%PDF-1.4 stub")
        p1 = MagicMock()
        p1.extract_text.return_value = "CIDADE: CASTANHAL\nCURSO: Sistemas de Informação"
        p2 = MagicMock()
        p2.extract_text.return_value = "Aprovada: Camila Rocha Souza"
        mock_reader = MagicMock()
        mock_reader.is_encrypted = False
        mock_reader.pages = [p1, p2]
        with patch("core.extractors.PdfReader", return_value=mock_reader):
            pdf_matches = list(
                stream_search_chunks(extract_chunks_from_source(pdf_file), "Camila Souza")
            )
        assert len(pdf_matches) == 1
        assert pdf_matches[0].section_info == "CIDADE: CASTANHAL | CURSO: Sistemas de Informação"

        # 3. DOCX com parágrafo de cidade antes da tabela
        docx_file = tmp_path / "ata_cidade.docx"
        doc = Document()
        doc.add_paragraph("CIDADE: ALTAMIRA")
        doc.add_paragraph("CURSO: Medicina")
        tbl = doc.add_table(rows=2, cols=2)
        tbl.cell(0, 0).text = "Candidato"
        tbl.cell(0, 1).text = "Pontuação"
        tbl.cell(1, 0).text = "Rafael Mendes"
        tbl.cell(1, 1).text = "780.5"
        doc.save(docx_file)
        docx_matches = list(
            stream_search_chunks(extract_chunks_from_source(docx_file), "Rafael Mendes")
        )
        assert len(docx_matches) == 1
        assert docx_matches[0].section_info == "CIDADE: ALTAMIRA | CURSO: Medicina"

        # 4. XLSX com linha de cabeçalho de cidade antes da tabela + coluna Cidade
        xlsx_file = tmp_path / "aprovados.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Classificados"
        ws.append(["CIDADE: MARABÁ"])
        ws.append(["Nome", "Curso", "Nota"])
        ws.append(["Beatriz Lima", "Engenharia Civil", 710.0])
        wb.save(xlsx_file)
        xlsx_matches = list(
            stream_search_chunks(extract_chunks_from_source(xlsx_file), "Beatriz Lima")
        )
        assert len(xlsx_matches) == 1
        assert xlsx_matches[0].section_info == "CIDADE: MARABÁ | CURSO: Engenharia Civil"

        # 5. CSV com coluna Cidade
        csv_file = tmp_path / "lista.csv"
        csv_file.write_text(
            "Nome;Cidade;Curso\nLucas Ferreira;Santarém;Direito\n",
            encoding="utf-8",
        )
        csv_matches = list(
            stream_search_chunks(extract_chunks_from_source(csv_file), "Lucas Ferreira")
        )
        assert len(csv_matches) == 1
        assert csv_matches[0].section_info == "CIDADE: Santarém | CURSO: Direito"


class TestExporterAndCLI:
    """Testes de exportação TXT/CSV/JSON, carregamento de nomes e execução CLI."""

    def test_export_formats(self, tmp_path: Path) -> None:
        chunks = _make_paragraph_chunks(
            ["Texto inicial", "Nomeação de Bruno César Almeida", "Texto final"]
        )
        matches = list(
            stream_search_chunks(
                chunks, "Bruno Almeida", mode=SearchMode.FLEXIBLE, context_before=1, context_after=1
            )
        )

        txt_path = export_results(matches, tmp_path / "saida.txt")
        csv_path = export_results(matches, tmp_path / "saida.csv")
        json_path = export_results(matches, tmp_path / "saida.json")
        docx_path = export_results(matches, tmp_path / "saida.docx")

        assert "[[Bruno César Almeida]]" in txt_path.read_text(encoding="utf-8")
        assert "Bruno Almeida" in csv_path.read_text(encoding="utf-8-sig")

        parsed = json.loads(json_path.read_text(encoding="utf-8"))
        assert parsed["total_matches"] == 1
        assert parsed["matches"][0]["matched_text"] == "Bruno César Almeida"
        assert parsed["matches"][0]["context_before"] == ["Texto inicial"]
        assert parsed["matches"][0]["context_after"] == ["Texto final"]

        exported_doc = Document(docx_path)
        doc_texts = [p.text for p in exported_doc.paragraphs]
        assert any("Bruno César Almeida" in t for t in doc_texts)
        assert any("Texto inicial" in t for t in doc_texts)
        assert any("Texto final" in t for t in doc_texts)
        bold_runs = [
            run.text
            for p in exported_doc.paragraphs
            for run in p.runs
            if run.bold
        ]
        assert "Bruno César Almeida" in bold_runs
        assert export_to_bytes(matches, "docx").startswith(b"PK")

        assert "Bruno César Almeida" in export_to_csv_string(matches)
        assert "Bruno César Almeida" in export_to_json_string(matches)

    def test_names_file_and_cli_execution(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        doc_txt = tmp_path / "diario.txt"
        doc_txt.write_text(
            "Edital 2026\n\nFica convocada Juliana Teste Rocha.\n\nPrazo de 5 dias.",
            encoding="utf-8",
        )
        names_file = tmp_path / "nomes.txt"
        names_file.write_text(
            "# Lista de conferência\nJuliana Rocha\nPessoa Ausente\n",
            encoding="utf-8",
        )
        output_json = tmp_path / "relatorio.json"

        assert parse_names_input("Ana\n# comentario\nAna; Pedro") == ["Ana", "Pedro"]
        assert load_names_from_file(names_file) == ["Juliana Rocha", "Pessoa Ausente"]

        exit_code = cli_main(
            [
                str(doc_txt),
                "-f",
                str(names_file),
                "-m",
                "flexivel",
                "-c",
                "1",
                "-o",
                str(output_json),
                "--no-progress",
            ]
        )
        assert exit_code == 0
        captured = capsys.readouterr()
        assert "Total de ocorrências encontradas: 1" in captured.out
        assert "Juliana Teste Rocha" in captured.out
        assert output_json.exists()

    def test_ui_helpers_smoke(self, tmp_path: Path) -> None:
        import main as app_entry
        from ui.app import (
            SelectedFileSource,
            _build_highlighted_spans,
            _get_palette,
            _run_search_sync,
        )

        assert callable(app_entry.main)
        light = _get_palette(False)
        dark = _get_palette(True)
        assert light.block_bg != dark.block_bg

        spans = _build_highlighted_spans("Nome: João Silva", [(6, 16)])
        assert len(spans) == 2
        assert spans[0].text == "Nome: "
        assert spans[1].text == "João Silva"

        txt_file = tmp_path / "lote.txt"
        txt_file.write_text("Ata\n\nAprovado Diego Martins Costa.\n\nFim.", encoding="utf-8")

        matches, warnings = _run_search_sync(
            file_sources=[SelectedFileSource(name="lote.txt", path=str(txt_file))],
            url_text="",
            names=["Diego Costa"],
            mode=SearchMode.FLEXIBLE,
            context_window=1,
        )
        assert warnings == []
        assert len(matches) == 1
        assert matches[0].matched_text == "Diego Martins Costa"

    def test_normalization_parity_and_unified_search_sources(self, tmp_path: Path) -> None:
        from io import BytesIO
        from core import search_sources
        from core.context_finder import normalize_with_mapping

        samples = [
            "",
            "   ",
            "JOÃO DA CONCEIÇÃO ÁVILA",
            "Joa\u0303o da Conceic\u0327a\u0303o",
            "Straße æther œil Øresund Łódź Ðorđe Þór",
            "Portaria nº 10 — “Teste” ‘A’",
        ]
        for sample in samples:
            assert normalize_text(sample) == normalize_with_mapping(sample)[0]

        # DOCX via URL + .tsv + arquivo inexistente via search_sources
        doc = Document()
        doc.add_paragraph("Aprovada: Marina Costa Azevedo")
        buf = BytesIO()
        doc.save(buf)

        resp = MagicMock()
        resp.status_code = 200
        resp.headers = {
            "content-type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        }
        resp.url = "https://exemplo.com/resultado.docx"
        resp.content = buf.getvalue()
        resp.raise_for_status = MagicMock()

        tsv_file = tmp_path / "lista.tsv"
        tsv_file.write_text("Nome\tCargo\nRafael Lima\tAnalista\n", encoding="utf-8")

        with patch("core.extractors.httpx.Client") as mock_client_cls:
            mock_client_cls.return_value.__enter__.return_value.get.return_value = resp
            matches, warnings = search_sources(
                sources=[
                    str(tsv_file),
                    ("aviso.log", b"Registro: Beatriz Gomes Silva\n"),
                    "https://exemplo.com/resultado.docx",
                    str(tmp_path / "nao_existe.pdf"),
                ],
                names=["Rafael Lima", "Beatriz Silva", "Marina Azevedo"],
                mode=SearchMode.FLEXIBLE,
                context_before=0,
                context_after=0,
            )

        assert len(matches) == 3
        assert {m.matched_text for m in matches} == {
            "Rafael Lima",
            "Beatriz Gomes Silva",
            "Marina Costa Azevedo",
        }
        assert len(warnings) == 1
        assert "não encontrado" in warnings[0]

    def test_security_ssrf_response_limit_csv_sanitization_and_cp1252_bytes(self) -> None:
        from core import parse_names_bytes
        from core.context_finder import SearchMatch

        # 1. Decoding cp1252 e utf-8-sig em bytes (upload Web)
        raw_cp1252 = "João Conceição\r\nAna Cláudia\r\n".encode("cp1252")
        assert parse_names_bytes(raw_cp1252, "nomes.txt") == ["João Conceição", "Ana Cláudia"]

        # 2. CSV Formula Injection (CWE-1236)
        risky_match = SearchMatch(
            query_name="=CMD|' /C calc'!A0",
            matched_text="=CMD|' /C calc'!A0",
            source="+evil.pdf",
            location="-Linha 1",
            chunk_type="paragraph",
            context_before=["@before"],
            matched_block="=1+1 João",
            context_after=["-after"],
            match_spans=[],
            highlighted_block="=1+1 João",
            section_info="=SEC",
        )
        csv_out = export_to_csv_string([risky_match])
        assert "'=CMD" in csv_out
        assert "'+evil.pdf" in csv_out
        assert "'-Linha 1" in csv_out
        assert "'@before" in csv_out
        assert "'=1+1 João" in csv_out
        assert "'-after" in csv_out
        assert "'=SEC" in csv_out

        # 3. Bloqueio SSRF de destinos locais/privados (padrão) e opt-in explícito
        for blocked_url in (
            "http://127.0.0.1:8080/lista.html",
            "http://localhost/admin",
            "http://169.254.169.254/latest/meta-data/",
        ):
            with pytest.raises(DocumentExtractionError, match="Acesso bloqueado"):
                list(extract_chunks_from_source(blocked_url))

        # Redirecionamento para IP privado também é bloqueado
        redir_resp = MagicMock()
        redir_resp.status_code = 200
        redir_resp.headers = {"content-type": "text/html"}
        redir_resp.url = "http://127.0.0.1/internal"
        redir_resp.content = "<p>João Silva</p>".encode("utf-8")
        redir_resp.raise_for_status = MagicMock()
        with patch("core.extractors.httpx.Client") as mock_client_cls:
            mock_client_cls.return_value.__enter__.return_value.get.return_value = redir_resp
            with pytest.raises(DocumentExtractionError, match="Acesso bloqueado"):
                list(extract_chunks_from_source("https://exemplo.com/redirect"))

            # Com allow_private_hosts=True, o acesso local explícito é permitido
            allowed_chunks = list(
                extract_chunks_from_source(
                    "http://127.0.0.1/internal",
                    allow_private_hosts=True,
                )
            )
            assert len(allowed_chunks) == 1
            assert allowed_chunks[0].text == "João Silva"

        # 4. Limite de tamanho por resposta HTTP
        huge_resp = MagicMock()
        huge_resp.status_code = 200
        huge_resp.headers = {"content-type": "text/plain", "content-length": "2048"}
        huge_resp.url = "https://exemplo.com/grande.txt"
        huge_resp.content = b"x" * 2048
        huge_resp.raise_for_status = MagicMock()
        with patch("core.extractors.httpx.Client") as mock_client_cls:
            mock_client_cls.return_value.__enter__.return_value.get.return_value = huge_resp
            with pytest.raises(DocumentExtractionError, match="excede o limite"):
                list(
                    extract_chunks_from_source(
                        "https://exemplo.com/grande.txt",
                        max_response_bytes=1024,
                    )
                )

        # 5. Streaming real via httpx.MockTransport + aborto ao exceder max_bytes
        import httpx
        from core.extractors import _fetch_bounded

        transport = httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                content=b"A" * 512 if "ok" in str(req.url) else b"B" * 2048,
                headers={"content-type": "text/plain"},
            )
        )
        with httpx.Client(transport=transport) as real_client:
            ok_resp = _fetch_bounded(
                real_client, httpx, "https://example.invalid/ok.txt", 1024, False
            )
            assert ok_resp.content == b"A" * 512
            with pytest.raises(DocumentExtractionError, match="excede o limite"):
                _fetch_bounded(
                    real_client, httpx, "https://example.invalid/big.txt", 1024, False
                )

        # 6. Testes adversariais adicionais (IPv6-mapped SSRF, DNS SSRF, Zip Bomb, CSV com espaços)
        from core.extractors import _check_zip_uncompressed_limit, _validate_url_target
        import io as _io
        import zipfile as _zipfile

        # IPv4-mapped IPv6 e link-local metadata
        for v6_url in (
            "http://[::ffff:127.0.0.1]/admin",
            "http://[::ffff:169.254.169.254]/latest",
            "ftp://exemplo.com/lista.txt",
        ):
            with pytest.raises(DocumentExtractionError):
                _validate_url_target(v6_url, allow_private_hosts=False, resolve_dns=False)

        # DNS resolvido para IP privado (simulando DNS rebinding)
        with patch("core.extractors.socket.getaddrinfo") as mock_dns:
            mock_dns.return_value = [(2, 1, 6, "", ("10.0.0.5", 80))]
            with pytest.raises(DocumentExtractionError, match="Acesso bloqueado"):
                _validate_url_target(
                    "https://rebind.exemplo.com/lista.html",
                    allow_private_hosts=False,
                    resolve_dns=True,
                )

        # CSV Formula Injection com espaço inicial
        spaced_formula = SearchMatch(
            query_name=" =CMD|calc",
            matched_text=" =CMD|calc",
            source="doc.pdf",
            location="Linha 1",
            chunk_type="paragraph",
            context_before=[],
            matched_block="\t=1+1",
            context_after=[],
            match_spans=[],
            highlighted_block=" +SUM(A1)",
        )
        csv_spaced = export_to_csv_string([spaced_formula])
        assert "' =CMD|calc" in csv_spaced
        assert "'\t=1+1" in csv_spaced
        assert "' +SUM(A1)" in csv_spaced

        # Zip Bomb check em fluxo compactado (DOCX/XLSX)
        zip_buf = _io.BytesIO()
        with _zipfile.ZipFile(zip_buf, "w", compression=_zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("word/document.xml", b"x" * 4096)
        zip_buf.seek(0)
        with pytest.raises(DocumentExtractionError, match="limite seguro"):
            _check_zip_uncompressed_limit(
                zip_buf, "bomba.docx", max_uncompressed_bytes=1024
            )

