# 🔍 NameTracker

Ferramenta multiplataforma de busca determinística para localizar nomes de pessoas (individualmente ou em lote) em **documentos** (`PDF`, `DOCX`, `XLSX`, `CSV`, `TXT`, `MD`, `HTML`) e **URLs**, extraindo o bloco de contexto ao redor de cada ocorrência.

## 📌 Principais Características

- **Busca determinística por código:** baseada em normalização de texto e expressões regulares (sem uso de LLMs), retornando apenas trechos presentes no conteúdo extraído.
- **Processamento incremental:** lê páginas, linhas ou blocos em *streaming* para manter o uso de memória reduzido em documentos extensos.
- **Processamento local de arquivos:** documentos locais são analisados diretamente no dispositivo; o acesso à rede ocorre apenas quando uma URL é informada.
- **Rastreabilidade:** exibe arquivo/URL de origem, página, aba ou linha, cabeçalhos de seção quando identificados (`CIDADE`, `CURSO`, `CAMPUS`, `EDITAL`, etc.) e destaque visual no termo encontrado.

## 📁 Estrutura

```text
NameTracker/
├── core/
│   ├── __init__.py
│   ├── extractors.py       # Extratores (PDF, DOCX, XLSX, CSV, TXT, MD, HTML e URLs)
│   ├── context_finder.py   # Normalização, modos de busca e janela de contexto
│   └── exporter.py         # Exportação para TXT, DOCX, CSV e JSON
├── ui/
│   ├── __init__.py
│   └── app.py              # Interface Flet (Desktop, Web e Mobile, tema claro/escuro)
├── main.py                 # Ponto de entrada (App Desktop ou Navegador)
├── cli.py                  # Interface de terminal com barra de progresso (tqdm)
├── tests/
│   └── test_finder.py      # Testes automatizados (pytest)
├── requirements.txt
├── pyproject.toml
└── LICENSE
```

## ⚙️ Instalação (Python 3.10+)

### Linux / macOS
```bash
git clone https://github.com/diogoslsceno/NameTracker.git
cd NameTracker
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```
> **Linux Desktop:** requer `zenity` para o seletor nativo de arquivos (`sudo apt install zenity`). No modo navegador (`--web`), não é necessário.

### Windows (PowerShell)
```powershell
git clone https://github.com/diogoslsceno/NameTracker.git
cd NameTracker
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

## 🚀 Como Usar

### Pelo App Desktop
```bash
python main.py
```

### Pelo Navegador (Web / PWA)
```bash
python main.py --web
# ou com porta fixa:
flet run --web --port 8550 main.py
```
Acesse `http://127.0.0.1:8550` no navegador. *(Na primeira execução do modo desktop ou web, o Flet pode baixar os componentes `flet-desktop`/`flet-web` automaticamente.)*

Na interface, você pode:
1. Selecionar arquivos locais ou colar uma URL (com opção para seguir subpáginas e anexos do mesmo domínio).
2. Digitar nomes ou carregar um `.txt`, escolher o modo (`Flexível`, `Exata` ou `Parcial`, com dicas ao passar o cursor) e ajustar a janela de contexto.
3. Copiar resultados ou exportar em **TXT**, **DOCX**, **CSV** ou **JSON**, alternar entre tema claro/escuro e navegar com `Setas`, `PgUp`/`PgDn`, `Home`/`End`.

### Pela Linha de Comando (`cli.py`)
```bash
# Documento local com janela de contexto 2
python cli.py documento.pdf -n "João Silva" -m flexivel -c 2

# Busca em lote via arquivo .txt em planilha/URL e exportação para DOCX
python cli.py servidores.xlsx "https://exemplo.com/resultados.html" \
  -f nomes.txt --follow-links -o resultados.docx
```

Opções principais: `-n/--name`, `-f/--names-file`, `-m/--mode` (`exata`, `parcial`, `flexivel`), `-b/--before`, `-a/--after`, `-c/--context`, `--follow-links`, `-o/--output` (`.txt`, `.csv`, `.json`, `.docx`).

## 📦 Empacotamento (Flet Build)

Com o Flutter SDK e os SDKs da plataforma alvo configurados:

```bash
flet build apk       # Android
flet build ipa       # iOS (macOS + Xcode)
flet build windows   # Windows (.exe)
flet build linux     # Linux
```

## 🧪 Testes

```bash
pytest -v
```

## 📄 Licença

Distribuído sob a **Licença MIT**. Consulte [LICENSE](LICENSE).
