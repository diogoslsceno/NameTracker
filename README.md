# NameTracker

Busca determinística de nomes em lote ou individuais para documentos (`PDF`, `DOCX`, `XLSX/XLSM`, `CSV/TSV`, `TXT/LOG`, `MD`, `HTML`) e URLs `HTTP/HTTPS`, com extração de contexto.

- **Busca determinística:** normalização de acentos/cedilha e regex, sem IA ou serviços externos.
- **Processamento em streaming:** leitura incremental de páginas, linhas e tabelas.
- **Três interfaces:** App Desktop, Navegador Web (Flet) e CLI.
- **Exportação:** `TXT`, `DOCX`, `CSV` e `JSON`.

## Estrutura

```text
NameTracker/
├── core/            # Extratores, motor de busca e exportadores
├── ui/app.py        # Interface Flet (Desktop e Web)
├── main.py          # Entrada Desktop / Web (--web)
├── cli.py           # Entrada CLI (nametracker)
├── tests/           # Suíte pytest
├── pyproject.toml   # Dependências e extras opcionais
└── requirements.txt # Instalação padrão (-e .[ui])
```

## Instalação

Requer **Git** e **Python 3.10+**.

### Linux / macOS

Em distribuições Debian/Ubuntu, instale o suporte a `venv` e o `zenity` (seletor nativo no modo Desktop):

```bash
sudo apt update && sudo apt install -y python3-venv python3-pip zenity
```

Clone o repositório e configure o ambiente:

```bash
git clone https://github.com/diogoslsceno/NameTracker.git
cd NameTracker
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### Windows (PowerShell)

Instale o Python marcando **"Add Python to PATH"** e execute:

```powershell
git clone https://github.com/diogoslsceno/NameTracker.git
cd NameTracker
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

> Se o PowerShell bloquear scripts, execute antes: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

### Perfis de instalação (`pyproject.toml`)

- **Padrão (`requirements.txt`):** CLI + Desktop + Web (`-e .[ui]`).
- **Somente CLI (mais leve):** `pip install -e .`
- **Com testes (`pytest`):** `pip install -e ".[ui,dev]"`
- **Com empacotamento nativo (`flet build`):** `pip install -e ".[ui,build]"`

## Como Usar

Com o `.venv` ativado:

- **App Desktop:** `python main.py`
- **Navegador Web:** `python main.py --web --port 8550` (acesse `http://127.0.0.1:8550`)
- **Linha de comando:**

```bash
python cli.py documento.pdf -n "João Silva" -m flexivel -c 2
python cli.py servidores.xlsx "https://exemplo.com/lista.html" -f nomes.txt --follow-links -o resultados.docx
```

Opções da CLI: `-n/--name`, `-f/--names-file`, `-m/--mode` (`exata`, `parcial`, `flexivel`), `-b/--before`, `-a/--after`, `-c/--context`, `--follow-links`, `-o/--output` (`.txt`, `.csv`, `.json`, `.docx`).

## Testes e Licença

```bash
pip install -e ".[ui,dev]"
pytest -v
```

Distribuído sob a **Licença MIT** ([LICENSE](LICENSE)).
