# Política de Segurança & Privacidade

## Compromisso de Privacidade

- **Zero telemetria:** o KomaHub não coleta analytics, histórico de leitura, listas de arquivos nem métricas de uso.
- **Processamento 100% local:** importação de arquivos, otimização de imagens E-Ink, geração de CBZ/KEPUB/EPUB/PDF, detecção de quadros (Guided Panel View), banco SQLite (`data/komahub.db`), servidor OPDS/OPDS-PSE e sincronização `kosync` rodam integralmente na sua própria máquina ou rede local.
- **Segurança de plugins:**
  - Plugins Python (`.py`) e CLI/JSON-RPC (`.plugin.json`) executam com as permissões do usuário local — instale apenas conectores de fontes em que você confia.
  - O instalador de repositórios `index.json` oferece verificação de integridade **SHA-256** e proteção contra *path traversal*.
- **Escopo neutro:** o projeto não inclui nem aceita contribuições voltadas a contornar mecanismos anti-bot/CAPTCHA ou distribuir conteúdo protegido sem autorização.

## Como reportar vulnerabilidades

Se você identificar uma vulnerabilidade de segurança (ex.: *path traversal* na extração de arquivos/plugins, XSS na interface Web ou vazamento de credenciais de conectores):

1. **Não** abra uma issue pública com detalhes exploráveis.
2. Use a aba **Security → Report a vulnerability** no GitHub (*Private Vulnerability Reporting*) ou entre em contato com o mantenedor pelo perfil do GitHub.
3. Inclua passos para reproduzir, sistema operacional e versão do KomaHub.
