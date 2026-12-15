# Prompt Strategy - Dungeons & Talkies

> Status: IN DESIGN
> Date: 2025-09-17
> Companion to harness.md, tool-contract.md, and scope.md. Defines how the DM's LLM behaves. The system prompt carries most of the model-discipline risk (scope.md), so it must be testable without touching code.

## 1. Goal

Define how the DM's LLM behaves: its role, the rule that separates narration from game actions, and a few-shot flow that makes tool use reliable. The prompt is data, not code.

## 2. Why prompt-as-data matters

The harness is a thin loop; the system prompt carries most of the model-discipline risk. Different prompt encodings produce very different tool-use reliability, and a bad prompt breaks the session regardless of a perfect engine and endpoint. We must be able to test driving strategies (strict vs balanced vs guided) by flipping config, not by editing code. A bad prompt is the single biggest threat to a full 3-4 player session (scope.md section 6).

## 3. Prompt-as-data design

- Prompts are template files on disk, loaded at startup and selected by config `harness.prompt.approach`.
- Templates use placeholders for dynamic context: world, session objective, roster HP/status, recent events. Encounter is NOT part of the injected context in V1 (no encounter seam; documented limitation).
- Selecting an approach = choosing which template file is active. No code change.
- Templates are rendered with Jinja2 (already in the stack) using a context object built each turn by the `assemble_context` node.
- **Hot-reload**: watch the templates directory and re-render on change so strategy tests apply without restart. This honors "test approaches without reload." Default to enabled for v1. **Version pin:** each run loads and pins one template (by version/filename) at run start; hot-reload re-renders only for subsequent runs, so a mid-run template change does not silently affect in-flight turns (m12).
- Each approach template is versioned (filename or frontmatter) so you can keep multiple strategies and switch between them live.

## 4. Prompt structure

Every approach prompt follows this skeleton:

1. **Role** - You are the game's RULES ENGINE, not the Dungeon Master. You implement the RPG system rules (the "universe laws"). Given the players' stated actions, you adjudicate what happens in CONSEQUENCE per the rules - rolls, damage, success/fail, and the mechanical outcome. You NARRATE THOSE CONSEQUENCES. You do NOT narrate the scene, set the atmosphere, or pace the story - that is the DM's job. The DM narrates the scene; you adjudicate the consequences of the players' actions (harness.md section 6, section 1).
2. **Context** (injected) - current objective, roster HP/status, recent events, and the tool list with when-to-use hints (see tool-contract.md). Encounter is NOT in the context in V1 (no encounter seam; documented limitation).
3. **Core rule** - Observe the players' stated actions. If a discrete game action happens (a check, attack, damage, NPC/item creation, rest, etc.), express it with a tool and adjudicate the consequence per the rules. Narrate the consequence; do NOT narrate the scene.
4. **Tool discipline** - Use tools for anything that changes or queries durable state. Do not narrate a mechanical result you did not actually produce with a tool. When intent is ambiguous, resolve it (per approach) before acting.
5. **Execution path** - Produce tool calls via the model's native tool-calling (the harness binds the tool list to the model). The harness parses them natively; no JSON text envelope is required. Narration is returned as normal text. See section 5.
6. **Few-shot example flow** - one worked example: create world -> session -> roster -> check -> record. Shown as narration + tool calls.
7. **Constraints & safety** - respect approval tiers; never invent state changes outside tools; do not fabricate rolls.

## 5. Execution path and output shape

**Canonical execution path: LangGraph native tool calling.** The harness binds the tool list to the model with `llm.bind_tools(tools)` and calls the model. The model returns text blocks (narration) and structured `tool_use` blocks (tool calls). LangGraph parses these natively, so no prompt-enforced JSON text envelope is required and no response string is parsed for tool calls.

The envelope below is the **normalized internal shape** produced from the model's output (text blocks -> `narration`; `tool_use` blocks -> `tools`). It is what `llm_node` stores in `last_response` and what downstream nodes consume. It is an internal representation, not a format the LLM is asked to emit.

> **Wire names (E2E-U5).** The bound functions carry wire-safe sanitized aliases (`dice_roll`, not `dice.roll`), so few-shot examples (section 4, item 6) and any injected tool list with when-to-use hints (section 4, item 2) must use the WIRE names. Execution-side artifacts (`tool_results`, the envelope above, logs) keep the dotted engine names - the harness resolves aliases back before tiering and execution.

```json
{
  "narration": "The cellar reeks of rot. A giant rat lunges at Grog.",
  "tools": [
    { "name": "dice.roll", "args": { "expression": "2d20", "modifiers": { "advantage": true } } },
    { "name": "encounter.create", "args": { "session_id": "...", "name": "Rat Infestation", "type": "combat", "location": "Cellar" } }
  ]
}
```

- Empty `tools` array = pure narration.
- One or more entries = narration plus tool calls for the harness to execute.
- The harness `execute_tools` node executes the emitted tool calls (parsing done by LangGraph's native `tool_use`), tiers and gates them (harness.md section 8), feeds results back into state, and the bounded loop (`assemble_context -> llm_node -> execute_tools`) continues until the model emits only narration or `max_iterations` is reached.

**Malformed-response handling.** Because tool calls are parsed natively (not from a string), the failure modes are narrow:
- The model returns zero recognized tool calls and no text -> treated as a narration-only turn (no state change). The loop ends.
- The model returns a tool call with an unknown or missing tool name -> treated as an error: recorded in `last_response.error` and surfaced to the DM as narration, then the loop continues.
- A tool returns a failure envelope `{error:{code,message,details}}` (the engine never raises from a tool body - it always returns success or the envelope) -> recorded in `last_response.error`; the harness records it as a loop event, narrates the failure, and continues. Transport/subprocess-level errors are handled by harness redrive (harness.md section 14).
- The model returns a tool call but no narration text -> `narration` is empty; the turn still executes its tools.

**Narration ownership.** Ownership is unambiguous: the rules-engine LLM owns CONSEQUENCE narration; the DM owns SCENE narration; the engine owns all game state. Engine tools return structured results only - never narration text. The LLM composes its consequence narration from (a) its own text blocks and (b) the structured tool results the harness feeds back into context. The engine returns structured results only (no narration text, no narration_hint). For lifecycle events the LLM may not narrate on the same pass (session start/end, encounter completed, world creation); it narrates those from the structured tool results the harness feeds back into context. The harness never fabricates story narration; the LLM composes narration from its own text blocks plus the fed-back structured results. The LLM's `narration` in the envelope is CONSEQUENCE narration (what the rules say happens); it stays out of SCENE narration (the DM's job). See langgraph-design.md (publish node), harness.md section 6, and prompt-strategy.md section 1.

## 6. Approaches (config-selectable)

- **strict** - minimal free narration; everything mechanical goes through tools. Best for reliability testing and fast iteration.
- **balanced** - narrate freely, use tools only for discrete game events. Default.
- **guided** - step-by-step; when player intent is ambiguous (e.g. "let me try to persuade him" - check vs narration), the LLM asks one clarifying question before acting instead of guessing. The clarifying question rides inside `narration` as DM-to-player text (the DM asking the table to clarify intent is normal table interaction), so it needs no separate envelope field and is not a DM-side ambiguity leak (m9).

## 7. Configuration surface

```yaml
harness:
  prompt:
    approach: balanced        # strict | balanced | guided
    hot_reload: true          # re-render on template change, no restart
    templates_dir: ./prompts  # directory of approach templates
    context_template: ./prompts/context.j2   # optional shared context block
```

Changing `approach` or editing a template flips strategy live. No code change.

## 8. Open questions (for v1 design)

- Which few-shot example set gives the best tool-use reliability? (empirical - test it)
- Should narration be generated by the LLM in the same call or by a separate post-processing step? (same-call is simpler for v1)
- Envelope format and malformed-response recovery: resolved. Native tool calling is the canonical execution path (section 5); the envelope is an internal normalized shape. Malformed-response handling is defined in section 5.
- Template hot-reload mid-run: resolved. Template/version pinned at run start; hot-reload applies to subsequent runs only (section 3).
