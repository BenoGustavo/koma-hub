# Changelog

Todas as mudanças notáveis deste projeto são documentadas neste arquivo seguindo [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/) e [Versionamento Semântico](https://semver.org/).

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
