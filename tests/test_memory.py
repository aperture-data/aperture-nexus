"""
Unit tests for aperture_nexus.memory (Memory, SearchResult).

Tests cover:
- commit(): happy path, empty info raises, drain called on success,
  storage error propagated, connection error propagated
- process_and_commit(): pre-computed embeddings used as-is;
  missing model raises NexusConfigError
- async_process_and_commit(): returns MemoryTask, drains info immediately,
  task transitions to complete/failed
- search(): ndarray without modality raises; metadata-only; vector search;
  min_score filtering; unknown modality raises; unknown filter key raises
- connect(): happy path; empty relationship raises
- remove(): happy path (commit_id, context_id, session_id, before, since, results);
  no-filter raises; results + filter raises; before+since raises; empty string raises
- pending_commits() / failed_commits(): task list filtering
- authenticate(): valid credentials return Principal, wrong key raises,
  unknown user raises, DB error raises NexusConnectionError
- stats(): raises NexusConfigError when prometheus not installed
- _resolve_session_id(): uses session_id if set; derives from session_name
- _build_constraints(): known keys pass, unknown key raises
- _ensure_descriptor_set(): creates on first use, skips if exists

All tests use mock_connector — no live ApertureDB required.
"""

import asyncio
from datetime import datetime
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from aperturedb.types import QueryResults

from aperture_nexus.admin import _hash_key
from aperture_nexus.auth import Principal
from aperture_nexus.exceptions import (
    NexusConfigError,
    NexusConnectionError,
    NexusPermissionError,
    NexusStorageError,
    NexusValidationError,
)
from aperture_nexus.memory import Memory, MemoryEntry, SearchResult


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _find_response(count: int = 0, entities: list | None = None) -> tuple:
    body: dict = {"status": 0, "count": count}
    if entities is not None:
        body["entities"] = entities
    return ([{"FindEntity": body}], [])


def _find_descriptor_set_response(count: int = 0) -> tuple:
    return ([{"GetIndexes": {"status": 0, "indexes": [{"kind": "acorn"}] * count}}], [])


def _capture_writes(captured):
    """Record submitted transactions and return a result for every command."""
    def capture(commands, blobs=None):
        captured.append(commands)
        if len(commands) == 1 and "GetIndexes" in commands[0]:
            return _find_descriptor_set_response(count=1)
        return ([{next(iter(command)): {"status": 0}} for command in commands], [])

    return capture


# Mirrors the 10 property-index CreateIndex calls that
# Memory._ensure_descriptor_property_indexes issues (once per class per
# Memory instance). Splat `*_ok_descriptor_property_indexes()` into a
# side_effect list immediately after the GetIndexes response for a
# descriptor class.
_DESCRIPTOR_PROP_INDEX_COUNT = 10


def _ok_descriptor_property_indexes() -> list:
    return [([{"CreateIndex": {"status": 0}}], []) for _ in range(_DESCRIPTOR_PROP_INDEX_COUNT)]


def _find_descriptor_response(
    descriptors: list | None = None, distances: list | None = None
) -> tuple:
    # ApertureDB returns descriptors under "entities"; distance is
    # the "_distance" property on each entity, not a separate list.
    body: dict = {"status": 0}
    if descriptors is not None:
        entities = []
        for i, d in enumerate(descriptors):
            ent = dict(d)
            if distances is not None and i < len(distances):
                ent["_distance"] = distances[i]
            entities.append(ent)
        body["entities"] = entities
    return ([{"FindDescriptor": body}, {"FindBlob": {"status": 0, "entities": []}}], [])


def _ok_response(cmd_name: str = "AddEntity") -> tuple:
    return ([{cmd_name: {"status": 0}}], [])


def _ok_commit_response() -> tuple:
    """3-command batch: AddEntity(NexusCommit) + FindEntity + AddConnection."""
    return ([
        {"AddEntity":    {"status": 0}},
        {"FindEntity":   {"status": 0}},
        {"AddConnection": {"status": 0}},
    ], [])


def _ok_entry_response(content_cmd: str = "AddBlob") -> tuple:
    """5-command batch: 2×FindEntity(commit+ctx) + content + 2×AddConnection."""
    return ([
        {"FindEntity":    {"status": 0}},
        {"FindEntity":    {"status": 0}},
        {content_cmd:     {"status": 0}},
        {"AddConnection": {"status": 0}},
        {"AddConnection": {"status": 0}},
    ], [])


def _ok_atomic_write_response(content_cmd: str = "AddBlob") -> tuple:
    """7-command batch: 2×FindEntity + content + descriptor + 3×AddConnection."""
    return ([
        {"FindEntity":    {"status": 0}},
        {"FindEntity":    {"status": 0}},
        {content_cmd:     {"status": 0}},
        {"AddDescriptor": {"status": 0}},
        {"AddConnection": {"status": 0}},
        {"AddConnection": {"status": 0}},
        {"AddConnection": {"status": 0}},
    ], [])


def _metadata_search_response(
    blob_entities=None, image_entities=None, video_entities=None
) -> tuple:
    """Response for a FindBlob+FindImage+FindVideo multi-command metadata search."""
    return ([
        {"FindBlob": {"status": 0, "entities": blob_entities or []}},
        {"FindImage": {"status": 0, "entities": image_entities or []}},
        {"FindVideo": {"status": 0, "entities": video_entities or []}},
    ], [])


def _make_memory(mock_connector):
    m = Memory(db_client=mock_connector)
    m._schema_ensured = True  # skip CreateIndex calls in unit tests
    m._ensured_contexts = set()  # start fresh per test
    return m


def _make_principal(user_id: str = "alice"):
    from aperture_nexus.auth import Principal
    return Principal(user_id=user_id, user_name="Test User")


def _make_ctx(principal=None, session_id: str | None = "s-001",
              session_name: str | None = None):
    from aperture_nexus.context import Context
    p = principal or _make_principal()
    kwargs: dict = {"principal": p}
    if session_id is not None:
        kwargs["session_id"] = session_id
    if session_name is not None:
        kwargs["session_name"] = session_name
    return Context(**kwargs)


def _make_info(ctx=None):
    from aperture_nexus.information import Information
    c = ctx or _make_ctx()
    return Information(context_id=c.id)


def _ok_conn_response() -> tuple:
    """5-command batch: 3×FindEntity + 2×AddConnection (session_context + user_context)."""
    return ([
        {"FindEntity":    {"status": 0}},
        {"FindEntity":    {"status": 0}},
        {"FindEntity":    {"status": 0}},
        {"AddConnection": {"status": 0}},
        {"AddConnection": {"status": 0}},
    ], [])


# Standard sequence for a commit() with one text entry.
#   1. AddEntity session  (if_not_found)
#   2. AddEntity context  (if_not_found)
#   3. nexus_session_context + nexus_user_context  (3×FindEntity + 2×AddConnection)
#   4. ensure_commit NexusCommit entity            (AddEntity + FindEntity + AddConnection)
#   5. write_entry text blob                       (2×FindEntity + AddBlob + 2×AddConnection)
def _commit_side_effects():
    return [
        _ok_response("AddEntity"),      # ensure_session
        _ok_response("AddEntity"),      # ensure_context
        _ok_conn_response(),            # session_context + user_context connections
        _ok_commit_response(),          # ensure_commit
        _ok_entry_response("AddBlob"),  # write text entry
    ]


# Alias — both fresh and existing sessions have the same mock shape now
_commit_side_effects_fresh = _commit_side_effects
_commit_side_effects_existing = _commit_side_effects


# ---------------------------------------------------------------------------
# commit()
# ---------------------------------------------------------------------------


class TestCommit:
    def test_happy_path_returns_commit_id(self, mock_connector):
        mock_connector.query.side_effect = _commit_side_effects_existing()
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        info.log(text="hello")
        commit_id = memory.commit(ctx, info)
        assert isinstance(commit_id, str) and len(commit_id) > 10
        # commit_id is a new UUID — distinct from the context id
        assert commit_id != ctx.id

    def test_drains_info_after_success(self, mock_connector):
        mock_connector.query.side_effect = _commit_side_effects_existing()
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        info.log(text="hello")
        assert len(info) == 1
        memory.commit(ctx, info)
        assert len(info) == 0

    def test_does_not_drain_on_failure(self, mock_connector):
        mock_connector.query.side_effect = [
            _ok_response("AddEntity"),  # ensure_session (if_not_found)
            _ok_response("AddEntity"),  # ensure_context (if_not_found)
            (QueryResults([], {"version": 3, "status": 400, "outcome": "rejected",
                               "code": "invalid_query"}), []),
        ]
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        info.log(text="hello")
        with pytest.raises(NexusStorageError):
            memory.commit(ctx, info)
        assert len(info) == 1   # not drained

    def test_empty_info_raises(self, mock_connector):
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        with pytest.raises(NexusValidationError, match="no entries"):
            memory.commit(ctx, info)

    def test_creates_session_when_absent(self, mock_connector):
        # if_not_found: 1 AddEntity per ensure call regardless of prior state
        mock_connector.query.side_effect = _commit_side_effects()
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        info.log(text="hello")
        memory.commit(ctx, info)
        assert mock_connector.query.call_count == 5

    def test_skips_session_creation_when_present(self, mock_connector):
        # if_not_found: same query count whether session exists or not
        mock_connector.query.side_effect = _commit_side_effects()
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        info.log(text="hello")
        memory.commit(ctx, info)
        assert mock_connector.query.call_count == 5

    def test_storage_error_propagated(self, mock_connector):
        mock_connector.query.side_effect = [
            _ok_response("AddEntity"),  # ensure_session
            _ok_response("AddEntity"),  # ensure_context
            _ok_conn_response(),        # session_context + user_context connections
            _ok_commit_response(),      # ensure_commit
            (QueryResults([
                {"FindEntity": {"status": 0}},
                {"FindEntity": {"status": 0}},
                {"AddBlob": {"status": -1, "info": "conflict"}},
                {"AddConnection": None},
                {"AddConnection": None},
            ], {"version": 3, "status": 422, "outcome": "rolled_back",
                "code": "invalid_command"}), []),  # blob write fails
        ]
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        info.log(text="hello")
        with pytest.raises(NexusStorageError, match="conflict") as failure:
            memory.commit(ctx, info)
        assert failure.value.__cause__.command_index == 2
        assert failure.value.__cause__.command == "AddBlob"

    def test_metadata_included_in_blob_props(self, mock_connector):
        """metadata from log() is forwarded as ApertureDB properties."""
        mock_connector.query.side_effect = _commit_side_effects()
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        info.log(text="hello", metadata={"ticket_id": "T-99", "priority": 1})
        memory.commit(ctx, info)
        # The 5th call is the write_entry batch; AddBlob is at index 2 (after 2 FindEntity)
        blob_call_args = mock_connector.query.call_args_list[4][0][0]
        props = blob_call_args[2]["AddBlob"]["properties"]
        assert props["ticket_id"] == "T-99"
        assert props["priority"] == 1

    def test_connection_error_propagated(self, mock_connector):
        mock_connector.query.side_effect = NexusConnectionError("timeout")
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        info.log(text="hello")
        with pytest.raises(NexusConnectionError):
            memory.commit(ctx, info)

    def test_multiple_commits_on_same_info(self, mock_connector):
        """Each commit returns a distinct commit_id even for the same context."""
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)

        mock_connector.query.side_effect = _commit_side_effects_existing()
        info.log(text="first")
        mid1 = memory.commit(ctx, info)
        assert len(info) == 0

        # Second commit — context already ensured (skip conn cmd), provide 4 responses.
        mock_connector.query.side_effect = [
            _ok_response("AddEntity"),      # ensure_session (if_not_found)
            _ok_response("AddEntity"),      # ensure_context (if_not_found; conn skipped)
            _ok_commit_response(),          # ensure_commit (new commit_id)
            _ok_entry_response("AddBlob"),  # write text entry
        ]
        info.log(text="second")
        mid2 = memory.commit(ctx, info)
        assert len(info) == 0
        # Each commit generates a fresh UUID
        assert mid1 != mid2


# ---------------------------------------------------------------------------
# commit() — with embeddings
# ---------------------------------------------------------------------------


class TestCommitWithDescriptors:
    def test_writes_descriptor_for_precomputed_embedding(self, mock_connector):
        mock_connector.query.side_effect = [
            _ok_response("AddEntity"),                  # ensure_session
            _ok_response("AddEntity"),                  # ensure_context
            _ok_conn_response(),                        # session_context + user_context
            _ok_commit_response(),                      # ensure_commit
            _find_descriptor_set_response(count=1),     # _ensure_descriptor_sets (dset exists)
            *_ok_descriptor_property_indexes(),         # backfill descriptor-property indexes
            _ok_atomic_write_response("AddBlob"),       # 2×Find+AddBlob+AddDesc+3×AddConn
        ]
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        vec = np.ones(128, dtype=np.float32)
        info.log(text="hello", embedding=vec, embedding_model="test-model")
        memory.commit(ctx, info)
        assert mock_connector.query.call_count == 6 + _DESCRIPTOR_PROP_INDEX_COUNT

    def test_creates_descriptor_set_on_first_use(self, mock_connector):
        mock_connector.query.side_effect = [
            _ok_response("AddEntity"),                  # ensure_session
            _ok_response("AddEntity"),                  # ensure_context
            _ok_conn_response(),                        # session_context + user_context
            _ok_commit_response(),                      # ensure_commit
            _find_descriptor_set_response(count=0),     # _ensure_descriptor_sets: not found
            _ok_response("CreateIndex"),                # create dset vector index
            *_ok_descriptor_property_indexes(),         # scope-property indexes on fresh dset
            _ok_atomic_write_response("AddBlob"),       # 2×Find+AddBlob+AddDesc+3×AddConn
        ]
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        vec = np.ones(64, dtype=np.float32)
        info.log(text="hello", embedding=vec, embedding_model="test-model")
        memory.commit(ctx, info)
        assert mock_connector.query.call_count == 7 + _DESCRIPTOR_PROP_INDEX_COUNT


# ---------------------------------------------------------------------------
# process_and_commit()
# ---------------------------------------------------------------------------


class TestProcessAndCommit:
    def test_raises_config_error_when_no_model_and_no_precomputed(
        self, mock_connector
    ):
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        info.log(text="hello")  # no embedding
        with pytest.raises(NexusConfigError, match="No embedding model"):
            memory.process_and_commit(ctx, info)

    def test_uses_precomputed_embedding_without_model(self, mock_connector):
        mock_connector.query.side_effect = [
            _ok_response("AddEntity"),                # ensure_session
            _ok_response("AddEntity"),                # ensure_context
            _ok_conn_response(),                      # session_context + user_context
            _ok_commit_response(),                    # ensure_commit
            _find_descriptor_set_response(count=1),  # _ensure_descriptor_sets (in commit)
            *_ok_descriptor_property_indexes(),       # scope-property indexes
            _ok_atomic_write_response("AddBlob"),     # 2×Find+AddBlob+AddDesc+3×AddConn
        ]
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        vec = np.ones(128, dtype=np.float32)
        info.log(text="hello", embedding=vec, embedding_model="text-emb-3")
        mid = memory.process_and_commit(ctx, info)
        assert isinstance(mid, str)

    def test_blob_only_process_and_commit_raises_with_alternatives(
        self, mock_connector
    ):
        """process_and_commit on blob-only content must not silently skip.

        Nexus does not extract text from documents in v1. Raising here
        surfaces the limitation and points users at the three
        workarounds (upstream extraction, pre-computed embedding, or
        plain commit for opaque storage).
        """
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        info.log(blob=b"raw", document_type="pdf")
        with pytest.raises(NexusConfigError) as exc:
            memory.process_and_commit(ctx, info)
        msg = str(exc.value)
        assert "blob-only" in msg
        assert "'pdf'" in msg
        # Each of the three workarounds mentioned
        assert "info.log(text=" in msg
        assert "embedding=" in msg
        assert "memory.commit()" in msg

    def test_blob_only_commit_still_works(self, mock_connector):
        """commit() (not process_and_commit) accepts blob-only entries.

        Users who explicitly want opaque storage without embeddings
        should be able to keep using commit() without hitting the
        process_and_commit blob-only error.
        """
        mock_connector.query.side_effect = [
            _ok_response("AddEntity"),      # ensure_session
            _ok_response("AddEntity"),      # ensure_context
            _ok_conn_response(),            # session_context + user_context
            _ok_commit_response(),          # ensure_commit
            _ok_entry_response("AddBlob"),  # write blob entry
        ]
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        info.log(blob=b"raw", document_type="pdf")
        mid = memory.commit(ctx, info)
        assert isinstance(mid, str)

    def test_blob_with_precomputed_embedding_process_and_commit_works(
        self, mock_connector
    ):
        """Pre-computed embedding lets process_and_commit accept a blob.

        This is one of the escape hatches called out in the error
        message; assert it actually works so the guidance stays true.
        """
        mock_connector.query.side_effect = [
            _ok_response("AddEntity"),               # ensure_session
            _ok_response("AddEntity"),               # ensure_context
            _ok_conn_response(),                     # session/user context
            _ok_commit_response(),                   # ensure_commit
            _find_descriptor_set_response(count=1),  # _ensure_descriptor_sets
            *_ok_descriptor_property_indexes(),      # scope-property indexes
            _ok_atomic_write_response("AddBlob"),    # blob + descriptor
        ]
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        vec = np.ones(128, dtype=np.float32)
        info.log(
            blob=b"raw",
            document_type="pdf",
            embedding=vec,
            embedding_model="my-model",
        )
        mid = memory.process_and_commit(ctx, info)
        assert isinstance(mid, str)


# ---------------------------------------------------------------------------
# Video clip embeddings
# ---------------------------------------------------------------------------


class TestVideoClipEmbeddings:
    """Video entries produce per-clip Descriptors, not a single mean-pool."""

    def test_video_clip_embeddings_written_as_multiple_descriptors(
        self, mock_connector
    ):
        # video entry with 2 pre-generated clip embeddings (simulating what
        # _generate_missing_embeddings does when a CLIP model is configured).
        # Expected query sequence:
        #   1. _ensure_descriptor_sets → GetIndexes (exists)
        #   2. commit: AddEntity session (if_not_found), AddEntity context (if_not_found),
        #              nexus_session_context connection
        #   3. AddVideo
        #   4. _write_video_clip_descriptors → GetIndexes + AddDescriptor × 2
        clip1 = np.ones(128, dtype=np.float32)
        clip2 = np.zeros(128, dtype=np.float32) + 0.5
        # _ensure_descriptor_sets is now called inside commit(), after
        # ensure_context. Video clips: AddVideo is separate (not atomic)
        # because the descriptor is per-clip, not for the whole video.
        mock_connector.query.side_effect = [
            _ok_response("AddEntity"),                 # ensure_session (if_not_found)
            _ok_response("AddEntity"),                 # ensure_context (if_not_found)
            _ok_conn_response(),                       # session_context + user_context
            _ok_commit_response(),                     # ensure_commit
            _find_descriptor_set_response(count=1),   # _ensure_descriptor_sets (in commit)
            *_ok_descriptor_property_indexes(),       # scope-property indexes on video dset
            _ok_entry_response("AddVideo"),            # video blob + graph links
            _find_descriptor_set_response(count=1),   # _write_video_clip_descriptors dset check
            # same video dset, _descriptor_props_indexed cache hits, no CreateIndex calls
            _ok_response("AddDescriptor"),             # clip 1
            _ok_response("AddDescriptor"),             # clip 2
        ]
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        # Manually set video_clip_embeddings on the entry to bypass actual CLIP
        info.log(video=b"fakevideo")
        entry = info._entries[0]
        entry.video_clip_embeddings = [
            (clip1, {"start_frame": 0, "stop_frame": 29}),
            (clip2, {"start_frame": 30, "stop_frame": 59}),
        ]
        entry.embedding_model = "ViT-B-32"

        mid = memory.process_and_commit(ctx, info)
        assert isinstance(mid, str)

        # Verify AddDescriptor was called twice (once per clip)
        descriptor_calls = [
            call
            for call in mock_connector.query.call_args_list
            if call.args and any("AddDescriptor" in cmd for cmd in call.args[0])
        ]
        assert len(descriptor_calls) == 2

    def test_video_clip_descriptors_carry_frame_metadata(self, mock_connector):
        # Verify start_frame/stop_frame land on the Descriptor properties.
        clip_emb = np.ones(64, dtype=np.float32)
        captured_cmds = []

        mock_connector.query.side_effect = _capture_writes(captured_cmds)

        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        info.log(video=b"v")
        entry = info._entries[0]
        entry.video_clip_embeddings = [
            (clip_emb, {"start_frame": 5, "stop_frame": 34}),
        ]
        entry.embedding_model = "ViT-B-32"

        memory.process_and_commit(ctx, info)

        descriptor_cmd = next(
            cmd[0]["AddDescriptor"]
            for cmd in captured_cmds
            if cmd and "AddDescriptor" in cmd[0]
        )
        props = descriptor_cmd["properties"]
        assert props["start_frame"] == 5
        assert props["stop_frame"] == 34
        assert props["modality"] == "video"

    def test_single_precomputed_video_embedding_still_works(self, mock_connector):
        # A caller who passes embedding= directly gets an atomic
        # [AddVideo + AddDescriptor + AddConnection] write.
        vec = np.ones(128, dtype=np.float32)
        mock_connector.query.side_effect = [
            _ok_response("AddEntity"),                 # ensure_session (if_not_found)
            _ok_response("AddEntity"),                 # ensure_context (if_not_found)
            _ok_conn_response(),                       # session_context + user_context
            _ok_commit_response(),                     # ensure_commit
            _find_descriptor_set_response(count=1),   # _ensure_descriptor_sets (in commit)
            *_ok_descriptor_property_indexes(),       # scope-property indexes
            _ok_atomic_write_response("AddVideo"),     # 2×Find+AddVideo+AddDesc+3×AddConn
        ]
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        # Pre-compute a single embedding — video_clip_embeddings stays None
        info.log(video=b"v", embedding=vec, embedding_model="ViT-B/16")
        mid = memory.process_and_commit(ctx, info)
        assert isinstance(mid, str)

        # The atomic batch contains AddDescriptor — counts as one descriptor write
        descriptor_calls = [
            call
            for call in mock_connector.query.call_args_list
            if call.args and any("AddDescriptor" in cmd for cmd in call.args[0])
        ]
        assert len(descriptor_calls) == 1


# ---------------------------------------------------------------------------
# async_process_and_commit()
# ---------------------------------------------------------------------------


class TestAsyncProcessAndCommit:
    @pytest.mark.asyncio
    async def test_returns_pending_task(self, mock_connector):
        mock_connector.query.side_effect = [
            _ok_response("AddEntity"),                # ensure_session (if_not_found)
            _ok_response("AddEntity"),                # ensure_context (if_not_found)
            _ok_conn_response(),                      # nexus_session_context connection
            _find_descriptor_set_response(count=1),  # _ensure_descriptor_sets (in commit)
            _ok_atomic_write_response("AddBlob"),    # [AddBlob+AddDescriptor+AddConnection]
        ]
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        vec = np.ones(32, dtype=np.float32)
        info.log(text="hi", embedding=vec, embedding_model="m")
        task = await memory.async_process_and_commit(ctx, info)
        assert task.status in ("pending", "processing", "complete")

    @pytest.mark.asyncio
    async def test_drains_info_immediately(self, mock_connector):
        mock_connector.query.side_effect = [
            _ok_response("AddEntity"),                # ensure_session (if_not_found)
            _ok_response("AddEntity"),                # ensure_context (if_not_found)
            _ok_conn_response(),                      # nexus_session_context connection
            _find_descriptor_set_response(count=1),  # _ensure_descriptor_sets (in commit)
            _ok_atomic_write_response("AddBlob"),    # [AddBlob+AddDescriptor+AddConnection]
        ]
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        vec = np.ones(32, dtype=np.float32)
        info.log(text="hi", embedding=vec, embedding_model="m")
        assert len(info) == 1
        await memory.async_process_and_commit(ctx, info)
        # info is drained immediately regardless of task completion
        assert len(info) == 0

    @pytest.mark.asyncio
    async def test_task_completes_successfully(self, mock_connector):
        # Blob + pre-computed embedding: process_and_commit requires
        # something to embed, so blob-only entries need an explicit
        # embedding for this path.
        mock_connector.query.side_effect = [
            _ok_response("AddEntity"),               # ensure_session
            _ok_response("AddEntity"),               # ensure_context
            _ok_conn_response(),                     # session/user context
            _ok_commit_response(),                   # ensure_commit
            _find_descriptor_set_response(count=1),  # _ensure_descriptor_sets
            *_ok_descriptor_property_indexes(),      # scope-property indexes
            _ok_atomic_write_response("AddBlob"),    # blob + descriptor
        ]
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        vec = np.ones(32, dtype=np.float32)
        info.log(
            blob=b"data", document_type="bin",
            embedding=vec, embedding_model="m",
        )
        task = await memory.async_process_and_commit(ctx, info)
        await task.wait()
        assert task.status == "complete"
        assert isinstance(task.commit_id, str)

    @pytest.mark.asyncio
    async def test_task_fails_on_storage_error(self, mock_connector):
        mock_connector.query.side_effect = NexusStorageError("db down")
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        # Include an embedding so the task reaches the DB call and the
        # mocked storage error is what actually surfaces.
        vec = np.ones(32, dtype=np.float32)
        info.log(
            blob=b"data", document_type="bin",
            embedding=vec, embedding_model="m",
        )
        task = await memory.async_process_and_commit(ctx, info)
        await task.wait()
        assert task.status == "failed"
        assert task.error_message is not None

    @pytest.mark.asyncio
    async def test_task_registered_in_memory_instance(self, mock_connector):
        mock_connector.query.side_effect = [
            _ok_response("AddEntity"),      # ensure_session (if_not_found)
            _ok_response("AddEntity"),      # ensure_context (if_not_found)
            _ok_conn_response(),            # session_context + user_context
            _ok_commit_response(),          # ensure_commit
            _ok_entry_response("AddBlob"),  # write blob entry
        ]
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        info.log(blob=b"d", document_type="bin")
        task = await memory.async_process_and_commit(ctx, info)
        assert task.task_id in memory._tasks


# ---------------------------------------------------------------------------
# search()
# ---------------------------------------------------------------------------


class TestSearch:
    def test_ndarray_without_modality_raises(self, mock_connector):
        memory = _make_memory(mock_connector)
        vec = np.ones(64, dtype=np.float32)
        with pytest.raises(NexusValidationError, match="modality is required"):
            memory.search(query=vec)

    def test_unknown_modality_raises(self, mock_connector):
        memory = _make_memory(mock_connector)
        vec = np.ones(64, dtype=np.float32)
        with pytest.raises(NexusValidationError, match="Unknown modality"):
            memory.search(query=vec, modality="audio")

    def test_metadata_only_search(self, mock_connector):
        # Metadata search queries FindBlob+FindImage+FindVideo in one batch.
        # Content entities use "context_id" (not "nexus_ctx_id").
        blob_entities = [
            {
                "context_id": "m-1",
                "session_id": "s-1",
                "created_at": "2024-01-01T00:00:00",
                "user_id": "alice",
                "document_type": "text",
            }
        ]
        mock_connector.query.return_value = _metadata_search_response(
            blob_entities=blob_entities
        )
        memory = _make_memory(mock_connector)
        results = memory.search(filters={"session_id": "s-1"})
        assert len(results) == 1
        assert results[0].context_id == "m-1"
        assert results[0].score == 1.0
        assert results[0].modality == "text"

    def test_vector_search_returns_results(self, mock_connector):
        descriptors = [
            {
                "session_id": "s-1",
                "context_id": "c-1",
                "user_id": "alice",
                "created_at": "2024-01-01T00:00:00",
                "modality": "text",
                "embedding_model": "test-model",
            }
        ]
        mock_connector.query.return_value = _find_descriptor_response(
            descriptors=descriptors, distances=[0.95]
        )
        memory = _make_memory(mock_connector)
        vec = np.ones(64, dtype=np.float32)
        results = memory.search(query=vec, modality="text")
        assert len(results) == 1
        assert results[0].context_id == "c-1"
        assert results[0].score == pytest.approx(0.95)

    def test_vector_search_uses_absolute_blob_positions(self, mock_connector):
        mock_connector.query.return_value = ([
            {"FindDescriptor": {"status": 0, "blobs_start": 0, "returned": 1,
                                "entities": [{"entry_id": "text-1", "_blob_index": 0}]}},
            {"FindBlob": {"status": 0, "blobs_start": 1, "returned": 1,
                          "entities": [{"entry_id": "text-1", "_blob_index": 1}]}},
        ], [b"descriptor", b"article"])
        memory = _make_memory(mock_connector)
        result, = memory.search(query=np.ones(64, dtype=np.float32), modality="text")
        assert result.content == b"article"

    def test_vector_search_respects_min_score(self, mock_connector):
        descriptors = [
            {
                "session_id": "s-1",
                "context_id": "c-1",
                "user_id": "alice",
                "created_at": "2024-01-01T00:00:00",
            },
            {
                "session_id": "s-1",
                "context_id": "c-2",
                "user_id": "alice",
                "created_at": "2024-01-01T00:00:00",
            },
        ]
        mock_connector.query.return_value = _find_descriptor_response(
            descriptors=descriptors, distances=[0.9, 0.3]
        )
        memory = _make_memory(mock_connector)
        vec = np.ones(64, dtype=np.float32)
        results = memory.search(query=vec, modality="text", min_score=0.5)
        assert len(results) == 1
        assert results[0].context_id == "c-1"

    def test_none_query_with_no_filters_returns_all(self, mock_connector):
        mock_connector.query.return_value = _metadata_search_response()
        memory = _make_memory(mock_connector)
        results = memory.search()
        assert results == []

    def test_string_query_raises_config_error_without_model(self, mock_connector):
        memory = _make_memory(mock_connector)
        with pytest.raises(NexusConfigError, match="No text embedding model"):
            memory.search(query="what did we discuss?")

    def test_db_error_raises_connection_error(self, mock_connector):
        mock_connector.query.side_effect = ConnectionError("timeout")
        memory = _make_memory(mock_connector)
        vec = np.ones(64, dtype=np.float32)
        with pytest.raises(NexusConnectionError, match="search query failed"):
            memory.search(query=vec, modality="text")


# ---------------------------------------------------------------------------
# connect()
# ---------------------------------------------------------------------------


class TestConnect:
    def test_creates_connection_between_contexts(self, mock_connector):
        mock_connector.query.return_value = (
            [
                {"FindEntity": {"status": 0}},
                {"FindEntity": {"status": 0}},
                {"AddConnection": {"status": 0}},
            ],
            [],
        )
        memory = _make_memory(mock_connector)
        ctx1 = _make_ctx(session_id="s-1")
        ctx2 = _make_ctx(session_id="s-2")
        memory.connect(ctx1, ctx2, relationship="follows")
        assert mock_connector.query.call_count == 1

    def test_creates_connection_between_context_ids(self, mock_connector):
        mock_connector.query.return_value = (
            [
                {"FindEntity": {"status": 0}},
                {"FindEntity": {"status": 0}},
                {"AddConnection": {"status": 0}},
            ],
            [],
        )
        memory = _make_memory(mock_connector)
        memory.connect("mem-1", "mem-2", relationship="caused_by")
        assert mock_connector.query.call_count == 1

    def test_empty_relationship_raises(self, mock_connector):
        memory = _make_memory(mock_connector)
        ctx1 = _make_ctx(session_id="s-1")
        ctx2 = _make_ctx(session_id="s-2")
        with pytest.raises(NexusValidationError, match="non-empty"):
            memory.connect(ctx1, ctx2, relationship="")

    def test_whitespace_relationship_raises(self, mock_connector):
        memory = _make_memory(mock_connector)
        ctx1 = _make_ctx(session_id="s-1")
        ctx2 = _make_ctx(session_id="s-2")
        with pytest.raises(NexusValidationError, match="non-empty"):
            memory.connect(ctx1, ctx2, relationship="   ")

    def test_connection_properties_stored(self, mock_connector):
        captured = []

        def capture(cmd, blobs=None):
            captured.extend(cmd)
            return (
                [
                    {"FindEntity": {"status": 0}},
                    {"FindEntity": {"status": 0}},
                    {"AddConnection": {"status": 0}},
                ],
                [],
            )

        mock_connector.query.side_effect = capture
        memory = _make_memory(mock_connector)
        memory.connect(
            "mem-1", "mem-2",
            relationship="references",
            properties={"confidence": 0.9},
        )
        add_conn = next(c for c in captured if "AddConnection" in c)
        props = add_conn["AddConnection"]["properties"]
        assert props["confidence"] == 0.9
        assert "created_at" in props


# ---------------------------------------------------------------------------
# remove()
# ---------------------------------------------------------------------------


def _ok_response(cmd_name: str) -> tuple:
    return ([{cmd_name: {"status": 0, "count": 0}}], [])


def _find_dset_response(names: list[str]) -> tuple:
    entities = [{"class": n} for n in names]
    body = {"status": 0, "returned": len(entities), "indexes": entities}
    return ([{"GetIndexes": body}], [])


class TestRemove:
    def _content_delete_responses(self, dset_names: list[str]):
        """Responses for _delete_content_by_constraints:
        DeleteBlob, DeleteImage, DeleteVideo,
        GetIndexes, DeleteDescriptor × len(dset_names).
        """
        responses = [
            _ok_response("DeleteBlob"),
            _ok_response("DeleteImage"),
            _ok_response("DeleteVideo"),
            _find_dset_response(dset_names),
        ]
        for _ in dset_names:
            responses.append(_ok_response("DeleteDescriptor"))
        return responses

    def _commit_id_delete_responses(self, dset_names: list[str]):
        """Content deletes + DeleteEntity(NexusCommit) for commit_id= alone path."""
        return self._content_delete_responses(dset_names) + [
            _ok_response("DeleteEntity"),  # NexusCommit
        ]

    def _context_delete_responses(self, dset_names: list[str]):
        """Content deletes + DeleteEntity(NexusCommit) + DeleteEntity(NexusContext)."""
        return self._content_delete_responses(dset_names) + [
            _ok_response("DeleteEntity"),  # NexusCommit entities for this context
            _ok_response("DeleteEntity"),  # NexusContext entity
        ]

    def _session_delete_responses(self, dset_names: list[str]):
        """Content deletes + DeleteEntity(NexusCommit) + DeleteEntity(NexusContext)
        + DeleteEntity(NexusSession) for the session_id= alone cascade."""
        return self._content_delete_responses(dset_names) + [
            _ok_response("DeleteEntity"),  # NexusCommit entities for this session
            _ok_response("DeleteEntity"),  # NexusContext entities for this session
            _ok_response("DeleteEntity"),  # NexusSession entity
        ]

    # -- commit_id= --

    def test_remove_by_commit_id(self, mock_connector):
        mock_connector.query.side_effect = self._commit_id_delete_responses([])
        memory = _make_memory(mock_connector)
        memory.remove(commit_id="cid-123")
        # 3 content deletes + GetIndexes + DeleteNexusCommit = 5 calls
        assert mock_connector.query.call_count == 5

    # -- context_id= alone triggers DeleteEntity for commits then context --

    def test_remove_by_context_id_alone_deletes_entity(self, mock_connector):
        mock_connector.query.side_effect = self._context_delete_responses([])
        memory = _make_memory(mock_connector)
        memory.remove(context_id="ctx-xyz")
        # 3 content + GetIndexes + DeleteNexusCommit + DeleteNexusContext = 6
        assert mock_connector.query.call_count == 6

    def test_remove_by_context_id_with_dsets(self, mock_connector):
        dsets = ["nexus_text__m", "nexus_image__m"]
        mock_connector.query.side_effect = self._context_delete_responses(dsets)
        memory = _make_memory(mock_connector)
        memory.remove(context_id="ctx-abc")
        # 3 content + GetIndexes + 2 desc deletes + DeleteNexusCommit + DeleteNexusContext = 8
        assert mock_connector.query.call_count == 8

    def test_remove_context_id_combined_skips_entity_delete(self, mock_connector):
        """context_id + session_id combined: content only, no DeleteEntity."""
        mock_connector.query.side_effect = self._content_delete_responses([])
        memory = _make_memory(mock_connector)
        memory.remove(context_id="ctx-1", session_id="sid-1")
        assert mock_connector.query.call_count == 4

    # -- session_id= --

    def test_remove_by_session_id_alone_cascades_entities(self, mock_connector):
        """session_id alone: content + DeleteEntity(Commit, Context, Session)."""
        mock_connector.query.side_effect = self._session_delete_responses([])
        memory = _make_memory(mock_connector)
        memory.remove(session_id="sid-abc")
        # 3 content deletes + GetIndexes + 3 DeleteEntity = 7 calls
        assert mock_connector.query.call_count == 7

    def test_remove_by_session_id_combined_skips_entity_delete(self, mock_connector):
        """session_id + context_id combined: content only, no cascade."""
        mock_connector.query.side_effect = self._content_delete_responses([])
        memory = _make_memory(mock_connector)
        memory.remove(session_id="sid-1", context_id="ctx-1")
        assert mock_connector.query.call_count == 4

    # -- before= / since= --

    def test_remove_before_timestamp(self, mock_connector):
        from datetime import timezone
        mock_connector.query.side_effect = self._content_delete_responses([])
        memory = _make_memory(mock_connector)
        memory.remove(before=datetime(2025, 1, 1, tzinfo=timezone.utc))
        assert mock_connector.query.call_count == 4

    def test_remove_since_timestamp(self, mock_connector):
        from datetime import timezone
        mock_connector.query.side_effect = self._content_delete_responses([])
        memory = _make_memory(mock_connector)
        memory.remove(since=datetime(2025, 1, 1, tzinfo=timezone.utc))
        assert mock_connector.query.call_count == 4

    # -- results= --

    def test_remove_by_results(self, mock_connector):
        from aperture_nexus.memory import SearchResult
        mock_connector.query.side_effect = self._content_delete_responses([])
        memory = _make_memory(mock_connector)
        result = SearchResult(
            score=0.9, modality="text", session_id="s", context_id="c",
            user_id="u", created_at=datetime.utcnow(),
        )
        result._entry_id = "eid-1"
        memory.remove(results=[result])
        assert mock_connector.query.call_count == 4

    def test_remove_results_deduplicates_entry_ids(self, mock_connector):
        from aperture_nexus.memory import SearchResult
        mock_connector.query.side_effect = self._content_delete_responses([]) * 2
        memory = _make_memory(mock_connector)
        r1 = SearchResult(score=0.9, modality="text", session_id="s",
                          context_id="c", user_id="u", created_at=datetime.utcnow())
        r1._entry_id = "eid-1"
        r2 = SearchResult(score=0.8, modality="text", session_id="s",
                          context_id="c", user_id="u", created_at=datetime.utcnow())
        r2._entry_id = "eid-1"   # same entry_id — should only delete once
        memory.remove(results=[r1, r2])
        assert mock_connector.query.call_count == 4  # one round only

    def test_remove_empty_results_is_noop(self, mock_connector):
        memory = _make_memory(mock_connector)
        memory.remove(results=[])   # should not raise or call DB
        assert mock_connector.query.call_count == 0

    # -- validation --

    def test_no_filter_raises(self, mock_connector):
        memory = _make_memory(mock_connector)
        with pytest.raises(NexusValidationError, match="At least one filter"):
            memory.remove()

    def test_results_combined_with_filter_raises(self, mock_connector):
        from aperture_nexus.memory import SearchResult
        memory = _make_memory(mock_connector)
        r = SearchResult(score=1.0, modality="text", session_id="s",
                         context_id="c", user_id="u", created_at=datetime.utcnow())
        with pytest.raises(NexusValidationError, match="cannot be combined"):
            memory.remove(results=[r], session_id="sid")

    def test_before_and_since_combined_raises(self, mock_connector):
        from datetime import timezone
        memory = _make_memory(mock_connector)
        ts = datetime(2025, 1, 1, tzinfo=timezone.utc)
        with pytest.raises(NexusValidationError, match="cannot be combined"):
            memory.remove(before=ts, since=ts)

    def test_naive_before_datetime_raises(self, mock_connector):
        memory = _make_memory(mock_connector)
        with pytest.raises(NexusValidationError, match="timezone-aware"):
            memory.remove(before=datetime(2025, 1, 1))  # no tzinfo

    def test_empty_commit_id_raises(self, mock_connector):
        memory = _make_memory(mock_connector)
        with pytest.raises(NexusValidationError, match="non-empty"):
            memory.remove(commit_id="")

    def test_storage_error_propagated(self, mock_connector):
        mock_connector.query.return_value = QueryResults([
            {"DeleteBlob": {"status": -1, "info": "gone"}},
        ], {"version": 3, "status": 422, "outcome": "rejected",
            "code": "invalid_command"}), []
        memory = _make_memory(mock_connector)
        with pytest.raises(NexusStorageError, match="gone"):
            memory.remove(commit_id="cid-x")


# ---------------------------------------------------------------------------
# retrieve()
# ---------------------------------------------------------------------------


def _find_blob_response(entities: list, blobs: list) -> tuple:
    """Mock FindBlob response with blobs_start=0."""
    body = {
        "status": 0,
        "returned": len(entities),
        "blobs_start": 0,
        "entities": entities,
    }
    return ([{"FindBlob": body}], blobs)


def _find_image_response(entities: list, blobs: list) -> tuple:
    """Mock FindImage response with blobs_start=0."""
    body = {
        "status": 0,
        "returned": len(entities),
        "blobs_start": 0,
        "entities": entities,
    }
    return ([{"FindImage": body}], blobs)


def _find_video_response(entities: list, blobs: list) -> tuple:
    """Mock FindVideo response with blobs_start=0."""
    body = {
        "status": 0,
        "returned": len(entities),
        "blobs_start": 0,
        "entities": entities,
    }
    return ([{"FindVideo": body}], blobs)


def _empty_find_response(cmd_name: str) -> tuple:
    """Mock empty FindBlob/FindImage/FindVideo response."""
    body = {"status": 0, "returned": 0, "blobs_start": 0, "entities": []}
    return ([{cmd_name: body}], [])


class TestRetrieve:
    def test_empty_context_id_raises(self, mock_connector):
        memory = _make_memory(mock_connector)
        with pytest.raises(NexusValidationError, match="non-empty"):
            memory.retrieve("")

    def test_whitespace_context_id_raises(self, mock_connector):
        memory = _make_memory(mock_connector)
        with pytest.raises(NexusValidationError, match="non-empty"):
            memory.retrieve("   ")

    def test_retrieves_text_entry(self, mock_connector):
        text_bytes = b"hello world"
        entities = [{
            "_blob_index": 0,
            "_uniqueid": "1.2.3",
            "context_id": "ctx-1",
            "session_id": "sess-1",
            "document_type": "text",
            "created_at": "2024-01-01T00:00:00",
        }]
        mock_connector.query.side_effect = [
            _find_blob_response(entities, [text_bytes]),
            _empty_find_response("FindImage"),
            _empty_find_response("FindVideo"),
        ]
        memory = _make_memory(mock_connector)
        entries = memory.retrieve("ctx-1")
        assert len(entries) == 1
        assert entries[0].modality == "text"
        assert entries[0].text == "hello world"
        assert entries[0].data is None
        assert entries[0].session_id == "sess-1"

    def test_retrieves_blob_entry(self, mock_connector):
        blob_bytes = b"%PDF-1.4 fake"
        entities = [{
            "_blob_index": 0,
            "_uniqueid": "1.2.4",
            "context_id": "ctx-2",
            "session_id": "sess-2",
            "document_type": "pdf",
            "created_at": "2024-01-01T00:00:00",
        }]
        mock_connector.query.side_effect = [
            _find_blob_response(entities, [blob_bytes]),
            _empty_find_response("FindImage"),
            _empty_find_response("FindVideo"),
        ]
        memory = _make_memory(mock_connector)
        entries = memory.retrieve("ctx-2")
        assert len(entries) == 1
        assert entries[0].modality == "blob"
        assert entries[0].data == blob_bytes
        assert entries[0].document_type == "pdf"
        assert entries[0].text is None

    def test_does_not_assign_an_unidentified_file_to_a_record(self, mock_connector):
        mock_connector.query.return_value = _find_blob_response([{}], [b"unidentified"])
        with pytest.raises(NexusStorageError, match="identify the file"):
            _make_memory(mock_connector).retrieve("ctx-2")

    def test_retrieves_image_entry(self, mock_connector):
        img_bytes = b"\x89PNG\r\n"
        entities = [{
            "_blob_index": 0,
            "_uniqueid": "2.1.0",
            "context_id": "ctx-3",
            "session_id": "sess-3",
            "created_at": "2024-01-01T00:00:00",
        }]
        mock_connector.query.side_effect = [
            _empty_find_response("FindBlob"),
            _find_image_response(entities, [img_bytes]),
            _empty_find_response("FindVideo"),
        ]
        memory = _make_memory(mock_connector)
        entries = memory.retrieve("ctx-3")
        assert len(entries) == 1
        assert entries[0].modality == "image"
        assert entries[0].data == img_bytes
        assert entries[0].text is None

    def test_retrieves_video_entry(self, mock_connector):
        vid_bytes = b"\x00\x00\x00 ftyp"
        entities = [{
            "_blob_index": 0,
            "_uniqueid": "5.1.0",
            "context_id": "ctx-4",
            "session_id": "sess-4",
            "created_at": "2024-01-01T00:00:00",
        }]
        mock_connector.query.side_effect = [
            _empty_find_response("FindBlob"),
            _empty_find_response("FindImage"),
            _find_video_response(entities, [vid_bytes]),
        ]
        memory = _make_memory(mock_connector)
        entries = memory.retrieve("ctx-4")
        assert len(entries) == 1
        assert entries[0].modality == "video"
        assert entries[0].data == vid_bytes

    def test_retrieves_mixed_modalities(self, mock_connector):
        txt_ent = [{
            "_blob_index": 0,
            "_uniqueid": "1.2.5",
            "context_id": "ctx-5",
            "session_id": "sess-5",
            "document_type": "text",
            "created_at": "2024-01-01T00:00:00",
        }]
        img_ent = [{
            "_blob_index": 0,
            "_uniqueid": "2.2.0",
            "context_id": "ctx-5",
            "session_id": "sess-5",
            "created_at": "2024-01-01T00:00:00",
        }]
        mock_connector.query.side_effect = [
            _find_blob_response(txt_ent, [b"mixed text"]),
            _find_image_response(img_ent, [b"\x89PNG"]),
            _empty_find_response("FindVideo"),
        ]
        memory = _make_memory(mock_connector)
        entries = memory.retrieve("ctx-5")
        assert len(entries) == 2
        modalities = {e.modality for e in entries}
        assert modalities == {"text", "image"}

    def test_empty_context_returns_empty_list(self, mock_connector):
        mock_connector.query.side_effect = [
            _empty_find_response("FindBlob"),
            _empty_find_response("FindImage"),
            _empty_find_response("FindVideo"),
        ]
        memory = _make_memory(mock_connector)
        entries = memory.retrieve("ctx-empty")
        assert entries == []

    def test_db_error_raises_connection_error(self, mock_connector):
        mock_connector.query.side_effect = ConnectionError("timeout")
        memory = _make_memory(mock_connector)
        with pytest.raises(NexusConnectionError, match="blob retrieval failed"):
            memory.retrieve("ctx-boom")


# ---------------------------------------------------------------------------
# pending_commits() / failed_commits()
# ---------------------------------------------------------------------------


class TestTaskMonitoring:
    @pytest.mark.asyncio
    async def test_pending_commits_includes_in_flight(self, mock_connector):
        # Use a future that never resolves to keep task pending
        mock_connector.query.side_effect = NexusStorageError("oops")
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        info.log(blob=b"x", document_type="bin")
        task = await memory.async_process_and_commit(ctx, info)
        # Before task resolves, check pending (task may be pending or processing)
        in_flight = memory.pending_commits()
        # It might already have failed — test the union case
        all_tracked = memory.pending_commits() + memory.failed_commits()
        assert task in all_tracked

    @pytest.mark.asyncio
    async def test_failed_commits_after_error(self, mock_connector):
        mock_connector.query.side_effect = NexusStorageError("db error")
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        info.log(blob=b"x", document_type="bin")
        task = await memory.async_process_and_commit(ctx, info)
        await task.wait()
        assert task in memory.failed_commits()
        assert task not in memory.pending_commits()


# ---------------------------------------------------------------------------
# stats()
# ---------------------------------------------------------------------------


class TestStats:
    def test_raises_not_implemented(self, mock_connector):
        memory = _make_memory(mock_connector)
        with pytest.raises(NexusConfigError, match="not yet implemented"):
            memory.stats()


# ---------------------------------------------------------------------------
# _resolve_session_id()
# ---------------------------------------------------------------------------


class TestResolveSessionId:
    def test_uses_session_id_when_set(self, mock_connector):
        memory = _make_memory(mock_connector)
        ctx = _make_ctx(session_id="explicit-sid")
        assert memory._resolve_session_id(ctx) == "explicit-sid"

    def test_derives_from_session_name_when_no_session_id(
        self, mock_connector
    ):
        memory = _make_memory(mock_connector)
        ctx = _make_ctx(session_id=None, session_name="support-001")
        sid = memory._resolve_session_id(ctx)
        assert isinstance(sid, str) and len(sid) == 32

    def test_derived_id_is_deterministic(self, mock_connector):
        memory = _make_memory(mock_connector)
        ctx1 = _make_ctx(session_id=None, session_name="same-name")
        ctx2 = _make_ctx(session_id=None, session_name="same-name")
        assert memory._resolve_session_id(ctx1) == memory._resolve_session_id(ctx2)

    def test_different_names_give_different_ids(self, mock_connector):
        memory = _make_memory(mock_connector)
        ctx1 = _make_ctx(session_id=None, session_name="name-a")
        ctx2 = _make_ctx(session_id=None, session_name="name-b")
        assert memory._resolve_session_id(ctx1) != memory._resolve_session_id(ctx2)


# ---------------------------------------------------------------------------
# _build_constraints()
# ---------------------------------------------------------------------------


class TestBuildConstraints:
    def test_known_keys_included(self):
        result = Memory._build_constraints({"session_id": "s-1", "user_id": "alice"})
        assert result == ['all', ['$session_id', '==', 's-1'], ['$user_id', '==', 'alice']]

    def test_session_name_allowed(self):
        result = Memory._build_constraints({"session_name": "my-session"})
        assert result == ['$session_name', '==', 'my-session']

    def test_context_id_allowed(self):
        result = Memory._build_constraints({"context_id": "ctx-abc"})
        assert result == ['$context_id', '==', 'ctx-abc']

    def test_all_allowed_keys(self):
        filters = {
            "session_id": "s-1",
            "session_name": "my-session",
            "context_id": "ctx-1",
            "commit_id": "cid-1",
            "user_id": "alice",
            "organization": "AcmeCorp",
            "department": "support",
            "purpose": "triage",
        }
        result = Memory._build_constraints(filters)
        assert result[0] == "all"
        assert {predicate[0][1:] for predicate in result[1:]} == set(filters)

    def test_unknown_key_raises(self):
        from aperture_nexus.exceptions import NexusValidationError
        with pytest.raises(NexusValidationError, match="Unknown filter key"):
            Memory._build_constraints({"session_id": "s-1", "session_name_typo": "x"})

    def test_unknown_key_error_names_the_bad_key(self):
        from aperture_nexus.exceptions import NexusValidationError
        with pytest.raises(NexusValidationError, match="session_name_typo"):
            Memory._build_constraints({"session_name_typo": "x"})

    def test_empty_filters_returns_empty(self):
        assert Memory._build_constraints({}) == []


# ---------------------------------------------------------------------------
# _ensure_descriptor_set()
# ---------------------------------------------------------------------------


class TestEnsureDescriptorSet:
    def test_creates_when_absent(self, mock_connector):
        mock_connector.query.side_effect = [
            _find_descriptor_set_response(count=0),
            _ok_response("CreateIndex"),            # vector index on new dset
            *_ok_descriptor_property_indexes(),     # scope-property indexes
        ]
        memory = _make_memory(mock_connector)
        vec = np.ones(128, dtype=np.float32)
        memory._ensure_descriptor_set("nexus_text__mymodel", vec, "text", "mymodel", "CS", "ACORN")
        assert mock_connector.query.call_count == 2 + _DESCRIPTOR_PROP_INDEX_COUNT

    def test_skips_when_exists(self, mock_connector):
        mock_connector.query.side_effect = [
            _find_descriptor_set_response(count=1),
            *_ok_descriptor_property_indexes(),     # backfill on existing dset
        ]
        memory = _make_memory(mock_connector)
        vec = np.ones(128, dtype=np.float32)
        memory._ensure_descriptor_set("nexus_text__mymodel", vec, "text", "mymodel", "CS", "ACORN")
        assert mock_connector.query.call_count == 1 + _DESCRIPTOR_PROP_INDEX_COUNT

    def test_find_error_raises_storage_error(self, mock_connector):
        mock_connector.query.side_effect = [
            (QueryResults([], {"version": 3, "status": 500, "outcome": "rejected",
                               "code": "internal_error"}), []),
        ]
        memory = _make_memory(mock_connector)
        vec = np.ones(128, dtype=np.float32)
        with pytest.raises(NexusStorageError):
            memory._ensure_descriptor_set("nexus_text__mymodel", vec,
                                          "text", "mymodel", "CS", "ACORN")

    def test_infers_dimensions_from_embedding(self, mock_connector):
        captured = []

        def side_effect(cmd, blobs=None):
            if mock_connector.query.call_count == 1:
                return _find_descriptor_set_response(count=0)
            captured.extend(cmd)
            return _ok_response("CreateIndex")

        mock_connector.query.side_effect = side_effect
        memory = _make_memory(mock_connector)
        vec = np.ones(256, dtype=np.float32)
        memory._ensure_descriptor_set("nexus_text__mymodel", vec, "text", "mymodel", "CS", "ACORN")
        add_cmd = next(c for c in captured if "CreateIndex" in c)
        assert add_cmd["CreateIndex"]["params"]["dimensions"] == 256


# ---------------------------------------------------------------------------
# SearchResult
# ---------------------------------------------------------------------------


class TestSearchResult:
    def test_construction(self):
        sr = SearchResult(
            score=0.95,
            modality="text",
            session_id="s-1",
            context_id="c-1",
            user_id="alice",
            created_at=datetime(2024, 1, 1),
        )
        assert sr.score == 0.95
        assert sr.text is None
        assert sr.metadata == {}


# ---------------------------------------------------------------------------
# authenticate()
# ---------------------------------------------------------------------------


class TestAuthenticate:
    def test_valid_credentials_return_principal(self, mock_connector):
        api_key = "test-key-12345"
        record = {
            "user_id": "alice",
            "user_name": "Alice Chen",
            "department": "support",
            "organization": "AcmeCorp",
            "api_key_hash": _hash_key(api_key),
        }
        mock_connector.query.return_value = _find_response(
            count=1, entities=[record]
        )
        memory = Memory(db_client=mock_connector)
        principal = memory.authenticate("alice", api_key)
        assert isinstance(principal, Principal)
        assert principal.user_id == "alice"
        assert principal.user_name == "Alice Chen"
        assert principal.department == "support"
        assert principal.organization == "AcmeCorp"

    def test_wrong_api_key_raises(self, mock_connector):
        record = {
            "user_id": "alice",
            "api_key_hash": _hash_key("correct-key"),
        }
        mock_connector.query.return_value = _find_response(
            count=1, entities=[record]
        )
        memory = Memory(db_client=mock_connector)
        with pytest.raises(NexusPermissionError, match="Invalid credentials"):
            memory.authenticate("alice", "wrong-key")

    def test_unknown_user_raises(self, mock_connector):
        mock_connector.query.return_value = _find_response(
            count=0, entities=[]
        )
        memory = Memory(db_client=mock_connector)
        with pytest.raises(NexusPermissionError, match="does not exist"):
            memory.authenticate("ghost", "any-key")

    def test_db_error_raises_connection_error(self, mock_connector):
        mock_connector.query.side_effect = ConnectionError("timeout")
        memory = Memory(db_client=mock_connector)
        with pytest.raises(NexusConnectionError, match="query failed"):
            memory.authenticate("alice", "key")

    def test_empty_user_id_raises(self, mock_connector):
        memory = Memory(db_client=mock_connector)
        with pytest.raises(NexusValidationError):
            memory.authenticate("", "key")

    def test_empty_api_key_raises(self, mock_connector):
        memory = Memory(db_client=mock_connector)
        with pytest.raises(NexusValidationError):
            memory.authenticate("alice", "")


# ---------------------------------------------------------------------------
# Bug fixes — URL handling, atomic descriptor write, metadata search
# ---------------------------------------------------------------------------


class TestToImageBytesUrlHandling:
    """_to_image_bytes must download URLs before attempting file open."""

    def test_http_url_is_downloaded_not_opened_as_file(self):
        from unittest.mock import patch, MagicMock
        from aperture_nexus.memory import _to_image_bytes

        mock_resp = MagicMock()
        mock_resp.content = b"imagebytes"
        mock_resp.raise_for_status = MagicMock()

        with patch("requests.get", return_value=mock_resp) as mock_get:
            result = _to_image_bytes("http://example.com/image.jpg")

        mock_get.assert_called_once_with("http://example.com/image.jpg", timeout=30)
        assert result == b"imagebytes"

    def test_https_url_is_downloaded(self):
        from unittest.mock import patch, MagicMock
        from aperture_nexus.memory import _to_image_bytes

        mock_resp = MagicMock()
        mock_resp.content = b"securebytes"
        mock_resp.raise_for_status = MagicMock()

        with patch("requests.get", return_value=mock_resp):
            result = _to_image_bytes("https://example.com/img.png")

        assert result == b"securebytes"

    def test_file_path_string_opened_as_file(self, tmp_path):
        from aperture_nexus.memory import _to_image_bytes

        img_file = tmp_path / "img.bin"
        img_file.write_bytes(b"filebytes")
        result = _to_image_bytes(str(img_file))
        assert result == b"filebytes"


class TestAtomicDescriptorWrite:
    """_write_entry must write content + Descriptor + Connection atomically."""

    def test_text_entry_with_embedding_is_atomic(self, mock_connector):
        """Text entry with embedding: [AddBlob+AddDescriptor+AddConnection] in one call."""
        captured = []

        mock_connector.query.side_effect = _capture_writes(captured)
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        vec = np.ones(64, dtype=np.float32)
        info.log(text="hello", embedding=vec, embedding_model="test-model")
        memory.commit(ctx, info)

        atomic = next(
            cmd for cmd in captured
            if any("AddBlob" in c for c in cmd)
        )
        cmd_names = [list(c.keys())[0] for c in atomic]
        # Prefix has 2×FindEntity for commit+context; content, descriptor, and all
        # connections are in the same call — still atomic.
        assert "AddBlob" in cmd_names
        assert "AddDescriptor" in cmd_names
        assert cmd_names.count("AddConnection") == 3  # nexus_descriptor_entry + 2 graph links

    def test_image_entry_with_embedding_is_atomic(self, mock_connector):
        """Image entry with embedding: all in one client.query() call."""
        import io as _io
        import PIL.Image as PILImage

        captured = []

        mock_connector.query.side_effect = _capture_writes(captured)
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        vec = np.ones(64, dtype=np.float32)
        buf = _io.BytesIO()
        PILImage.new("RGB", (4, 4)).save(buf, format="PNG")
        info.log(image=buf.getvalue(), embedding=vec, embedding_model="clip")
        memory.commit(ctx, info)

        atomic = next(
            cmd for cmd in captured
            if any("AddImage" in c for c in cmd)
        )
        cmd_names = [list(c.keys())[0] for c in atomic]
        assert "AddImage" in cmd_names
        assert "AddDescriptor" in cmd_names
        assert cmd_names.count("AddConnection") == 3

    def test_connection_uses_nexus_descriptor_class(self, mock_connector):
        """The nexus_descriptor_entry AddConnection in the atomic write has correct refs."""
        captured = []

        mock_connector.query.side_effect = _capture_writes(captured)
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        vec = np.ones(64, dtype=np.float32)
        info.log(text="linked", embedding=vec, embedding_model="m")
        memory.commit(ctx, info)

        atomic = next(
            cmd for cmd in captured
            if any("AddBlob" in c for c in cmd)
        )
        # nexus_descriptor_entry connection links Descriptor (_ref=4) → Blob (_ref=3)
        conn = next(
            c["AddConnection"] for c in atomic
            if "AddConnection" in c and c["AddConnection"].get("class") == "nexus_descriptor_entry"
        )
        assert conn["class"] == "nexus_descriptor_entry"
        assert conn["src"] == 4   # Descriptor _ref
        assert conn["dst"] == 3   # Blob _ref

    def test_text_entry_without_embedding_is_single_blob(self, mock_connector):
        """Text entry without embedding: AddBlob is present with no AddDescriptor."""
        captured = []

        mock_connector.query.side_effect = _capture_writes(captured)
        memory = _make_memory(mock_connector)
        ctx = _make_ctx()
        info = _make_info(ctx)
        info.log(text="no embedding")
        memory.commit(ctx, info)

        blob_call = next(
            cmd for cmd in captured
            if any("AddBlob" in c for c in cmd)
        )
        cmd_names = [list(c.keys())[0] for c in blob_call]
        assert "AddBlob" in cmd_names
        assert "AddDescriptor" not in cmd_names

    def test_org_and_dept_written_to_content_entity(self, mock_connector):
        """organization and department from the principal land on content entities."""
        captured = []

        mock_connector.query.side_effect = _capture_writes(captured)
        memory = _make_memory(mock_connector)
        from aperture_nexus.auth import Principal
        principal = Principal(
            user_id="alice", user_name="Test User",
            organization="AcmeCorp", department="support",
        )
        ctx = _make_ctx(principal=principal)
        info = _make_info(ctx)
        info.log(text="orgtest")
        memory.commit(ctx, info)

        blob_call = next(
            cmd for cmd in captured
            if any("AddBlob" in c for c in cmd)
        )
        blob_cmd = next(c for c in blob_call if "AddBlob" in c)
        props = blob_cmd["AddBlob"]["properties"]
        assert props["organization"] == "AcmeCorp"
        assert props["department"] == "support"

    def test_session_name_and_purpose_written_to_content_entity(
        self, mock_connector,
    ):
        """session_name and purpose from Context land on content entities.

        These are the filter keys api-reference lists for
        memory.search(); if they aren't stamped on the entity, filters
        return zero results silently.
        """
        captured = []

        mock_connector.query.side_effect = _capture_writes(captured)
        memory = _make_memory(mock_connector)
        ctx = _make_ctx(session_name="my-session")
        ctx.purpose = "help debug a rate-limiter"
        info = _make_info(ctx)
        info.log(text="hi")
        memory.commit(ctx, info)

        blob_call = next(
            cmd for cmd in captured
            if any("AddBlob" in c for c in cmd)
        )
        blob_cmd = next(c for c in blob_call if "AddBlob" in c)
        props = blob_cmd["AddBlob"]["properties"]
        assert props["session_name"] == "my-session"
        assert props["purpose"] == "help debug a rate-limiter"

    def test_context_fields_written_to_descriptor(self, mock_connector):
        """session_name, purpose, organization, department land on descriptors.

        Semantic search filters run against FindDescriptor constraints,
        so descriptors must carry the same Context fields as content
        entities. Without this, filters={"purpose": ...} in a semantic
        search returns zero even though the memory exists.
        """
        captured = []

        mock_connector.query.side_effect = _capture_writes(captured)
        memory = _make_memory(mock_connector)
        from aperture_nexus.auth import Principal
        principal = Principal(
            user_id="alice", user_name="Test User",
            organization="AcmeCorp", department="support",
        )
        ctx = _make_ctx(principal=principal, session_name="rl-design")
        ctx.purpose = "Architect a per-user rate limiter"
        info = _make_info(ctx)
        vec = np.ones(64, dtype=np.float32)
        info.log(text="chose token bucket", embedding=vec, embedding_model="m")
        memory.commit(ctx, info)

        atomic = next(
            cmd for cmd in captured
            if any("AddDescriptor" in c for c in cmd)
        )
        desc_cmd = next(c for c in atomic if "AddDescriptor" in c)
        props = desc_cmd["AddDescriptor"]["properties"]
        assert props["session_name"] == "rl-design"
        assert props["purpose"] == "Architect a per-user rate limiter"
        assert props["organization"] == "AcmeCorp"
        assert props["department"] == "support"


class TestMetadataSearchContentEntities:
    """_search_by_metadata searches Blob/Image/Video, not NexusContext."""

    def test_blob_results_have_text_modality(self, mock_connector):
        blob_entities = [{
            "context_id": "c-1",
            "session_id": "s-1",
            "user_id": "alice",
            "created_at": "2024-01-01T00:00:00",
            "document_type": "text",
        }]
        mock_connector.query.return_value = _metadata_search_response(
            blob_entities=blob_entities
        )
        memory = _make_memory(mock_connector)
        results = memory.search(filters={"session_id": "s-1"})
        assert len(results) == 1
        assert results[0].modality == "text"
        assert results[0].context_id == "c-1"

    def test_image_results_have_image_modality(self, mock_connector):
        image_entities = [{
            "context_id": "c-2",
            "session_id": "s-2",
            "user_id": "bob",
            "created_at": "2024-01-01T00:00:00",
        }]
        mock_connector.query.return_value = _metadata_search_response(
            image_entities=image_entities
        )
        memory = _make_memory(mock_connector)
        results = memory.search(filters={"session_id": "s-2"})
        assert len(results) == 1
        assert results[0].modality == "image"
        assert results[0].context_id == "c-2"

    def test_video_results_have_video_modality(self, mock_connector):
        video_entities = [{
            "context_id": "c-3",
            "session_id": "s-3",
            "user_id": "carol",
            "created_at": "2024-01-01T00:00:00",
        }]
        mock_connector.query.return_value = _metadata_search_response(
            video_entities=video_entities
        )
        memory = _make_memory(mock_connector)
        results = memory.search(filters={"session_id": "s-3"})
        assert len(results) == 1
        assert results[0].modality == "video"

    def test_combines_results_from_all_entity_types(self, mock_connector):
        mock_connector.query.return_value = _metadata_search_response(
            blob_entities=[{
                "context_id": "c-b", "session_id": "s", "user_id": "u",
                "created_at": "2024-01-01T00:00:00", "document_type": "text",
            }],
            image_entities=[{
                "context_id": "c-i", "session_id": "s", "user_id": "u",
                "created_at": "2024-01-01T00:00:00",
            }],
            video_entities=[{
                "context_id": "c-v", "session_id": "s", "user_id": "u",
                "created_at": "2024-01-01T00:00:00",
            }],
        )
        memory = _make_memory(mock_connector)
        results = memory.search(filters={"session_id": "s"})
        assert len(results) == 3
        modalities = {r.modality for r in results}
        assert modalities == {"text", "image", "video"}

    def test_uses_single_multi_command_query(self, mock_connector):
        """All three Find queries are batched in a single db.query() call."""
        mock_connector.query.return_value = _metadata_search_response()
        memory = _make_memory(mock_connector)
        memory.search(filters={"session_id": "s-x"})
        assert mock_connector.query.call_count == 1
        cmd = mock_connector.query.call_args.args[0]
        cmd_names = [list(c.keys())[0] for c in cmd]
        assert cmd_names == ["FindBlob", "FindImage", "FindVideo"]

    def test_text_preview_used_as_text_field(self, mock_connector):
        blob_entities = [{
            "context_id": "c-1",
            "session_id": "s-1",
            "user_id": "alice",
            "created_at": "2024-01-01T00:00:00",
            "document_type": "text",
            "text_preview": "short text",
        }]
        mock_connector.query.return_value = _metadata_search_response(
            blob_entities=blob_entities
        )
        memory = _make_memory(mock_connector)
        results = memory.search(filters={"session_id": "s-1"})
        assert results[0].text == "short text"


class TestModalityPriority:
    """_generate_missing_embeddings: image > video > text."""

    def test_image_takes_priority_over_text(self, mock_connector):
        """When an entry has both text and image, image embedding is generated."""
        from unittest.mock import patch, MagicMock

        captured_modality = []

        def fake_embed_image(img):
            captured_modality.append("image")
            return np.ones(512, dtype=np.float32)

        def fake_embed_text(texts):
            captured_modality.append("text")
            return [np.ones(512, dtype=np.float32)]

        # Entry has both text and image: two atomic writes (text blob + image blob),
        # each with its own descriptor in the atomic batch.
        mock_connector.query.side_effect = [
            _ok_response("AddEntity"),                # session
            _ok_response("AddEntity"),                # context
            _ok_conn_response(),                      # session_context + user_context
            _ok_commit_response(),                    # ensure_commit
            _find_descriptor_set_response(count=1),  # _ensure_descriptor_sets (image dset)
            *_ok_descriptor_property_indexes(),      # scope-property indexes
            _ok_atomic_write_response("AddBlob"),     # text blob + descriptor
            _ok_atomic_write_response("AddImage"),    # image + descriptor
        ]
        memory = _make_memory(mock_connector)
        memory._cfg.models.image_embedding = "ViT-B/16"
        memory._cfg.models.text_embedding = "ViT-B/16"

        import io as _io
        import PIL.Image as PILImage
        buf = _io.BytesIO()
        PILImage.new("RGB", (4, 4)).save(buf, format="PNG")
        image_bytes = buf.getvalue()

        ctx = _make_ctx()
        info = _make_info(ctx)
        info.log(text="also has text", image=image_bytes)

        mock_embedder = MagicMock()
        mock_embedder.embed_image.side_effect = fake_embed_image
        mock_embedder.embed_text.side_effect = fake_embed_text

        with patch("aperture_nexus._embeddings.is_clip_model", return_value=True), \
                patch("aperture_nexus._embeddings.get_clip_embedder", return_value=mock_embedder):
            memory.process_and_commit(ctx, info)

        # image embedding was generated; text embedder was never called
        assert captured_modality == ["image"]


# ---------------------------------------------------------------------------
# process_and_commit() — context graph node embedding
# ---------------------------------------------------------------------------


class TestContextEmbedding:
    """process_and_commit() embeds ctx.purpose into nexus_context dset."""

    def _make_clip_embedder(self, dim: int = 512):
        mock = MagicMock()
        mock.embed_text.return_value = [np.ones(dim, dtype=np.float32)]
        return mock

    def test_writes_context_embedding_when_purpose_set(self, mock_connector):
        """process_and_commit calls _write_context_embedding for ctx with purpose."""
        vec = np.ones(512, dtype=np.float32)
        mock_embedder = self._make_clip_embedder()

        # commit() side effects (precomputed embedding, no model needed)
        mock_connector.query.side_effect = [
            _ok_response("AddEntity"),               # ensure_session
            _ok_response("AddEntity"),               # ensure_context
            _ok_conn_response(),                     # session_context + user_context
            _ok_commit_response(),                   # ensure_commit
            _find_descriptor_set_response(count=1),  # _ensure_descriptor_sets
            *_ok_descriptor_property_indexes(),      # scope-property indexes (main dset)
            _ok_atomic_write_response("AddBlob"),    # text blob+descriptor
            # _write_context_embedding:
            _find_descriptor_set_response(count=1),  # context dset exists
            *_ok_descriptor_property_indexes(),      # scope-property indexes (context dset)
            _ok_response("AddDescriptor"),           # context descriptor
        ]
        memory = _make_memory(mock_connector)
        memory._cfg.models.text_embedding = "ViT-B/16"

        ctx = _make_ctx(session_id="s-ctx-emb")
        ctx.purpose = "Customer reporting missing order"  # type: ignore[attr-defined]
        info = _make_info(ctx)
        info.log(text="hello", embedding=vec, embedding_model="ViT-B/16")

        with patch("aperture_nexus._embeddings.is_clip_model", return_value=True), \
            patch("aperture_nexus._embeddings.get_clip_embedder",
                  return_value=mock_embedder):
            mid = memory.process_and_commit(ctx, info)

        assert isinstance(mid, str)
        mock_embedder.embed_text.assert_called_once_with(
            ["Customer reporting missing order"]
        )
        # commit: 6 + 10 prop-idx on content dset. context-embedding:
        # 2 + 10 prop-idx on context dset (different dset name → not cached).
        assert mock_connector.query.call_count == 8 + 2 * _DESCRIPTOR_PROP_INDEX_COUNT

    def test_skips_context_embedding_when_no_purpose(self, mock_connector):
        """No context embedding is written when ctx.purpose is not set."""
        vec = np.ones(128, dtype=np.float32)
        mock_embedder = self._make_clip_embedder(128)

        mock_connector.query.side_effect = [
            _ok_response("AddEntity"),               # ensure_session
            _ok_response("AddEntity"),               # ensure_context
            _ok_conn_response(),                     # session_context + user_context
            _ok_commit_response(),                   # ensure_commit
            _find_descriptor_set_response(count=1),  # _ensure_descriptor_sets
            *_ok_descriptor_property_indexes(),      # scope-property indexes
            _ok_atomic_write_response("AddBlob"),    # text blob+descriptor
            # no extra queries — context embedding skipped
        ]
        memory = _make_memory(mock_connector)
        memory._cfg.models.text_embedding = "ViT-B/16"

        ctx = _make_ctx()   # no purpose
        info = _make_info(ctx)
        info.log(text="hello", embedding=vec, embedding_model="ViT-B/16")

        with patch("aperture_nexus._embeddings.is_clip_model", return_value=True), \
            patch("aperture_nexus._embeddings.get_clip_embedder",
                  return_value=mock_embedder):
            mid = memory.process_and_commit(ctx, info)

        assert isinstance(mid, str)
        mock_embedder.embed_text.assert_not_called()
        assert mock_connector.query.call_count == 6 + _DESCRIPTOR_PROP_INDEX_COUNT

    def test_skips_context_embedding_when_no_model(self, mock_connector):
        """No context embedding when text_embedding model is not configured."""
        vec = np.ones(128, dtype=np.float32)

        mock_connector.query.side_effect = [
            _ok_response("AddEntity"),
            _ok_response("AddEntity"),
            _ok_conn_response(),
            _ok_commit_response(),
            _find_descriptor_set_response(count=1),
            *_ok_descriptor_property_indexes(),
            _ok_atomic_write_response("AddBlob"),
        ]
        memory = _make_memory(mock_connector)
        # no text_embedding model configured (default is None)

        ctx = _make_ctx()
        ctx.purpose = "Some purpose"  # type: ignore[attr-defined]
        info = _make_info(ctx)
        info.log(text="hello", embedding=vec, embedding_model="other-model")
        mid = memory.process_and_commit(ctx, info)
        assert isinstance(mid, str)
        # no extra context-descriptor query; 6 + prop-idx on the content dset only
        assert mock_connector.query.call_count == 6 + _DESCRIPTOR_PROP_INDEX_COUNT

    def test_context_descriptor_properties_include_purpose(self, mock_connector):
        """Descriptor written for the context carries purpose and ctx metadata."""
        dim = 64
        vec = np.ones(dim, dtype=np.float32)
        captured_cmds: list = []

        mock_connector.query.side_effect = _capture_writes(captured_cmds)

        memory = _make_memory(mock_connector)
        memory._cfg.models.text_embedding = "ViT-B/16"

        from aperture_nexus.context import Context
        from aperture_nexus.auth import Principal
        principal = Principal(
            user_id="alice",
            user_name="Alice",
            organization="AcmeCorp",
            department="support",
        )
        ctx = Context(
            principal=principal,
            session_id="s-prop-test",
            purpose="Inventory audit Q2",
        )
        info = _make_info(ctx)
        info.log(text="hello", embedding=vec, embedding_model="ViT-B/16")

        mock_embedder = MagicMock()
        mock_embedder.embed_text.return_value = [np.ones(dim, dtype=np.float32)]

        with patch("aperture_nexus._embeddings.is_clip_model", return_value=True), \
            patch("aperture_nexus._embeddings.get_clip_embedder",
                  return_value=mock_embedder):
            memory.process_and_commit(ctx, info)

        # Find the AddDescriptor call for the context embedding
        ctx_desc_cmd = None
        for call_args in mock_connector.query.call_args_list:
            cmd = call_args.args[0]
            if (len(cmd) == 1
                    and "AddDescriptor" in cmd[0]
                    and cmd[0]["AddDescriptor"].get("properties", {}).get("purpose")):
                ctx_desc_cmd = cmd[0]
                break

        assert ctx_desc_cmd is not None, "context descriptor not written"
        props = ctx_desc_cmd["AddDescriptor"]["properties"]
        assert props["purpose"] == "Inventory audit Q2"
        assert props["context_id"] == ctx.id
        assert props["session_id"] == "s-prop-test"
        assert props["user_id"] == "alice"
        assert props["organization"] == "AcmeCorp"
        assert props["department"] == "support"


# ---------------------------------------------------------------------------
# search_contexts()
# ---------------------------------------------------------------------------


class TestSearchContexts:
    """memory.search_contexts() returns ContextResult list."""

    from aperture_nexus.memory import ContextResult  # re-export for assertions

    def _make_context_descriptor_response(self, contexts: list) -> tuple:
        entities = []
        for c in contexts:
            ent = dict(c)
            entities.append(ent)
        return ([{"FindDescriptor": {"status": 0, "entities": entities}}], [])

    def test_happy_path_returns_context_results(self, mock_connector):
        from aperture_nexus.memory import ContextResult

        now = datetime.utcnow().isoformat()
        mock_connector.query.return_value = self._make_context_descriptor_response([
            {
                "context_id": "ctx-1",
                "session_id": "s-1",
                "user_id": "alice",
                "purpose": "Order inquiry",
                "organization": "AcmeCorp",
                "department": "support",
                "created_at": now,
                "_distance": 0.92,
            }
        ])
        memory = _make_memory(mock_connector)
        memory._cfg.models.text_embedding = "ViT-B/16"

        mock_embedder = MagicMock()
        mock_embedder.embed_text.return_value = [np.ones(512, dtype=np.float32)]

        with patch("aperture_nexus._embeddings.is_clip_model", return_value=True), \
            patch("aperture_nexus._embeddings.get_clip_embedder",
                  return_value=mock_embedder):
            results = memory.search_contexts("order inquiry")

        assert len(results) == 1
        r = results[0]
        assert isinstance(r, ContextResult)
        assert r.context_id == "ctx-1"
        assert r.session_id == "s-1"
        assert r.user_id == "alice"
        assert r.purpose == "Order inquiry"
        assert r.organization == "AcmeCorp"
        assert r.department == "support"
        assert r.score == pytest.approx(0.92)

    def test_no_model_configured_raises(self, mock_connector):
        memory = _make_memory(mock_connector)
        # text_embedding is None by default
        with pytest.raises(NexusConfigError, match="No text embedding model"):
            memory.search_contexts("something")

    def test_empty_descriptor_set_returns_empty_list(self, mock_connector):
        mock_connector.query.return_value = (
            [{"FindDescriptor": {"status": 0, "entities": []}}], []
        )
        memory = _make_memory(mock_connector)
        memory._cfg.models.text_embedding = "ViT-B/16"

        mock_embedder = MagicMock()
        mock_embedder.embed_text.return_value = [np.ones(512, dtype=np.float32)]

        with patch("aperture_nexus._embeddings.is_clip_model", return_value=True), \
            patch("aperture_nexus._embeddings.get_clip_embedder",
                  return_value=mock_embedder):
            results = memory.search_contexts("nothing here")

        assert results == []

    def test_filters_passed_as_constraints(self, mock_connector):
        captured: list = []

        def _capture(cmd, blobs=None):
            captured.append(cmd)
            return ([{"FindDescriptor": {"status": 0, "entities": []}}], [])

        mock_connector.query.side_effect = _capture
        memory = _make_memory(mock_connector)
        memory._cfg.models.text_embedding = "ViT-B/16"

        mock_embedder = MagicMock()
        mock_embedder.embed_text.return_value = [np.ones(512, dtype=np.float32)]

        with patch("aperture_nexus._embeddings.is_clip_model", return_value=True), \
            patch("aperture_nexus._embeddings.get_clip_embedder",
                  return_value=mock_embedder):
            memory.search_contexts(
                "order", filters={"session_id": "s-42", "user_id": "bob"}
            )

        cmd = captured[0][0]["FindDescriptor"]
        assert cmd["constraints"] == [
            "all", ["$session_id", "==", "s-42"], ["$user_id", "==", "bob"]]

    def test_uses_nexus_context_descriptor_set(self, mock_connector):
        captured: list = []

        def _capture(cmd, blobs=None):
            captured.append(cmd)
            return ([{"FindDescriptor": {"status": 0, "entities": []}}], [])

        mock_connector.query.side_effect = _capture
        memory = _make_memory(mock_connector)
        memory._cfg.models.text_embedding = "ViT-B/16"

        mock_embedder = MagicMock()
        mock_embedder.embed_text.return_value = [np.ones(512, dtype=np.float32)]

        with patch("aperture_nexus._embeddings.is_clip_model", return_value=True), \
            patch("aperture_nexus._embeddings.get_clip_embedder",
                  return_value=mock_embedder):
            memory.search_contexts("anything")

        dset = captured[0][0]["FindDescriptor"]["with_class"]
        assert dset == "nexus_context__ViT-B/16"

    def test_connection_error_propagated(self, mock_connector):
        mock_connector.query.side_effect = Exception("network timeout")
        memory = _make_memory(mock_connector)
        memory._cfg.models.text_embedding = "ViT-B/16"

        mock_embedder = MagicMock()
        mock_embedder.embed_text.return_value = [np.ones(512, dtype=np.float32)]

        with patch("aperture_nexus._embeddings.is_clip_model", return_value=True), \
            patch("aperture_nexus._embeddings.get_clip_embedder",
                  return_value=mock_embedder):
            with pytest.raises(NexusConnectionError, match="network timeout"):
                memory.search_contexts("query")
