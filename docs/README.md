---
title: Aperture Nexus Documentation
description: Cognition infrastructure for AI agents, built on ApertureDB. We call it the Cognition Engine.
---

# Aperture Nexus

Agents that remember across sessions, tools, and model providers,
without moving your data each time. Fresh memory, lower token
spend, preferences that stick, and every answer traceable to what
the agent actually read. Cognition infrastructure for AI agents,
built on [ApertureDB](https://aperturedata.io). We call it the
Cognition Engine.

Most agents forget everything the moment a session ends. The ones
that try to remember save disconnected text chunks in a vector
store, with no who did this, no when, no link to the source, no
sense of what has already been tried. Teams end up with one silo
per tool and per person, each solving the same problem from scratch.

Aperture Nexus is the memory, context, and knowledge layer built
on ApertureDB (the unified graph, vector, and multimodal database).
Every memory carries the context that produced it, connects to
existing Knowledge, and is reachable from any session, tool, or
teammate on the same principal.

![aperture-nexus hello world](https://raw.githubusercontent.com/aperture-data/aperture-nexus/main/demo/demo.gif)

---

## What you can build with it

- **A coding agent that persists across sessions and tools.**
  Your Claude Code at 9am, your Cursor at noon, your teammate
  joining tomorrow all see the same accumulated understanding of
  the codebase. Walkthrough:
  [ask-the-codebase](ask-the-codebase.md).

- **A customer-support agent that learns from past tickets.** The
  next conversation isn't the first. It carries forward what the
  user cares about, what has already been tried, and which answers
  landed. Walkthrough:
  [customer-support agent](customer-support-agent.md).

- **A research agent with provenance.** Every memory can trace back
  to the interaction, chunk, page, commit, or thread that produced
  it. See [Auditing what your agent read](provenance.md).

- **One memory backbone across your company.** Marketing, Support,
  and Engineering agents share baseline Knowledge but keep their
  own working Memory, scoped by principal and department. See
  [Sessions and Participants](concepts.md#sessions-and-participants).

Design-side pages for the two questions prospects ask first:
[Choosing what to persist](curation.md) and
[Auditing what your agent read](provenance.md).

---

## How It Works

The KMC model is not three static concepts. It is a loop: new
`Information` arrives with a `Context`, becomes a `Memory` when
committed, and later drives retrieval that reasons across Memory
and `Knowledge` together. Results produce new Information, and the
loop continues.

- **Knowledge (K)**: the general facts and relationships that
  don't change moment to moment. A shared baseline in ApertureDB.
- **Memory (M)**: what was captured in a particular interaction
  (a document, notes, an image, a fact), accumulated over time
  from new commits.
- **Context (C)**: the who, what, when, why, and how that makes
  a fact meaningful rather than merely retrievable.

```mermaid
flowchart LR
    C["Context (C)\nwho · what · when · why · how"]
    I["Information\nlocal Nexus buffer"]
    M["Memory (M)\nin ApertureDB, with connections"]
    K["Knowledge (K)\nshared baseline"]
    R["Reason / respond"]

    I -->|"commit()"| M
    C -->|"stamps every memory"| M
    C -->|"scopes"| R
    M --> R
    K --> R
    R -->|"new Information"| I
    R -.->|"surface · update · enrich · discard"| M
```

**Cognition** is what this loop enables: retrieval scoped to the
situation, reasoning that draws on both durable facts and recent
experience, and the ability to surface, update, or discard what an
agent is relying on as new evidence arrives. The dashed edges are
the **cognition hooks**, where a domain-specific layer or a human
keeps the loop honest.

The same model works for a single developer session, a multi-agent
pipeline, or a human+AI team sharing context across an enterprise.
Parallels to human memory (K as durable general knowledge, M as
recallable experience, working memory on the v2 roadmap) are a
useful mnemonic, not the product.

---

## Quick Start

For Python, [install Nexus from the checkout](getting-started.md#1-install-aperture-nexus)
and pip will install its SDK dependency from PyPI. The container walkthrough
requires Docker Compose and ORAS 1.3.

```bash
git clone https://github.com/aperture-data/aperture-nexus
cd aperture-nexus
./demo/run.sh
```

Or jump straight to [Getting Started](getting-started.md) to build
your own integration.

---

## Pages

| Page | What it covers |
|------|----------------|
| [Concepts](concepts.md) | KMC model, core objects, sessions, storage mapping |
| [Getting Started](getting-started.md) | Step-by-step to your first stored memory |
| [Choosing what to persist](curation.md) | Who decides what becomes a memory, when, and in what shape, and why v1 keeps the policy in your hands |
| [Auditing what your agent read](provenance.md) | How to see which memories an answer relied on, and how to correlate behaviour drift to memory drift |
| [API Reference](api-reference.md) | `Memory`, `Context`, `Information`, `MemoryTask` |
| [Configuration](configuration.md) | Every field in `aperture_nexus.json` |
| [Coding Assistant with Continuity](coding-assistant.md) | Text-only worked example: one principal, three sessions, continuity across days and tools |
| [Customer Support Agent](customer-support-agent.md) | Multi-agent pipeline with memories spanning text, images, and semantic image search |

See [`examples/`](https://github.com/aperture-data/aperture-nexus/tree/main/examples)
for runnable scripts covering each data modality.

---

## Related Resources

Longer-form writing on the ideas behind aperture-nexus:

- [Introducing Aperture Nexus: Multimodal Memory](https://www.aperturedata.io/resources/introducing-aperture-nexus-multimodal-memory) — launch post, the KMC model, and the cognition stack.
- [AI Memory & Cognition: The Architect's Playbook](https://www.aperturedata.io/resources/ai-memory-cognition-the-architects-playbook) — design patterns for enterprise AI memory.
- [AI Memory & Cognition Landscape Deep Dive](https://www.aperturedata.io/resources/ai-memory-cognition-landscape-deep-dive) — where existing tools sit and what is missing.
- [The Spectrum of Machine Cognition: Evaluating Frameworks (Part 2A)](https://www.aperturedata.io/resources/the-spectrum-of-machine-cognition-evaluating-frameworks-part2-a) — how to compare cognition frameworks.
- [Human Memory: The Perfect Template for AI Memory](https://www.aperturedata.io/resources/human-memory-the-perfect-template-for-ai-memory) — the biological analogy that shaped KMC.
- [Context Graphs: Their Implementation, Human Judgment & Machine Agency](https://www.aperturedata.io/resources/context-graphs-their-implementation-human-judgment-machine-agency) — Context as a first-class citizen.

Podcast — *The Cognitive Layer*:

- [Episode 1: Himanshu (Netflix)](https://www.aperturedata.io/resources/the-cognitive-layer-episode1-himanshu-netflix)
