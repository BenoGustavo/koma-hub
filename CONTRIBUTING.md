# Contribuindo com o KomaHub

Contribuições, ideias, plugins da comunidade e correções de bugs são muito bem-vindas! O **KomaHub** é 100% open-source sob licença **MIT** e local-first.

## Configuração rápida do ambiente

```bash
git clone https://github.com/BenoGustavo/koma-hub.git
cd koma-hub
python -m venv .venv
```

No **Windows (PowerShell)**:

```powershell
.\.venv\Scripts\pip install -e ".[dev]"
.\.venv\Scripts\python run.py
```

No **Linux / macOS**:

```bash
.venv/bin/pip install -e ".[dev]"
.venv/bin/python run.py
```

A interface abrirá em `http://127.0.0.1:8765` e a documentação interativa OpenAPI em `http://127.0.0.1:8765/docs`.

## Princípios do projeto

- **100% local-first e sem telemetria:** nenhum dado do usuário é enviado a terceiros (exceto quando o próprio usuário aciona consultas voluntárias como AniList ou um conector configurado).
- **Agnóstico de fonte:** o core não embute scrapers de sites não autorizados nem contornos de anti-bot; integrações vivem no SDK aberto de plugins (`plugins/*.py` ou `plugins/*.plugin.json`) e protocolos abertos (OPDS 1.2/2.0, OPDS-PSE 1.1, `kosync`).
- **Ink & Studio Design System:** utilize sempre os tokens CSS de `src/komahub/web/design-system.css` (sem cores fixas fora de tokens) para preservar consistência entre os temas **Sumi Dark**, **Washi Daylight** e **E-Ink Paper**.
- **Zero etapa de build no frontend:** HTML, CSS e JS modernos sem bundler complexo.

## Rodando os testes automatizados

```bash
pytest -v
```

Certifique-se de que todos os testes passam (`24 passed, 0 failed`) — incluindo a verificação automática de integridade de IDs DOM entre `index.html` e `app.js` — antes de abrir um Pull Request.

## Padrão de Commits

Utilizamos **Conventional Commits**:

- `feat(escopo): nova funcionalidade`
- `fix(escopo): correção de bug`
- `style(ui): ajustes visuais / Design System`
- `refactor(escopo): refatoração sem mudança de comportamento`
- `test(escopo): adição ou melhoria de testes`
- `docs(escopo): documentação`
- `chore(escopo): manutenção / CI`
