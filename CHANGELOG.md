# Changelog

Todas as mudanças notáveis deste projeto são documentadas neste arquivo seguindo [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/) e [Versionamento Semântico](https://semver.org/).

## [1.3.1] — 2026-12-26

### Adicionado
- **Seletor Nativo do Sistema Operacional (Explorer/Finder):** botões de escolha de pasta e arquivo em todos os campos de caminho local (`POST /api/system/pick-path`, protegido por loopback e `reject_unc`).
- **Importação Local Inteligente Multi-Séries com Prévia ao Vivo & Progresso:** detecção automática de pastas contendo várias séries/volumes, prévia interativa (`POST /api/import/local/inspect`) com checkboxes por série/arquivo, extração em streaming (~1 MB de RAM), deduplicação rápida por assinatura ativa, cancelamento com limpeza de séries órfãs e barra de progresso em tempo real (`POST /api/import/local/async`).
- **Cobertura de Testes de Segurança & OPDS:** nova suíte `tests/test_audit_fixes.py` cobrindo bloqueios LAN `403`, autenticação `kosync` `401`, cliente OPDS (`browse_opds_url` + `import_from_opds`), mascaramento de senhas de plugins e regressões da auditoria.

### Segurança
- **Endurecimento de Rede Local (LAN):** rotas administrativas de instalação/recarregamento/remoção/repositórios/configurações de plugins, backup completo do SQLite (`/api/backup/export`), cópia de exportações para disco (`/api/exports/copy`), importação local (`/api/import/local*`) e pasta vigiada (`/api/watch/*`) agora exigem loopback (`127.0.0.1` / `::1`), mantendo OPDS e `kosync` abertos para e-readers na LAN.
- **Proteção contra Path Traversal & Segredos:** `LocalInboxPlugin` valida que `work_id`/`chapter_id` permanecem dentro do inbox configurado; `GET/PUT /api/plugins/{id}/settings` mascaram campos `password` sem sobrescrever segredos salvos quando o campo é enviado vazio.

### Corrigido
- **Estouro de Memória (OOM) em Volumes Grandes:** downloads CBZ via OPDS agora são gravados em disco e enviados via `FileResponse`, uploads de arquivos gravam em blocos de 1 MB e exportações PDF usam streaming de imagens comprimidas via `pymupdf` sem reter imagens PIL descomprimidas em RAM.
- **Corridas de Concorrência no Windows:** mutex não bloqueante em `AutoWatchService.run_once` e `GlobalMonitorScheduler.run_once`; cópia USB pós-conversão via hook de conclusão no `JobManager` (sem thread de polling nem timeout de 5 min); lock por arquivo (`path_lock`) no cache OPDS dinâmico; nomes isolados via `tempfile.NamedTemporaryFile` em backup, capas, OPDS e plugins.
- **Metadados, Deduplicação & Limpeza de Disco:** `ComicInfo.xml` com namespace XML padrão (`xmlns`) agora é lido corretamente; Pasta Vigiada compartilha assinatura rápida ativa e detecção multi-séries com o Importador Local; exclusão de série/capítulo remove capas de volume e arquivos em `data/cache/opds/`; `/api/bubbles/cbz/list` percorre subpastas com a mesma função de `scan_cbz_path`; streaming OPDS-PSE usa lista cacheada em ordem MuPDF e ignora `__MACOSX`.

### Melhorado
- **Desempenho & Código Enxuto:** eliminação de consultas SQL N+1 no Dashboard (`kosync`) e Listas de Leitura; aceleração de `is_blank_page` e `is_color_page` com histogramas em C do Pillow; deduplicação do loop de importação de conectores e da ordenação de faixas de quadros; remoção de código morto, wrapper `process_page_image` redundante e criação da tabela legada `reading_progress` em bancos novos.

## [1.3.0] — 2026-12-26

### Adicionado
- **KomaBubbles — Foco Sequencial em Balões de Fala (IA no PC + Plugin KOReader):**
  - **Detector de Balões e Quadros com IA (extra opcional `.[bubbles]`):** combina `ogkalu/comic-text-and-bubble-detector` (RT-DETR-v2) + `mosesb/best-comic-panel-detection` (YOLOv12x) com fallback clássico de quadros, serialização segura de GPU (`GPU_LOCK` + FP16), detecção automática de CUDA/VRAM e alerta para instalações PyTorch CPU-only em PCs com GPU NVIDIA — mantendo o KomaHub base 100% leve sem PyTorch obrigatório.
  - **Ordenação Hierárquica RTL/LTR + Páginas Duplas:** ordena quadros e balões em ordem de leitura de mangá (direita → esquerda, topo → base) com suporte nativo a spreads horizontais (`w/h >= 1.25`) e paridade 1:1 de paginação `.cbz` com o MuPDF do KOReader (21 extensões incluindo `.webp` via `cbz_loader.py`).
  - **Editor Visual de Revisão e Ajuste Manual no Navegador:** modal Canvas interativo para capítulos da biblioteca, exports `.cbz` e arquivos locais/Kindle — com arraste/redimensionamento de caixas, adição manual (`Shift + arrastar`), exclusão (`Del`), reordenação drag-and-drop e RTL automático, filtro **"Só páginas suspeitas"** (baixa confiança), re-detecção por página e prévia ao vivo do pop-up ampliado.
  - **Entrega Dupla (`KomaBubbles.json` embutido + sidecar `.bubbles.json`):** embute mapas de balões diretamente nos `.cbz` exportados (com preservação matemática de edições manuais sob `auto_crop`, capas de volume, páginas em branco e `max_size_mb` multi-parte) e no OPDS/OPDS Dinâmico (sem rodar IA síncrona durante HTTP GET), além de escanear pastas/volumes já existentes no Kindle via sidecar sem regravar arquivos multi-GB.
  - **Plugin Autônomo KOReader (`koreader-plugin/komabubbles.koplugin/`):** cartão pop-up flutuante em alta nitidez via MuPDF nativo posicionado no lado oposto ao balão ativo (retrato respeitando faixas de menu de 13% e faixa lateral livre em paisagem), borda de destaque de alto contraste, **dois toggles independentes** (Foco em Balões + Números `1, 2, 3...` desligados por padrão), registro no Gerenciador de Gestos, proteção das 6 chaves de zoom/scroll/reflow em `metadata.cbz.lua` e atualização E-Ink `"ui"` sem flash preto mesmo com `full_refresh_count = 1`.
  - **CLI & Instalação 1-Clique:** novos subcomandos `komahub bubbles {status|download-models|scan|install-plugin}` e distribuição via aba **KOReader & Sync** (`/api/koreader/komabubbles.zip` e instalação direta em USB).

### Melhorado
- **Segurança & Concorrência Local:** Path Guard bloqueando caminhos UNC (incluindo barras mistas `\/` e `/\`), fuga por symlinks e criação de destinos `/api/targets` fora de loopback; locks por caminho com contagem de referência (`path_lock`) evitando `PermissionError` no Windows; sincronia automática de `bubbles.json` no Editor de Páginas (`page_editor.py`) e round-trip na importação de `.cbz` (`importer.py`).

## [1.2.0] — 2026-12-05

### Adicionado
- **Construtor Inteligente de Volumes (Tankōbon) com Capa por Volume:** nova aba **Volumes** nos detalhes de cada série mostrando cartões visuais de cada volume, quantos capítulos faltam para fechar o volume (com sugestão automática baseada nos metadados da obra via AniList), organização em 1 clique (`Organizar Volumes`), capa dedicada por volume (upload ou página de capítulo) e geração em 1 clique (**Gerar Arquivo** / **Gerar Volumes Fechados**).
- **Capa do Volume Embutida Automaticamente na Exportação:** ao exportar um volume que possui capa própria cadastrada, o KomaHub injeta automaticamente a capa como primeira página (`FrontCover`) nos arquivos `CBZ`, `KEPUB`, `EPUB 3` e `PDF`.
- **Botão Principal "Continuar / Começar a Ler" + Tempo Estimado:** acesso direto ao ponto exato onde você parou no topo dos detalhes da série, com estimativa de minutos restantes.
- **Favoritos (★) por Perfil & Prateleiras Rápidas:** barra discreta de 1 clique na Biblioteca (`Todas | ★ Favoritos | Lendo | Não lidos | Concluídos`).
- **Seleção em Massa na Biblioteca:** marque várias séries e aplique ações em lote pela barra flutuante (Marcar Lidas/Não Lidas, Favoritar, Mover de Biblioteca ou Excluir).
- **Marcadores de Página (🔖) & Leitor Web ainda mais fluido:** salve páginas marcantes com anotação (`B`), visualize/retome na aba **Marcadores**, modo **Tela Cheia (`F`)** e **pré-carregamento silencioso** das próximas 2 páginas.
- **Edição Rápida de Capítulos (`PATCH /api/chapters/{id}`)** e **Zoom em Modal ao clicar em qualquer capa**.

### Melhorado
- Textos da interface e conectores humanizados sem jargões técnicos desnecessários.
- Correção na listagem de capítulos do conector local do Suwayomi-Server v2.4+.

## [1.1.0] — 2026-12-05

### Adicionado
- **KomaHub Ink & Studio Design System** (`src/komahub/web/design-system.css`) com 3 temas instantâneos (**Sumi Dark**, **Washi Daylight** e **E-Ink Paper**), 5 paletas de cor de destaque (**Vermilion**, **Indigo**, **Emerald**, **Sakura**, **Mono**), 3 densidades de grade de capas e iconografia vetorial SVG.
- **Nova tela dedicada de Configurações** + API persistente (`GET /api/settings`, `PUT /api/settings`, `POST /api/settings/reset`, `GET /api/settings/system`) em 5 abas: Aparência, Leitor Web, Estúdio E-Ink, Automação & USB e Coleção & Sistema.
- **Paleta de Comandos (`Ctrl+K`)** para saltar para qualquer série, tela ou alternar tema instantaneamente.
- **Logo SVG oficial**, deep-linking por URL (`?view=...`), estado vazio guiado de boas-vindas e pacote Open Source completo (MIT, CI GitHub Actions, galeria de screenshots, `CONTRIBUTING.md` e `SECURITY.md`).

### Melhorado
- **Arquitetura de informação reorganizada em 6 abas limpas:** filtros da Biblioteca agora são recolhíveis com contador de filtros ativos; ajustes avançados do Estúdio E-Ink recolhidos em painel expansível; Conectores, OPDS, Monitor e Repositórios unificados em **Explorar & Fontes**.

## [1.0.0] — 2026-12-05

### Adicionado
- **Onda 1:** Multi-Bibliotecas, Categorias/Coleções, Listas de Leitura Ordenadas (com OPDS), filtros avançados e status de leitura, toggle Lido/Não Lido (capítulo e série), Editor completo de Metadados + Upload de Capa / Definir Página como Capa, Atualizações Recentes e Estatísticas de Leitura (14 dias + histórico).
- **Onda 2:** Leitor Web Pro (troca de capítulo anterior/próximo, barra scrubber, Ajuste Altura/Largura/Original, filtros Normal/Sépia/E-Ink Alto Contraste), **OPDS-PSE 1.1** (Page Streaming Extension) e **Perfis Locais Multi-Usuário** (`X-KomaHub-Profile`).
- **Onda 3:** Fila assíncrona unificada para downloads de plugins (com progresso por capítulo, 2x retry e cancelamento), Agendador Global (`Global Update`), suporte nativo a `.cb7` (7-Zip) e `.cbr`, e exportação de **Backup Completo (.zip)** (`komahub.db` + `metadata_snapshot.json`).

## [0.5.0] — 2026-12-05

### Adicionado
- Plataforma de plugins desacoplada com formulários automáticos (`config_schema`), adaptador CLI/JSON-RPC independente de linguagem (`*.plugin.json`), repositórios `index.json` com verificação SHA-256 e conectores locais prontos (Komga, Suwayomi Local, Kavita, Stump, Pasta Local).
- Automação de Watch Folder em segundo plano com auto-conversão e auto-cópia para USB/Pasta.

## [0.4.0] — 2026-12-05

### Adicionado
- **Estúdio E-Ink Pro:** Smart Color (Kaleido 3), Auto-Levels, Anti-Moiré / Descreen, quantização 4-bit (16 tons Carta) + Floyd-Steinberg, corte de bordas pretas de scanner, fatiador de Webtoon *gutter-aware*, KEPUB nativo (`.kepub.epub`), Auto-Split (Send to Kindle 180 MB) e importação nativa de `.pdf`.
- **Guided Panel View (Quadro-a-Quadro)** via segmentação recursiva X-Y Cut, Editor Visual de Páginas, Auditor de Saúde da Coleção, OPDS Dinâmico por dispositivo, Perfil KOReader (`.lua`) e servidor nativo `kosync`.
