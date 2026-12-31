---
title: Choosing what to persist
description: What should become a memory, when, and in what shape, and why Nexus doesn't decide for you by default.
---

# Choosing what to persist

**Memory is a design choice, not a technical one.** The hardest part
of an agent memory layer isn't storing or retrieving. It's deciding
what to store in the first place, when to let it expire, and when to
let it harden into shared Knowledge.

Nexus v1 does not make these decisions for you. The caller (your
agent harness, your tool, your human on the loop) picks what to
commit. This page describes the patterns that work, and what v2
will add for callers who'd rather not decide.

## Why v1 is caller-driven

The right curation policy depends on your agent's job, your domain,
and your risk tolerance. A coding agent and a customer-support agent
want different things:

- A coding agent might commit at the end of each session with a
  summary of what was changed and why.
- A customer-support agent might commit after every ticket is
  resolved, with the user's preference captured as its own memory.
- A research agent might commit intermediate findings but discard
  dead-end branches.

Baking any of these in as the default would make Nexus wrong for the
others. v1 keeps the policy in your hands.

## Patterns that work today

### Commit at natural turn boundaries, not every tool call

Avoid committing every intermediate step. Commit at the point where
the agent would otherwise lose context: end of session, end of task,
end of ticket. One `process_and_commit()` call per turn, carrying the
turn's outcome in `Information`, is almost always right.

```python
# At the end of the agent's turn, not inside the loop
info = Information(context_id=ctx.id)
info.log(text=agent_summary, metadata={"task_id": task_id})
memory.process_and_commit(ctx, info)
```

### Separate working memory from durable memory

Use a short-lived session for "what I'm thinking about right now" and
a longer-lived session for "what I want future agents to find." A
single principal can own both.

The v2 roadmap includes an explicit short-term memory layer with
dedupe before commit. See
[nexus_v2_short_term_memory](https://github.com/aperture-data/aperture-nexus/issues?q=short-term-memory)
for the discussion.

### Express lineage with `connect()` so the graph tells you later what mattered

If one memory produced another, link them. The graph becomes an
audit trail without any extra storage.

```python
memory.connect(source=parent_ctx, target=child_ctx, relationship="follows")
```

Which pairs well with [auditing what your agent read](provenance.md).

### Expire on schedule, or isolate by department

Nexus does not auto-expire memories in v1. If you need expiry, run a
periodic job that calls `memory.remove(session_id=...)` for sessions
older than your retention window. For isolation rather than deletion,
scope the write with `department=` so retrieval filters can hide it.

### Treat Knowledge as the hardened subset of Memory

Not every memory should become Knowledge. Promote a memory to the
shared Knowledge baseline only after it has been reviewed: by a
human, by a reviewer agent, or by a usage threshold ("three
sessions have relied on this; it's stable"). v1 doesn't automate
this promotion; it's a convention your harness implements.

## What v2 will add

Two opt-in curation surfaces are planned:

- **LLM curation adapter at commit time.** For callers who'd rather
  not decide, Nexus can run a small LLM at `commit()` to decide what
  gets persisted, how it's chunked, and whether it supersedes an
  existing memory. The default stays fast and LLM-free; the adapter
  is opt-in.
- **Cognition hooks** (surface, update, enrich, discard). A plugin
  point for domain-specific rules ("if a memory contains customer
  data, apply a shorter retention") layered on top of the storage
  API.

Both are described in the [architecture notes](concepts.md). Neither
is in v1; both are shipping targets for v2.

## See also

- [Concepts: the KMC loop](concepts.md#the-kmc-loop)
- [Auditing what your agent read](provenance.md). The companion to
  this page: once you've committed, how to see what's being used.
