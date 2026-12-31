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

![aperture-nexus hello world](demo/demo.gif)

---

## What you can build with it

- **A coding agent that persists across sessions and tools.**
  Your Claude Code at 9am, your Cursor at noon, your teammate
  joining tomorrow all see the same accumulated understanding of
  the codebase. Walkthrough:
  [ask-the-codebase](docs/ask-the-codebase.md).

- **A customer-support agent that learns from past tickets.** The
  next conversation isn't the first. It carries forward what the
  user cares about, what has already been tried, and which answers
  landed. Walkthrough:
  [customer-support agent](docs/customer-support-agent.md).

- **A research agent with provenance.** Every memory can trace back
  to the interaction, chunk, page, commit, or thread that produced
  it. Audit what your agent is actually relying on. The
  [ask-the-codebase](docs/ask-the-codebase.md) demo includes a
  file-lineage graph view that shows this on real git history. See
  [Auditing what your agent read](docs/provenance.md).

- **One memory backbone across your company.** Marketing, Support,
  and Engineering agents share baseline Knowledge but keep their
  own working Memory, scoped by principal and department. See
  [Sessions and Participants](docs/concepts.md#sessions-and-participants).

Separate design-side pages explain
[choosing what to persist](docs/curation.md) and
[auditing what your agent read](docs/provenance.md), the two
questions prospects most commonly ask in the first ten minutes.

---

## Prerequisites

All the try-it paths below assume the same base. Install these
first if you don't already have them:

- **Docker Desktop** (Mac / Windows) or **Docker Engine** (Linux),
  plus **Docker Compose 2.39.4** or later (required for OCI-sourced
  compose configs).
  [Install Docker](https://docs.docker.com/get-started/get-docker/).
- **ORAS 1.3** (used by Docker Compose to pull the ApertureDB
  package). [Install ORAS](https://oras.land/docs/installation).
- **Python 3.10+** for the local SDK and the webapp demo.
  [python.org](https://www.python.org/downloads/) or
  `brew install python` on Mac.
- **git**, pre-installed on most machines; otherwise
  [git-scm.com](https://git-scm.com/downloads).
- Roughly 4 GB free RAM and 10 GB disk for the ApertureDB images
  on first pull.

Optional (unlocks LLM-synthesised answers in the webapp path): an
**Anthropic** or **OpenAI** API key, exported as `ANTHROPIC_API_KEY`
or `OPENAI_API_KEY` before launching.

---

## Try It Now: One Command

```bash
git clone https://github.com/aperture-data/aperture-nexus
cd aperture-nexus
./demo/run.sh
```

Requires [Docker Desktop](https://docs.docker.com/get-started/get-docker/)
(Mac / Windows) or [Docker Engine](https://docs.docker.com/engine/install/)
(Linux), Docker Compose 2.39.4 or later, and ORAS 1.3.
For local Python setup, see
[Installation](#installation).

The first run downloads Docker images if not already cached, so allow
**3–5 minutes**. Subsequent runs start in seconds.

The walkthrough pauses at each step so you can read what's happening before
it proceeds. All services (ApertureDB, the Lenz gateway, and the web UI)
start automatically. Explore stored data at **https://localhost:8443**
(ApertureDB web UI; http://localhost:8087 redirects there, and the certificate
is self-signed) while the demo is running.

When the demo finishes, the stack keeps running so you can explore the web UI.
Stop it when you're done:

```
docker compose down      # stop (data is preserved)
docker compose down -v   # stop and wipe all data
```

> **Demo vs. dev stack:** The `--profile demo` flag runs a self-contained
> guided walkthrough that creates and cleans up all demo data automatically.
> To start a persistent ApertureDB stack for your own development (without
> the demo), follow the [ApertureDB setup instructions](#aperturedb).

---

## Try it on your own repo

The CLI walkthrough above is a scripted demo. The command below
gives you the **ask-the-codebase webapp** (chat plus knowledge
graph) running locally against **any git repo on your machine**:

```bash
git clone https://github.com/aperture-data/aperture-nexus
cd aperture-nexus
./demo/webapp/try-on-my-repo.sh /path/to/your/repo
```

The script does the whole chain: brings up ApertureDB, installs
the webapp's Python deps, ingests your repo's files and git
history, starts the webapp. First run takes 5-10 minutes depending
on repo size. Re-runs start in seconds. When it says `webapp ready`,
open <http://localhost:9001>.

Stop everything when you're done:

```bash
./demo/webapp/try-on-my-repo.sh --down
```

Running the script with no path points it at the aperture-nexus
checkout itself (same content as the hosted demo). See
[demo/webapp/README.md](demo/webapp/README.md) for the manual
step-by-step if the script breaks or you want to understand the
pieces.

---

## How it works

The three building blocks form a continuous loop: **Knowledge** (the
shared baseline of facts your systems can rely on), **Memory** (what
has been captured in each interaction, such as documents, notes,
images, and facts, accumulated over time from new commits), and
**Context** (the who / what / when / why / how frame that makes
retrieval meaningful). New `Information` arrives with `Context`,
becomes `Memory` when committed, and drives retrieval that reasons
across Memory and Knowledge together. Results produce new
Information, and the loop continues. **Cognition** is what this loop
enables: not just storage and lookup, but the ability to surface
what an agent is relying on, update or discard beliefs as new
evidence arrives, and let recent memories harden into shared
Knowledge over time.

**Continuity across sessions and tools.** One shared memory backbone
for every session, tool, and teammate on the same principal. Your
Claude Code session from this morning, your Cursor session at lunch,
your teammate joining the project tomorrow all see the same
accumulated Knowledge and Memory.

**Vector search plus knowledge graph, not vectors alone.** Vector
search returns the top-K semantically similar chunks and stops. Nexus
adds the knowledge graph on top, in the same store. Context (who,
what, when, why, and how) is stamped on every commit; existing
Knowledge lives alongside. Retrieval combines vector similarity with
graph structure, so what comes back is not just "closest in embedding
space" but the specific Memory plus the Knowledge and Context that
together form the cognitive basis for answering the question. This
mirrors how human memory works: recall is scoped by the situation you
are in (Context) and connected to what you already know (Knowledge),
not just what feels similar to whatever you are thinking about.

**Filtered KNN that stays fast as the corpus grows.** For workloads
where queries narrow by scope (per-session, per-user, per-department),
set `descriptor_engine: "ACORN"` in `aperture_nexus.json`. ACORN is
ApertureDB's filtered-KNN engine. It keeps the cost scaling with the
filtered subset rather than the whole descriptor class, which is the
common case for agent memory. HNSW remains the default for workloads
dominated by unfiltered semantic search.

**Lineage on demand.** Every commit's origin is right there in the same
graph. Trace a memory back to the interaction that produced it, spot
duplicates by source, audit what the agent has been relying on.
Available when you want it, out of the way when you don't.

**Team and department scale.** Adding a user is one call:
`NexusAdmin.create_principal(user_id=..., organization=...,
department=...)`. Every memory carries the principal, organization, and
department that created it, and search scopes by that frame
automatically. One memory backbone across the company, not a silo per
tool or per person.

**Security and privacy.** Admin credentials live only where principals
are created, never in application code. Every operation enforces the
caller's permissions. Self-host on Docker Compose or Kubernetes, or run
on a cloud ApertureDB instance under your control. No third-party
service sees your memories or your queries.

**Ready for whatever your work adds next.** Text today; documents,
images, video, audio, or structured records whenever your agents need
them. Same store, same graph, same API. The capability is already there
because ApertureDB is what backs Nexus. No second stack to bolt on, no
migration when your work grows past chat logs.

---

## Quickstart

```bash
# One-time setup: creates your principal and writes NEXUS_API_KEY to .env
adb-nexus init
```

```python
import os
from aperture_nexus import Memory, Context, Information

memory = Memory()
principal = memory.authenticate(
    user_id="alice",
    api_key=os.environ["NEXUS_API_KEY"],
)

ctx = Context(
    principal=principal,
    session_name="support-2024-001",
    purpose="Customer reporting missing order",
)

info = Information(context_id=ctx.id)
info.log(text="Customer says order #4821 never arrived")
info.log(text="Order was marked delivered on April 3rd")

# Store: no model calls required
memory.commit(ctx, info)

# Search by metadata: works immediately, no embedding model needed
results = memory.search(filters={"session_name": "support-2024-001"})
```

For semantic search, generate embeddings at commit time and query by content:

```python
# Requires an embedding model. See the Models section below.
memory.process_and_commit(ctx, info)
results = memory.search(query="missing orders last week")
```

---

Before starting an existing installation, review its data volumes and
configuration. The local setup does not migrate them.

Nexus stores media in the NexusBlob, NexusImage and NexusVideo classes. Each
modality and model has a named descriptor class and vector index.

## Installation

aperture-nexus v0.2.1 is not yet on PyPI. Install directly from the repository:

```bash
git clone https://github.com/aperture-data/aperture-nexus
cd aperture-nexus
python -m pip install --upgrade "aperturedb>=1.0.3,<2" .
```

Use Python 3.10 or later with the ApertureDB Python SDK 1.0.3.

Optional features:

```bash
python -m pip install ".[video]"    # video frame extraction (opencv-python)
python -m pip install ".[clip]"     # CLIP embeddings for text and images
python -m pip install ".[tokens]"   # token-based text chunking
python -m pip install ".[metrics]"  # Prometheus metrics export
python -m pip install ".[all]"      # everything
```

> **Video embedding performance:** The built-in video embedder extracts frames
> with CLIP, which is slow for anything beyond short clips because each frame is
> embedded individually. For production workloads, pass a pre-computed embedding
> directly via `info.log(video=..., embedding=my_vector, embedding_model="...")`,
> or use `memory.commit()` (raw storage, no embedding) and add a dedicated video
> model later.

---

## Models

Models are only needed for `process_and_commit()`. If you use `commit()` for
raw storage, or supply pre-computed embeddings, you can skip this section.

### CLIP: One Model for Text, Images, and Video

CLIP is trained on text-image pairs and puts both in a shared embedding
space, so a text query can find images and an image query can find
text. It is the simplest configuration and the recommended starting
point. Video is not native to CLIP; Nexus makes it work by sampling
frames (requires `opencv-python`), embedding each with the CLIP image
encoder, and mean-pooling per clip. Retrieval quality on video is a
function of the image encoder alone.

Install:

```bash
python -m pip install '.[clip]'
```

Configure in `aperture_nexus.json`:

```json
{
    "models": {
        "text_embedding": "ViT-B/16",
        "image_embedding": "ViT-B/16",
        "video_embedding": "ViT-B/16"
    }
}
```

Two limitations to keep in mind:

- **77-token text limit.** CLIP truncates input at 77 tokens (~300 characters).
  Longer passages are chunked automatically using `processing.text_chunk_size`.
  For long-document workloads, a dedicated text model gives better recall.
- **Trained on image-text pairs.** CLIP retrieval quality for pure-text
  queries is lower than purpose-built text models such as BGE-M3 or
  `text-embedding-3-small`.

### Dedicated Text Model + CLIP for Images and Video

For workloads that mix document retrieval with image search, use a dedicated
text model alongside CLIP for images and video:

```json
{
    "models": {
        "text_embedding": "text-embedding-3-small",
        "image_embedding": "ViT-B/16",
        "video_embedding": "ViT-B/16"
    }
}
```

> **Note:** Text and image embeddings are stored in separate ApertureDB
> descriptor classes. Cross-modal search (text query to image results) requires
> a shared embedding space; CLIP provides this, but separate models do not.

### Pre-Computed Embeddings

Skip model configuration by supplying embeddings directly at log time:

```python
info.log(
    image="photo.jpg",
    embedding=my_vector,           # numpy array
    embedding_model="my-model",    # recorded in metadata
)
memory.commit(ctx, info)           # no model calls
```

The same pattern works for text, blob, and video entries.

---

## ApertureDB

To start ApertureDB and the Web UI locally, run this command from the
repository root. Data persists across restarts.

```bash
docker compose up -d
```

For local development, this stack enables plaintext TCP through the proxy
on `127.0.0.1:55556`. The proxy also accepts native TLS on `127.0.0.1:55557`.
Set `APERTUREDB_PORT` and `APERTUREDB_TLS_PORT` to change those host ports.

```
docker compose down      # stop (data preserved)
docker compose down -v   # stop and wipe all data
```

**ApertureDB Web UI** is available at `https://localhost:8443` after startup;
`http://localhost:8087` redirects there. The certificate is self-signed.
Use it to inspect what is stored in ApertureDB (entities, connections,
descriptors, images), which is a useful way to verify that memories were
committed correctly.

> **License note:** See the
> [ApertureDB Docker image license](https://www.aperturedata.io/docker-license)
> and [contact ApertureData](https://www.aperturedata.io/contact-us) for
> production licensing.

> **Upgrade note (descriptor-property indexes).** Starting with the next
> release, Nexus ensures `kind: "ordered"` indexes on the scope properties
> it stamps on every Descriptor (`context_id`, `session_id`, `user_id`,
> `department`, `organization`, `session_name`, `purpose`, `commit_id`,
> `entry_id`, `created_at`). This removes a hidden table scan on every
> scoped `memory.search(filters=...)`. For embedding models declared in
> `aperture_nexus.json` the indexes are created up front at schema init
> (on the first `commit()`, or on an explicit `memory.ensure_schema()`
> call). Models supplied only at runtime (via
> `info.log(embedding_model=...)`) fall back to lazy per-class creation
> on their first commit. Index creation is idempotent in ApertureDB 1.0
> and safe on upgrade. For very large pre-existing descriptor classes
> the one-time backfill can take longer than a cold-start on a fresh
> class.

---

## Environment Variables

| Variable | Required | Description |
|----------|----------|-------------|
| `APERTUREDB_KEY` | One of these three | Encoded connection key. Generated by `adb config`. Preferred for production. |
| `APERTUREDB_JSON` | | JSON connection config: `{"host":"...","port":55556,"username":"...","password":"...","use_ssl":false}`. Used for local dev and the Docker Compose setup. |
| `APERTUREDB_CONFIG` | | Name of a saved `adb config` configuration to use. |
| `NEXUS_API_KEY` | Yes (app code) | App-level key for `memory.authenticate()`. Written to `.env` by `adb-nexus init`. |
| `APERTURE_NEXUS_CONFIG` | No | Path to `aperture_nexus.json`. Overrides automatic discovery. |
| `APERTURE_NEXUS_LOG_LEVEL` | No | Internal log level: `DEBUG` `INFO` `WARNING` `ERROR`. Default: `ERROR`. |
| `APERTURE_NEXUS_UI_API_KEY` | When UI is hosted | API key for the web UI. Required when `ui.host` is not `127.0.0.1`. Never put this value in `aperture_nexus.json`. |

ApertureDB credentials are resolved in this priority order:

1. `APERTUREDB_KEY`: a single encoded key (simplest, recommended for production)
2. `APERTUREDB_JSON`: JSON string with host, port, username, password, use_ssl
3. Active `adb` configuration set via `adb config`

---

## Setup

```bash
adb-nexus init      # interactive setup: creates aperture_nexus.json and .env
adb-nexus validate  # test your connection and config
```

---

## Documentation

Full documentation is in the [`docs/`](docs/) folder:

| Page | Contents |
|------|----------|
| [Concepts](docs/concepts.md) | The KMC model, ApertureDB storage mapping, architecture diagrams |
| [API Reference](docs/api-reference.md) | `Memory`, `Context`, `Information`, `MemoryTask`, exceptions |
| [Configuration](docs/configuration.md) | Every field in `aperture_nexus.json` with defaults and env var overrides |
| [Customer Support Agent](docs/customer-support-agent.md) | Multi-agent multimodal pipeline with CLIP semantic search: a worked example |

### Knowledge Graph at a Glance

Every `commit()` creates a `NexusCommit` entity connected to its `NexusContext`,
`NexusUser`, and content (blobs, images, videos). The full graph:

![aperture-nexus schema graph](demo/nexus_schema.png)

See [Concepts → ApertureDB Storage Mapping](docs/concepts.md#aperturedb-storage-mapping)
for the per-connection breakdown.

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

---

## CLI

```bash
adb-nexus init                             # interactive setup wizard
adb-nexus init --defaults                  # non-interactive, all defaults
adb-nexus validate                         # test connection and config
adb-nexus validate --config path/to/x.json
```

---

## Security

- No root required; all paths and ports are user-accessible
- Credentials via environment, never hardcoded in config or source
- UI binds to `127.0.0.1` by default; network access requires an explicit `api_key`
- `.env` is automatically added to `.gitignore` by `adb-nexus init`

---

## Enterprise Design

aperture-nexus is designed for deployment at any scale, from a single
developer's Claude session to a multi-team organization.

### Credential Separation

Admin credentials (ApertureDB `APERTUREDB_KEY`) are isolated to one place:
`adb-nexus init`. Everything else (application code, AI agent sessions,
and search queries) uses only:

- **Regular ApertureDB credentials**: connection to the DB
- **`NEXUS_API_KEY`**: user-level credential written to `.env` by `init`

No application code ever needs admin credentials. A compromised session
cannot create or delete principals.

### Authentication Flow

```
┌─────────────────────┐        ┌──────────────────────┐
│   adb-nexus init    │        │   Application / Agent │
│  (admin creds only) │        │  (regular creds only) │
│                     │        │                       │
│  create_principal() │        │  memory.authenticate()│
│  → NEXUS_API_KEY    │──.env─▶│  → Principal          │
│    written to .env  │        │  → Context            │
└─────────────────────┘        │  → memory.commit()    │
                                └──────────────────────┘
```

### Key Rotation

If a principal's key needs to be replaced (new device, suspected exposure),
an admin rotates it with no DB schema changes and no session disruption:

```python
from aperture_nexus import NexusAdmin

admin = NexusAdmin()  # requires admin ApertureDB credentials
new_key = admin.rotate_key(user_id="alice")
# Deliver new_key to alice; update her .env
```

The previous key is invalidated immediately. All existing memories are
retained; rotation affects authentication only, not stored data.

### Multi-User and Multi-Tenant

Each principal has `user_id`, `department`, and `organization` properties
stamped on every stored object. This is the foundation for the v2
permissions model (Personal / Project / Team / Company retrieval scoping)
without requiring any schema migration.

---

## Roadmap

v0.1 ships the core Nexus API (commit, search, connect, and authenticate) that implements the KMC model, validated against live ApertureDB.

**Coming in v2:**

| Feature | What it enables |
|---------|----------------|
| MCP server (`adb-nexus mcp`) | Persistent memory in Claude Code, Cursor, Windsurf, and any MCP-compatible client |
| Working memory | Search, deduplicate, and consolidate staged `Information` before commit: a short-term layer between raw input and durable Memory |
| Bulk ingest for existing knowledge | Import an organization's existing documents, past tickets, transcripts, and archives into Memory alongside new agent commits |
| Memory updates with lineage | `Memory.update()`: supersede a memory while retaining full history via `superseded_by` |
| Time and tag operations on committed Memory | `memory.search(since=..., tag=...)` and `memory.remove(tag=...)` mirroring what the `Information` buffer already supports |
| Preference profiles | Per-category preferences (`coding`, `writing`, `email`) stored as searchable memories |
| Visibility model | `private` / `department` / `organization` / `shared`, enforced automatically at search time |
| Hybrid keyword + vector search | BM25-style keyword scoring blended with vector similarity |
| GraphRAG neighborhood search | `search(neighborhood=2)`: traverse the knowledge graph from matched results |
| Multimodal-native descriptor classes | One shared set per CLIP variant with a modality property, so cross-modal KNN works natively |
| Recency weighting | Configurable decay in search scoring; `search(lookback=30)` |
| Memory archiving + consolidation | TTL policies and LLM-based consolidation of older memories into Knowledge |
| Web UI | Browser interface for browsing sessions, contexts, memories, and search |
| Async commit (validated) | `async_process_and_commit()` re-exposed after live integration testing and persistent task status |

**Shape what gets built:** [Join the v2 discussion →](https://github.com/aperture-data/aperture-nexus/discussions)

Tell us what you're building and what would unblock you. We prioritize based on real use cases.

---

## License

aperture-nexus is released under the [MIT License](LICENSE).

> **Note:** This license covers aperture-nexus only. ApertureDB is licensed separately; see the [ApertureDB Docker license](https://www.aperturedata.io/docker-license) and [contact ApertureData](https://www.aperturedata.io/contact-us) for production use.

---

## Contributing

See [CLAUDE.md](CLAUDE.md) for development guidelines, conventions, and PR workflow.

## Existing data and generated files

Before reusing a database, check the `nodes` and `edges` in `GetSchema` against
the class names configured for your application.

On a dedicated database, you can rename an entire object class with the update
command for its type. For example, if `Images` is unused, send
`[{"UpdateImage":{"with_class":"Image","new_class":"Images"}}]`.
Supply only `with_class` and `new_class`. Additional filters or an existing
destination class move individual records. Check the result with `GetSchema`.

For shared databases, coordinate any schema changes with the other applications.
Regenerate connection CSVs and cached identifiers using the current schema.
