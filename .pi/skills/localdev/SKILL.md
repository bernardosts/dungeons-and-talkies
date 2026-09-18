---
name: "localdev"
description: "Standard development workflow: branch → small model implements unit → default model adversarial review → commit. Use when implementing features or making non-trivial changes."
---

# Development Workflow

## When to Use

Use this skill whenever:
- Implementing a new feature
- Making non-trivial code changes (affects >1 file or >3 changes)
- The user says "implement", "continue development", "build this", or "start the pipeline"

## The Pipeline

```
Branch → Dispatch (small model) → Review (default model) → Commit → Repeat → Test → Merge
```

### Step 1: Branch

```bash
git checkout -b feature/<name>
```

If already on a feature branch, skip.

### Step 2: Split into Units

Break the feature into small, self-contained units. Each unit should:
- Affect **≤1 file** (or tightly coupled pair like `background.js` + `sidebar.css`)
- Be **independent** — no cross-unit dependencies within the same phase
- Have a **clear output contract** — exact code changes specified
- Be **self-contained** — the brief includes all necessary context

### Step 3: Dispatch to Small Model

For each unit, dispatch with:
- **Model:** `llama-cuda-acer/Spark-X2.5-4B-GGUF-cuda-local` (this is THE small model for dev tasks)
- **Brief:** Complete file content (if replacement) or precise edit locations
- **Output contract:** Exact changes expected

```
Agent(prompt=..., model="llama-cuda-acer/Spark-X2.5-4B-GGUF-cuda-local", run_in_background=false)
```

### Step 4: Adversarial Review

After each unit completes, dispatch a review with:
- **Model:** Default model — do NOT pass a `model` parameter
- **Task:** Critically review changes using `git diff` + `git status`
- **Output:** Structured PASS/FAIL verdict with reasons

```
Agent(prompt="You are an adversarial code reviewer...", run_in_background=false)
```

### Step 5: Commit or Fix

- **PASS** → Commit immediately with descriptive message
- **FAIL** → Fix the issue or escalate to default model

```bash
git add <files>
git commit -m "feat: <description>\n\nCo-authored-by: pi ($PI_PROVIDER/$PI_MODEL)"
```

### Step 6: Repeat

Continue until all units are implemented and reviewed.

### Step 7: End-to-End Test

Once all units pass review and commit:
1. Load the extension in Chrome
2. Test the complete feature flow
3. Verify edge cases

### Step 8: Merge

When tests pass:
```bash
git checkout main
git merge feature/<name>
git branch -d feature/<name>
```

## Unit Splitting Rules

| Unit Type | Max Scope | Examples |
|-----------|-----------|----------|
| **Addition** | 1 file, <20 lines | New listener, new CSS rule |
| **Replacement** | 1 full file | Rewrite `conversation-manager.js` |
| **Coupled pair** | 2 tightly coupled files | `background.js` + `sidebar.css` |
| **Cannot split** | Full feature | Anything requiring cross-unit coordination |

## Brief Template

Each unit brief must include:
1. **Context** — What this unit does, which branch we're on
2. **Current file content** — Full file if replacement, or relevant section
3. **Exact changes** — Code to insert/replace, with line anchors
4. **Constraints** — What NOT to change, what must stay compatible
5. **Verification** — Command to run after changes (`git diff`)

## Review Checklist

The adversarial reviewer should check:
- [ ] Syntax correctness
- [ ] Placement accuracy (right location in file)
- [ ] No unintended side effects
- [ ] Consistency with project constraints
- [ ] Backwards compatibility (signatures unchanged)
- [ ] Edge cases handled

## Anti-Patterns

- **Don't** dispatch the entire feature to a small model
- **Don't** skip the adversarial review step
- **Don't** batch multiple units into one dispatch
- **Don't** commit without review approval
- **Don't** merge without end-to-end testing
