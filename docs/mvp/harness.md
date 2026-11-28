# MVP Scope - Dungeons & Talkies (Harness)

> Status: IN DESIGN
> Date: 2025-09-17
> Companion to [scope.md](scope.md). Together they define the first deliverable: an engine that runs a session, and a chat app that drives it.

## 1. Goal

Ship a single-room chat app where one human (the DM) can run a full 3-4 player D&D 5e session with an LLM as Dungeon Master. The app turns player chat into engine state changes via the MCP tools defined in scope.md, and turns those state changes back into readable chat.

Definition of Done: A DM invites up to 3 players, starts a session, each player creates a character, and a full session (checks, combat, rests, loot, closeout) is driven end-to-end from chat with all state persisted by the engine.

## 2. What this MVP is NOT

- No auth. Trust the browser local storage for identity.
- One room only. Multiple rooms, threads, IDs, multi-world are post-validation design problems.
- No LLM substrate risk. The LLM is a configured endpoint (base URL + token + model). Which provider, cost, latency, hosting are out of scope - the DM hosts it in v1.

## 3. Identity and entry flow

Flow: open app -> register once with a name -> store identity in browser local storage (local SQLite) -> choose to create or join a room.

- Registration is deliberately boring: just a name. Persisted locally, one identity per browser.
- Create room: the creator becomes the DM of that room and gets an invite code.
- Join room: enter a name (or reuse stored identity) + the DM's invite code.
- The invite code maps directly to the DM's room. Delivery medium for the code is not our problem in v1 (DM tells the player however).

Note: "one identity per chat room" from early design is dropped. There is one room, so a single local identity coincides with it. Identity lives in local storage; the backend owns room + session state.

## 4. Room model

- A room = a chronicle boundary: world + lore + quest + players' characters.
- Creator of the room = DM. Players join as participants.
- The room is a state machine (see section 8). Rooms move through: OPEN -> ACTIVE -> CLOSED.
- Room state and session state live in the backend. Local storage holds only identity.

## 5. Session-kickoff states

A room being open is not yet a session. Three explicit steps turn a room into a session:

1. DM starts the session -> engine `world.create` + `session.create`. Until this fires, the room is an empty chat box with no state.
2. Each player creates a character. With templates deferred, this needs a real (simple) flow: pick class, generate stats, confirm. If players just type "I'm a wizard", we fall back on model discipline to fill the sheet.
3. Roster complete -> first turn.

## 6. The event loop (harness core)

Chat input -> harness assembles context -> calls LLM -> LLM decides tool calls -> engine executes state changes in D&T -> results published back to chat as narration.

- Players never call tools directly. Only the DM's LLM drives state via tools.
- The state-change mechanism (LLM classifies chat intent, engine enforces + persists) is the differentiator from a plain chat app - but it is SHARED: the engine must validate every change or the state management is fiction.
- Concurrency: multiple players type asynchronously. Two messages at once could trigger two context builds and duplicate DM responses. Need a turn queue or "DM is thinking" state so turns do not collide. Name this; do not paper over it.

## 7. Context payload

Every turn the DM's LLM is fed:
- Current objective.
- Roster HP/status summary (all PCs).
- Active encounter + participant HP.
- Recent events and a recent-chat window (never raw full history - avoid context overflow and cost).

This payload is the harness's highest-leverage artifact. A good one makes a 3-4 player session work without the DM losing thread.

## 8. Approval tiers

The DM decides tiers; this doc presents a default. Tiers decide whether a state change needs a human gate.

- Auto-execute: pure reads and simple rolls (e.g. `dice.roll`). No gate.
- Auto-execute + notify: harmless updates (HP changes, notes). Engine applies; DM sees it narratively.
- Gated: meaningful state changes (new NPC, item acquisition, character death, encounter end). DM approves/declines before commit.

Do NOT make the DM approve every change - that turns combat into an approval backlog against 3-4 async players.

## 9. DM steer channel

The DM can inject a message directed to the LLM (steer context, veto, edit intent). Rules:
- Invisible to players.
- Not logged as a game event (keeps state/history clean).
- Distinct from player chat and from the event log.

## 10. Narration layer

When the engine applies a state change, players must see it ("the rat takes 7 slashing damage"). A silent tool execution disconnects players. The harness translates tool results back into chat prose. This is harness work, not engine work.

## 11. Character visibility and access model

DM has full read + write on all data by default - matches real D&D, kills complexity, one access model.

| Role | Own sheet | Others' sheets | World/session/NPCs |
|------|-----------|----------------|--------------------|
| DM | full read+write | full read+write | full read+write |
| Player | full read+write | read-only public fields (name, class, level, HP, status) | read-only as needed |

- The character pane: player edits own sheet (stats, inventory, notes, HP). For others, a compact read-only card showing only public fields.
- The one filter that must be nailed before coding the pane: other players see only public fields - NOT notes or secret items. Define the field list now so the filter is explicit.
- Private notes are DM-visible by default. If players later want player-only notes, adding a flag is mechanical.

## 12. Session end

A backend endpoint marks the room as CLOSED. After CLOSED:
- The room is read-only - no modification allowed (part of the state machine in section 8).
- Identities can still access it read-only.

Session end is loose for v1 but a room must close cleanly.

## 13. Deferred decisions (carried from scope.md)

- MCP transport: stdio vs SSE.
- LLM hosting: which model, API key, cost, latency.
- Multi-world per instance?
- Player concurrency model in the chat app (this doc handles it via turn queue + "DM is thinking").

## 14. Risk note

The biggest threat to a full session is not missing tools - it is the LLM misusing or ignoring them. Model discipline carries the UX. Mitigations: rich tool descriptions with a few-shot example flow, the context payload in section 7, a deterministic event log, and the DM steer channel. The system prompt (the harness's real work) must enforce what counts as an action requiring a tool versus free narration.
