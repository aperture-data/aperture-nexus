---
title: Auditing what your agent read
description: Every memory in Nexus carries the context that produced it. How to see what your agent relied on for a given answer, correlate agent behaviour to memory changes, and trust or discard what shows up.
---

# Auditing what your agent read

**You can't trust what you can't see.** When an agent gives a wrong
answer, the first useful question is *which memories did it read?*
When behaviour drifts, the first useful question is *what changed
in memory since yesterday?*

Nexus answers both because every memory carries the context that
produced it, in the same graph as the memory itself. Nothing lives
in a side-channel log.

## What's stamped on every commit

Every memory Nexus stores carries, at minimum:

- `principal`: who committed it (via the authenticated Memory client)
- `context_id`, `session_id`: the scope the commit happened in
- `organization`, `department`, `session_name`: the frame the
  caller supplied via `Context`
- `created_at`: when it was written
- Any `metadata` the caller added to `info.log()` (commit sha,
  ticket id, file path, source URL)
- The connections created by `info.connect()` or `memory.connect()`,
  i.e. how this memory relates to the others around it

Nothing extra to turn on. The audit trail is a side effect of
committing.

## Three ways to audit

### 1. Read the metadata on search results

`memory.search()` returns results with the full context stamped. The
caller can pull the provenance back into the prompt as citations, or
log it to its own observability stack.

```python
results = memory.search(query="What did we tell the user about SSO?", k=5)
for r in results:
    print(r.text)
    print("  from:", r.session_name, "·", r.created_at, "·", r.user_id)
    print("  tag:", r.metadata.get("ticket_id"))
```

This is the easy win. Most harnesses already log their prompts; add
one line to log the retrieved memories' provenance alongside, and
you can replay any answer later.

### 2. Walk the graph for lineage

Context, Memory, and the connections between them live in the same
ApertureDB graph. A query like "every memory that touched
`memory.py`" walks `git log --follow` plus the Nexus graph edges to
return every PR, commit, and principal that ever modified the file.

The [ask-the-codebase](ask-the-codebase.md) demo includes a working
lineage view: click a file node in the graph to see every commit
and principal that touched it. The same traversal applies to
customer tickets, research threads, or any other domain where you
want to trace an answer back to its sources.

### 3. Replay a session

Every memory is scoped to a session. Pass `session_name=` to
`memory.search(filters=...)` to see everything that session wrote
or read. This is the one-call way to answer "what was the agent
working with when it made that call?"

```python
replay = memory.search(filters={"session_name": "ticket-4521"}, k=500)
# replay is ordered by relevance; sort by created_at for a timeline
```

## Correlating behaviour changes to memory changes

The question "the agent used to answer this well, what changed?"
is a diff between two timestamps:

```python
before = memory.search(filters={"session_name": s, "before": t0}, k=1000)
after  = memory.search(filters={"session_name": s, "since":  t0}, k=1000)
```

v1 doesn't have `before` and `since` as first-class filter keys. The
[nexus_v2 memory time ops](concepts.md) issue tracks adding them. For
now, filter in-process on `created_at`.

## What v2 will add

A `memory.explain(result)` convenience that returns the full chain
behind a specific result (the context, the session, the lineage
edges, the principal) in one call, without the caller having to
compose a graph query. Current API gives you all the data; v2 gives
you the one-liner.

Observability work on the roadmap also includes a lineage sidebar in
the demo UI (visible today for file-level traces in
[ask-the-codebase](ask-the-codebase.md), generalising later) and
richer time filters on `memory.search()`.

## See also

- [Choosing what to persist](curation.md). The companion page: the
  decisions you make at write time are what you'll be auditing later.
- [Concepts: how the three objects relate](concepts.md#how-the-three-objects-relate)
