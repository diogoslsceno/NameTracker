# NameTracker

Ferramenta multiplataforma de busca determinística para localizar nomes de pessoas (individualmente ou em lote) em **documentos** (`PDF`, `DOCX`, `XLSX`, `CSV`, `TXT`, `MD`, `HTML`) e **URLs**, extraindo o bloco de contexto ao redor de cada ocorrência.

## Principais Características

- **Busca determinística por código:** baseada em normalização de texto e expressões regulares (sem uso de LLMs), retornando apenas trechos presentes no conteúdo extraído.
- **Processamento incremental:** lê páginas, linhas ou blocos em *streaming* para manter o uso de memória reduzido em documentos extensos.
- **Processamento local de arquivos:** documentos locais são analisados diretamente no dispositivo; o acesso à rede ocorre apenas quando uma URL é informada.
- **Rastreabilidade:** exibe arquivo/URL de origem, página, aba ou linha, cabeçalhos de seção quando identificados (`CIDADE`, `CURSO`, `CAMPUS`, `EDITAL`, etc.) e destaque visual no termo encontrado.

## Estrutura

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
├── cli.py                  # Interface de terminal leve (stdlib, sem dependências extras)
├── tests/
│   └── test_finder.py      # Testes automatizados (pytest)
├── requirements.txt
├── pyproject.toml
└── LICENSE
```

## Pré-requisitos e Instalação

Você precisará de **Git** e **Python 3.10 ou superior**.

### Linux (Ubuntu / Debian / Mint) e macOS

Em distribuições baseadas em Debian/Ubuntu, instale antes os pacotes de ambiente virtual e o `zenity` (usado pelo seletor nativo de arquivos no modo Desktop):

```bash
sudo apt update && sudo apt install -y python3-venv python3-pip zenity
```

Depois (Linux ou macOS):

```bash
git clone https://github.com/diogoslsceno/NameTracker.git
cd NameTracker
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### Windows (PowerShell)

Ao instalar o Python no Windows, marque a opção **"Add Python to PATH"**.

```powershell
git clone https://github.com/diogoslsceno/NameTracker.git
cd NameTracker
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

> Se o PowerShell bloquear a execução do script de ativação, execute antes: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` (ou use o Prompt de Comando `cmd` com `.venv\Scripts\activate.bat`).

O arquivo [pyproject.toml](pyproject.toml) centraliza as dependências do núcleo (`pypdf`, `python-docx`, `openpyxl`, `beautifulsoup4`, `httpx`) e os extras opcionais (`ui`, `desktop`, `web`, `build`, `dev`). O [requirements.txt](requirements.txt) instala `-e .[ui]` (CLI + Desktop + Web, sem `flet-cli`).

- **Somente CLI (instalação mínima):** `pip install -e .`
- **Com testes automatizados:** `pip install -e ".[ui,dev]"`
- **Com empacotamento nativo (`flet build`):** `pip install -e ".[ui,build]"`

## Como Usar

> Sempre execute os comandos abaixo com o ambiente virtual `.venv` ativado.

### Pelo App Desktop
```bash
python main.py
```

### Pelo Navegador (Web / PWA)
```bash
python main.py --web
# ou com porta customizada:
python main.py --web --port 8550
```
Acesse `http://127.0.0.1:8550` no navegador.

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

## Empacotamento Nativo (Opcional — `flet build`)

Para gerar instaladores ou pacotes nativos, além das dependências Python acima, instale o **Flutter SDK** e as ferramentas da plataforma alvo (use `flet doctor` para verificar o ambiente):

- **Android (`flet build apk`):** Flutter SDK + Android Studio / Android SDK + Java JDK.
- **iOS (`flet build ipa`):** macOS + Flutter SDK + Xcode.
- **Windows (`flet build windows`):** Windows + Flutter SDK + Visual Studio (Desktop development with C++).
- **Linux (`flet build linux`):** Linux + Flutter SDK + `clang`, `cmake`, `ninja-build`, `pkg-config`, `libgtk-3-dev`.

## Testes

Com o `.venv` ativado:

```bash
pytest -v
```

## Licença

Distribuído sob a **Licença MIT**. Consulte [LICENSE](LICENSE).
