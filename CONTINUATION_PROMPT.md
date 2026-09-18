Você está continuando o desenvolvimento do projeto Dungeons & Talkies (D&T), um MCP server em Python que serve como engine para um AI Dungeon Master em sessões de RPG.

## Contexto Atual

O projeto está na fase de design/conceito. Nenhuma linha de código foi escrita. Os documentos de design estão em `docs/`:

- **README.md** — Visão geral, arquitetura, features list
- **docs/brainstorm.md** — Sessão de brainstorm completa com decisões tomadas
- **docs/architecture.md** — Arquitetura detalhada, módulos core, adapters, persistência
- **docs/data-model.md** — Modelo de dados de todas as entidades (World, Session, Character, NPC, Adventure, Encounter)
- **docs/mcp-interface.md** — Especificação completa de Tools e Resources do MCP

## Decisões Arquiteturais Tomadas

- **Backend:** Python
- **Persistência:** Markdown (OKF) + JSON para estruturas complexas
- **RAG/Vector Search:** Não planejado
- **Sistema RPG:** Plugável — core genérico + adapters por sistema
- **Templates:** Jinja2 + YAML frontmatter
- **Atributos:** Modelo genérico key-value (funciona pra D&D, CoC, etc.)
- **Event Log:** Append-only, imutável, por sessão
- **Primeiro adapter:** D&D 5e (referência)

## Arquitetura

```
Players (Chat) → LLM (Creative DM) → MCP Server (Engine) → Persistence (MD/JSON)
```

O LLM é o DM criativo. O MCP server é a engine de estado, regras, persistência.

## Status

🟡 Brainstorm finalizado. Documentos de design escritos. Nada codificado ainda.

Próxima decisão: Definir MVP scope.
