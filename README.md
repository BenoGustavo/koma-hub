<div align="center">

<img src="docs/logo.svg" alt="KomaHub Logo" width="88" height="88" />

# KomaHub — Ink & Studio Manga Hub

**Hub local 100% open-source, privado e agnóstico de fonte para bibliotecas de mangás e quadrinhos — reunindo Multi-Bibliotecas, Estúdio E-Ink Pro (Kaleido 3 / Carta 4-bit / KEPUB / Auto-Split), KomaBubbles (Foco Sequencial em Balões com IA + Plugin KOReader), Leitor Web Pro com Guided Panel View, OPDS-PSE 1.1, servidor nativo KOReader Sync (`kosync`) e Plataforma de Plugins Python/CLI em um único aplicativo.**

[![CI](https://github.com/BenoGustavo/koma-hub/actions/workflows/ci.yml/badge.svg)](https://github.com/BenoGustavo/koma-hub/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-22C55E?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3B82F6?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![FastAPI](https://img.shields.io/badge/FastAPI-100%25%20Local-059669?style=flat-square&logo=fastapi&logoColor=white)](src/komahub/main.py)
[![Tests](https://img.shields.io/badge/pytest-81%20passed-F97316?style=flat-square)](#-testes-automatizados)
[![KOReader Ready](https://img.shields.io/badge/OPDS--PSE%201.1%20%7C%20kosync%20%7C%20KomaBubbles-ready-6366F1?style=flat-square)](#-koreader-zero-atrito-2-min)

[Galeria Visual](#-galeria-visual--ink--studio) • [Comparativo](#-komahub-vs-ferramentas-separadas) • [Recursos](#-principais-recursos) • [Instalação Rápida](#-instalação-rápida) • [KOReader](#-koreader-zero-atrito-2-min) • [SDK de Plugins](#-sdk-de-plugins-python--cli-json-rpc) • [Arquitetura](#%EF%B8%8F-arquitetura) • [Testes](#-testes-automatizados)

</div>

---

## 🎨 Galeria visual — KomaHub Ink & Studio

Interface redesenhada com o **KomaHub Ink & Studio Design System** (inspirado em Linear, Raycast e estética editorial japonesa), com alternância instantânea entre **Sumi Dark**, **Washi Daylight** e **E-Ink Paper**, 5 paletas de cor de destaque, paleta de comandos **`Ctrl+K`** e painel dedicado de **Configurações** salvo no banco SQLite.

<table>
  <thead>
    <tr>
      <th align="center">Sumi Dark · Biblioteca & Continuar Lendo</th>
      <th align="center">Washi Daylight · Tema Papel Claro</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td align="center"><img src="docs/screenshots/library-sumi.png" alt="KomaHub Sumi Dark Biblioteca" width="100%" /></td>
      <td align="center"><img src="docs/screenshots/library-washi.png" alt="KomaHub Washi Daylight Biblioteca" width="100%" /></td>
    </tr>
    <tr>
      <th align="center">Estúdio E-Ink · Presets & Preview Ao Vivo</th>
      <th align="center">Configurações · Temas, Leitor & Automação</th>
    </tr>
    <tr>
      <td align="center"><img src="docs/screenshots/studio-eink.png" alt="KomaHub Estúdio E-Ink Pro" width="100%" /></td>
      <td align="center"><img src="docs/screenshots/settings-studio.png" alt="KomaHub Tela de Configurações" width="100%" /></td>
    </tr>
  </tbody>
</table>

---

## ⚡ KomaHub vs. Ferramentas Separadas

Em vez de manter 3 ou 4 ferramentas separadas (servidor de biblioteca + conversor KCC + servidor `kosync` + scripts de organização), o **KomaHub** unifica o fluxo completo em um único app Python leve:

| Recurso | **KomaHub v1.3** | Servidor Biblioteca Tradicional | Conversor Desktop (ex. KCC) |
| :--- | :---: | :---: | :---: |
| Licença & Privacidade | **MIT · 100% Local · Zero Telemetria** | Varia | Open Source |
| Multi-Bibliotecas, Categorias, Listas Ordenadas, **Favoritos & Perfis** | **✅ Nativo** | ✅ Sim | ❌ Não |
| **KomaBubbles (IA de Balões + Editor Visual + Plugin KOReader)** | **✅ Nativo (extra opcional GPU)** | ❌ Não | ❌ Não |
| **Construtor de Volumes (Tankōbon) com Capa por Volume** + status de fechamento | **✅ Nativo (injeta capa no CBZ/KEPUB/EPUB/PDF)** | ❌ Não | ❌ Manual |
| Motor **E-Ink Pro** (Smart Color Kaleido 3, 4-bit Carta, Anti-Moiré, Auto-Levels) | **✅ Nativo + Preview Antes/Depois** | ❌ Não | ⚠️ Sem preview web |
| Exportação **KEPUB nativo** (Kobo) + **Auto-Split 180 MB** (Kindle) | **✅ Nativo** | ❌ Não | ⚠️ Parcial |
| **OPDS Dinâmico Sob Demanda** (`/opds/preset/{id}` com cache) | **✅ Sim (sem converter no PC antes)** | ❌ Apenas arquivo bruto | ❌ Não |
| **OPDS-PSE 1.1** (Page Streaming) + **`kosync` nativo** + Perfil `.lua` | **✅ Tudo embutido** | ⚠️ Via plugins externos | ❌ Não |
| **Leitor Web Pro** (RTL/LTR/Dupla/Webtoon + **Guided Panel View**) | **✅ Nativo** | ⚠️ Sem Panel View | ❌ Não |
| Editor Visual de Páginas & Auditor de Saúde da Coleção | **✅ Nativo** | ❌ Não | ❌ Não |
| SDK de Plugins aberto (**Python** & **CLI/JSON-RPC** em qualquer linguagem) | **✅ Nativo + Repos `index.json` SHA-256** | ⚠️ Limitado | ❌ Não |
| 3 Temas (*Sumi Dark*, *Washi Daylight*, *E-Ink Paper*) + `Ctrl+K` | **✅ Sim** | ⚠️ Básico | ❌ Não |

---

## ✨ Principais recursos

### 1. Biblioteca Inteligente, Volumes Tankōbon, Multi-Perfil & Curadoria
- **Construtor Inteligente de Volumes com Capa por Volume:** veja quantos capítulos fecham cada volume (com sugestão automática via AniList), acompanhe volumes completos vs. em andamento, defina **capa própria em cada volume** (upload ou página do capítulo) e gere arquivos por volume em 1 clique — com a capa do volume embutida automaticamente como capa oficial do CBZ, KEPUB, EPUB e PDF.
- **Prateleiras Rápidas, Favoritos (★) & Seleção em Massa:** filtre a Biblioteca em 1 clique (`Todas | ★ Favoritos | Lendo | Não lidos | Concluídos`), clique em qualquer capa para abrir o **zoom ampliado** e use o modo de seleção múltipla para organizar dezenas de obras de uma vez.
- **Formatos aceitos na importação:** `.cbz`, `.cb7` (7-Zip via `py7zr`), `.cbr`, `.zip`, `.epub`, `.pdf` (via PyMuPDF) e pastas de imagens (`PNG`/`JPG`/`WebP`), com deduplicação por hash SHA-256.
- **Organização completa:** **Multi-Bibliotecas**, **Categorias/Coleções**, **Listas de Leitura Ordenadas** (também publicadas via OPDS), filtros combinados por status de leitura (`não lidos`, `lendo`, `concluídos`), status da obra e ordenação.
- **Perfis Locais Multi-Usuário (`X-KomaHub-Profile`):** cada pessoa tem seu próprio progresso, "Continuar Lendo", toggle Lido/Não Lido e estatísticas isoladas.
- **Metadados & Capas:** editor completo de metadados, enriquecimento em 1 clique via **AniList**, upload de capa personalizada ou "Usar página 1 como capa", **Editor Visual de Páginas** (reordenar, rotacionar, detectar/excluir páginas em branco) e **Auditor de Saúde** (nota 0–100 detectando capítulos faltantes, duplicados e páginas corrompidas).
- **Estatísticas & Backup:** gráfico dos últimos 14 dias (páginas/dia), histórico recente e **Backup Completo em 1 clique** (`/api/backup/export` → ZIP com backup consistente do `komahub.db` + `metadata_snapshot.json`).

### 2. Estúdio E-Ink Pro & Volumes em Lote
- **8 Presets Integrados + Presets Customizados:** KOReader, Kindle Paperwhite/Scribe, Kindle Colorsoft, Kobo Libra/Clara (KEPUB), Kobo Libra Colour (Kaleido 3), Tablet/iPad, Celular e Original.
- **Motor de Imagem de Alta Precisão:**
  - **Smart Color (Kaleido 3 / Colorsoft):** detecta e preserva páginas coloridas automaticamente enquanto limpa páginas P&B sem efeito arco-íris.
  - **Auto-Levels & Anti-Moiré (Descreen):** pretos puros (`0`), papel limpo (`255`) e redução de interferência de retículas (*screentones*).
  - **Quantização 4-bit (16 tons Carta) + Dithering Floyd-Steinberg**, corte de margens brancas e **bordas pretas de scanner**, remoção automática de páginas em branco e **Fatiador de Webtoon *Gutter-Aware***.
- **Preview Antes / Depois ao vivo** com economia real de tamanho em `%` antes de converter.
- **Multi-Formato & Auto-Split:** gera `CBZ` (com `ComicInfo.xml`), **`KEPUB`** (`.kepub.epub` com `koboSpan` nativo), `EPUB 3` Fixed-Layout RTL, `PDF` e ZIP de imagens, com divisão automática por limite de MB (padrão 180 MB para *Send to Kindle*) e fila assíncrona com cancelamento.

### 3. Leitor Web Pro & Guided Panel View
- Modos **Mangá RTL**, **Ocidental LTR**, **Página Dupla**, **Webtoon Contínuo** e **Guided Panel View (Quadro-a-Quadro)** via segmentação recursiva X-Y Cut.
- Botão **Continuar Lendo** direto no topo da série com tempo estimado, troca de **Capítulo Anterior / Próximo**, barra **scrubber**, zoom (**Ajustar Altura / Largura / Original 100%**), filtros (**Normal / Sépia / E-Ink Alto Contraste**), **Marcadores de página (`B`)**, **Tela Cheia (`F`)** e **pré-carregamento invisível** das próximas páginas.

### 4. KomaBubbles — Foco Sequencial em Balões de Fala (IA + KOReader)
- **Detecção por IA Local (extra opcional `.[bubbles]`):** detecta balões de fala (`ogkalu/comic-text-and-bubble-detector` RT-DETR-v2) e quadros (`mosesb/best-comic-panel-detection` YOLOv12x) rodando localmente em GPU CUDA (ou CPU) — o núcleo do KomaHub permanece 100% leve sem PyTorch obrigatório.
- **Ordem de Leitura Hierárquica (RTL / LTR + Páginas Duplas):** ordena quadros e balões na sequência real de leitura de mangá (incluindo spreads horizontais) com paridade exata de paginação `.cbz` com o MuPDF do KOReader (incluindo `.webp`).
- **Editor Visual de Revisão & Ajuste Manual:** revise páginas suspeitas (baixa confiança), mova/redimensione caixas, adicione balões perdidos (`Shift + arrastar`), reordene via drag-and-drop e veja a prévia do pop-up ampliado — suas correções manuais sobrevivem a re-scans e ao `auto_crop` do Estúdio E-Ink.
- **Plugin Autônomo `komabubbles.koplugin` (KOReader):** pop-up flutuante ampliado no lado oposto ao balão ativo (retrato e paisagem), borda de destaque, **dois toggles independentes** (Foco em Balões + Números `1, 2, 3...` desligados por padrão), gestos configuráveis e atualização E-Ink sem flash preto entre falas.

### 5. Configurações Persistentes & Paleta `Ctrl+K`
- Tela dedicada de **Configurações** (`/api/settings`) cobrindo **Aparência** (tema, cor de destaque, densidade da grade, nome do servidor), padrões do **Leitor Web**, padrões do **Estúdio E-Ink**, **Watch Folder automático**, **Agendamento Global**, **Destinos USB** e **Sistema/Backup**.
- Pressione **`Ctrl+K`** em qualquer lugar para saltar instantaneamente para qualquer série, tela ou alternar o tema.

---

## 🚀 Instalação rápida

### Pré-requisitos
- **Python 3.10 ou superior** (sem Docker, sem Node.js e sem etapa de build).

### Windows (PowerShell)

```powershell
git clone https://github.com/BenoGustavo/koma-hub.git
cd koma-hub
python -m venv .venv
.\.venv\Scripts\pip install -e .
.\.venv\Scripts\python run.py
```

### Linux / macOS

```bash
git clone https://github.com/BenoGustavo/koma-hub.git
cd koma-hub
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/python run.py
```

### Extra opcional: IA de Balões (`KomaBubbles`)
Para habilitar detecção local de balões de fala no PC (opcional — o KomaHub funciona normalmente sem isso):

```powershell
# Windows com GPU NVIDIA (CUDA)
.\.venv\Scripts\pip install -e ".[bubbles]" --extra-index-url https://download.pytorch.org/whl/cu126

# Verificar GPU, baixar modelos e escanear uma pasta/CBZ (ex.: Kindle montado em F:\)
.\.venv\Scripts\komahub bubbles status
.\.venv\Scripts\komahub bubbles download-models
.\.venv\Scripts\komahub bubbles install-plugin "F:\koreader\plugins"
.\.venv\Scripts\komahub bubbles scan "F:\books\mangas"
```

Abra **`http://127.0.0.1:8765`** no navegador!

| Endpoint | Uso |
| :--- | :--- |
| `http://127.0.0.1:8765` | Interface Web **Ink & Studio** |
| `http://<SEU-IP>:8765/opds` | Catálogo **OPDS 1.2 + OPDS-PSE 1.1** |
| `http://<SEU-IP>:8765/opds/preset/koreader` | **OPDS Dinâmico** otimizado sob demanda para KOReader |
| `http://<SEU-IP>:8765/kosync` | Servidor nativo de progresso **KOReader Sync** |
| `http://127.0.0.1:8765/docs` | Documentação interativa da API (Swagger / OpenAPI) |

---

## 📱 KOReader Zero Atrito (~2 min)

1. Abra a aba **KOReader & Sync** no KomaHub.
2. **Catálogo OPDS:** aponte o KOReader para a URL `/opds` (ou escaneie o QR Code) — ou use diretamente a URL de **OPDS Dinâmico** (`/opds/preset/koreader`) para baixar capítulos já otimizados em tempo real sem converter manualmente no PC.
3. **Perfil pronto de mangá:** clique em **Baixar Perfil Mangá (.lua)** (`/api/koreader/profile.lua`) para aplicar modo RTL, zoom e crop ideais.
4. **Foco em Balões (`komabubbles.koplugin`):** na mesma aba, clique em **Baixar Plugin (.zip)** ou **Instalar no Kindle (USB)** para instalar `koreader-plugin/komabubbles.koplugin/` em `koreader/plugins/`, escaneie seus `.cbz` (ou marque o checkbox de balões ao exportar) e ative no menu superior do KOReader (**KomaBubbles → Ativar Foco em Balões**).
5. **Sincronização de progresso:** no KOReader, acesse **Ferramentas → Sincronização de progresso → Servidor personalizado** e cole a URL `/kosync` exibida no KomaHub.

---

## 🧩 SDK de Plugins (Python & CLI JSON-RPC)

O KomaHub já inclui conectores prontos para **Internet Archive (acervos abertos)**, **Catálogos OPDS 1.2/2.0**, **Komga Local**, **Suwayomi-Server (Biblioteca Local)**, **Kavita Local**, **Stump Local** e **Pastas Locais** (`plugins/`).

Para criar seu próprio conector, basta soltar um arquivo na pasta `plugins/`:

```python
# plugins/meu_conector.py
from komahub.connectors.base import BaseConnector, PluginConfigField, PluginManifest

class MeuConector(BaseConnector):
    manifest = PluginManifest(
        id="meu_conector",
        name="Meu Acervo Privado",
        version="1.0.0",
        config_schema=[
            PluginConfigField(key="url", label="URL do Servidor", default="http://127.0.0.1:8080"),
        ],
    )
    # Implemente search(), list_chapters() e fetch_chapter()
```

Ou escreva em **qualquer linguagem** (Node.js, Go, Rust, Bash) usando um manifesto `plugins/meu_cli.plugin.json` via stdin/stdout JSON-RPC.

---

## 🏗️ Arquitetura

```mermaid
flowchart LR
    subgraph Sources["Origens Locais & Abertas"]
        Local["Upload / Disco / Watch Folder\n(CBZ, CB7, CBR, EPUB, PDF, Imagens)"]
        OPDSIn["Catálogos OPDS 1.2 / 2.0"]
        Plugins["Plugins Python & CLI JSON-RPC\n(Komga, Kavita, Stump, Suwayomi Local...)"]
    end

    subgraph Core["KomaHub Core (FastAPI + SQLite)"]
        DB["SQLite Multi-Biblioteca\nPerfis, Listas, Stats & Preferências"]
        Queue["Fila Assíncrona Unificada\n(Retry + Cancelamento + Scheduler)"]
        EInk["Estúdio E-Ink Pro\nSmart Color, 4-bit, Anti-Moiré, Panel View"]
        Export["Empacotador Multi-Formato\nCBZ, KEPUB, EPUB 3, PDF + Auto-Split"]
    end

    subgraph Clients["Leitura & Dispositivos"]
        WebUI["Web UI Ink & Studio\nSumi / Washi / E-Ink + Leitor Pro"]
        OPDSOut["Servidor OPDS 1.2 + OPDS-PSE 1.1\n& OPDS Dinâmico com Cache"]
        Sync["KOReader Sync (kosync)\n& Envio USB"]
    end

    Local --> DB
    OPDSIn --> DB
    Plugins --> Queue --> DB
    DB --> EInk --> Export --> DB
    DB <--> WebUI
    DB --> OPDSOut
    DB <--> Sync
```

<details>
<summary><strong>📂 Ver estrutura do projeto</strong></summary>

```text
koma-hub/
├── run.py                            # Ponto de entrada Uvicorn (0.0.0.0:8765)
├── pyproject.toml                    # Metadados, dependências e configuração Pytest
├── src/komahub/
│   ├── main.py                       # Factory FastAPI + lifespan (daemons e routers)
│   ├── config.py                     # Caminhos locais (data/, library/, exports/, watch/)
│   ├── db.py                         # Camada SQLite com migrações seguras e multi-perfil
│   ├── models.py                     # Schemas Pydantic v2 (API, E-Ink, OPDS, Settings)
│   ├── api/
│   │   ├── routes_library.py         # Biblioteca, import, páginas, editor, saúde, AniList
│   │   ├── routes_collections.py     # Multi-bibliotecas, categorias, listas, perfis, settings, backup
│   │   ├── routes_convert.py         # Presets, preview E-Ink, fila de conversão, USB targets
│   │   ├── routes_opds.py            # Servidor OPDS 1.2, OPDS-PSE 1.1, OPDS dinâmico & cliente
│   │   ├── routes_plugins.py         # SDK plugins, repos index.json, monitor & scheduler global
│   │   ├── routes_bubbles.py         # API KomaBubbles (status GPU, scan, revisão visual, plugin KOReader)
│   │   └── routes_kosync.py          # Progresso Web + servidor nativo KOReader kosync
│   ├── services/
│   │   ├── imaging.py                # Motor E-Ink Pro (Smart Color, 4-bit, Anti-Moiré, Webtoon)
│   │   ├── panels.py                 # Detecção recursiva X-Y Cut (Guided Panel View)
│   │   ├── cbz_loader.py             # Leitor CBZ com paridade MuPDF/KOReader (21 extensões incl. WebP)
│   │   ├── bubbles_core.py           # Schema v1, ordenação hierárquica RTL/LTR e projeção de geometria
│   │   ├── bubbles.py                # Detector plugável RT-DETR-v2 + YOLOv12x (GPU_LOCK + streaming)
│   │   ├── converter.py              # Exportador CBZ (+KomaBubbles.json), KEPUB, EPUB 3, PDF & Auto-Split
│   │   ├── importer.py               # Importador CBZ/CB7/CBR/ZIP/EPUB/PDF + parser de títulos
│   │   ├── opds_server.py            # Gerador Atom XML 1.2 + OPDS-PSE 1.1 + cache dinâmico
│   │   ├── opds_client.py            # Cliente OPDS 1.2 Atom & OPDS 2.0 JSON
│   │   ├── jobs.py                   # Fila assíncrona unificada (conversões, scans IA & plugins)
│   │   ├── auto_watcher.py           # Watch Folder daemon com auto-conversão e auto-cópia
│   │   ├── global_scheduler.py       # Agendador global de atualizações
│   │   ├── page_editor.py            # Inspeção, rotação, remoção e reordenação de páginas
│   │   ├── health.py                 # Auditor de saúde da coleção
│   │   └── plugin_repos.py           # Instalador index.json com verificação SHA-256
│   ├── connectors/                   # BaseConnector, Registry, CLI JSON-RPC, Internet Archive, OPDS
│   └── web/
│       ├── design-system.css         # KomaHub Ink & Studio Design System (3 temas + 5 acentos)
│       ├── styles.css                # Layout responsivo e componentes
│       ├── logo.svg                  # Marca vetorial oficial
│       ├── index.html                # Interface Web (6 telas + modais + Ctrl+K)
│       ├── bubbles-editor.js         # Editor Visual Canvas de revisão/ajuste de balões
│       └── app.js                    # Controlador SPA vanilla JS
├── koreader-plugin/
│   └── komabubbles.koplugin/         # Plugin autônomo LuaJIT para KOReader (pop-up + toggles + E-Ink)
├── plugins/                          # Conectores drop-in locais & templates do SDK
├── docs/                             # Logo SVG e screenshots oficiais da interface
└── tests/                            # 81 testes automatizados de ponta a ponta (pytest)
```

</details>

---

## 🧪 Testes automatizados

O projeto conta com **81 testes automatizados** executados via `pytest` e verificados automaticamente a cada push/PR no **GitHub Actions**, cobrindo:

- **KomaBubbles:** `cbz_loader` (21 extensões incl. `.webp`, ordenação natural MuPDF, BOM, 64 MB cap), ordenação hierárquica RTL/LTR + spreads, projeção de geometria sob crop/rotação/split, export multi-parte + OPDS cache `.stamp.json`, Path Guard (UNC/symlinks/LAN), locks por caminho, API REST, CLI e contratos do plugin `komabubbles.koplugin`

- Motor de imagem **E-Ink Pro** (crop branco/preto, 4-bit Carta, Smart Color, Auto-Levels, Anti-Moiré, Webtoon slicer, Guided Panel View RTL)
- Exportação **CBZ**, **KEPUB**, **EPUB 3**, **PDF**, **Auto-Split** e importação de **`.cb7`**, **`.cbr`**, **`.pdf`** e **`.epub`**
- **OPDS 1.2**, **OPDS 2.0**, **OPDS-PSE 1.1 Streaming**, **OPDS Dinâmico**, **KOReader `kosync`**, **Multi-Bibliotecas**, **Categorias**, **Listas Ordenadas** e **Perfis Multi-Usuário**
- **Preferências persistentes (`/api/settings`)**, **Backup ZIP**, **Watch Folder automático**, **Agendador Global**, **CLI/JSON-RPC Plugins**, **Repositórios SHA-256** e integridade de IDs DOM da interface Web

```bash
pip install -e ".[dev]"
pytest -v
```

---

## 📄 Licença

Distribuído sob a licença **MIT**. Veja [LICENSE](LICENSE) para mais detalhes.
