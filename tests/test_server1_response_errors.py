"""Exercise structured failures through the SDK and the Nexus API."""

import pytest
from aperturedb.QueryError import QueryError
from aperturedb.types import QueryResults

from aperture_nexus import Memory, NexusAdmin
from aperture_nexus._query import run_query
from aperture_nexus.exceptions import NexusConnectionError, NexusStorageError


def failed(status, code, results=(), outcome="rejected"):
    return QueryResults(results, {
        "version": 3, "status": status, "code": code, "outcome": outcome,
    }), []


@pytest.mark.parametrize("query_status, code, status", [
    (422, "invalid_command", -1), (409, "unexpected_count", 3),
    (422, "result_too_large", 4), (422, "schema_error", 5),
])
@pytest.mark.parametrize("outcome", ["rejected", "rolled_back"])
def test_error_details_survive_the_query_boundary(mock_connector, query_status, code, status, outcome):
    detail = {"status": status, "info": "Index already exists with a different definition"}
    first = {"status": 0} if outcome == "rolled_back" else None
    mock_connector.query.return_value = failed(
        query_status, code, [{"GetSchema": first}, {"CreateIndex": detail}], outcome)
    with pytest.raises(NexusStorageError, match="command_index=1") as failure:
        run_query(mock_connector, [{"GetSchema": {}}, {"CreateIndex": {}}])
    error = failure.value.__cause__
    assert isinstance(error, QueryError)
    assert error.status == status
    assert error.query_status == query_status
    assert error.code == code
    assert error.outcome == outcome
    assert error.info == detail["info"]
    assert error.command_index == 1


@pytest.mark.parametrize("code", ["unauthenticated", "token_expired"])
def test_session_rejection_is_a_connection_error_without_replay(mock_connector, code):
    mock_connector.query.return_value = failed(401, code)
    with pytest.raises(NexusConnectionError) as failure:
        run_query(mock_connector, [{"GetSchema": {}}])
    assert failure.value.__cause__.code == code
    assert failure.value.__cause__.command_index is None
    mock_connector.query.assert_called_once()


def test_lost_response_preserves_transport_cause_without_replay(mock_connector):
    original = TimeoutError("timeout")
    mock_connector.query.side_effect = original
    with pytest.raises(NexusConnectionError) as failure:
        run_query(mock_connector, [{"AddEntity": {"class": "Example"}}])
    error = failure.value.__cause__
    assert isinstance(error, QueryError)
    assert error.status is None
    assert error.command_index is None
    assert error.__cause__ is original
    mock_connector.query.assert_called_once()


def test_no_implicit_success_for_a_rejected_index(mock_connector):
    mock_connector.query.return_value = failed(422, "invalid_command", [{
        "CreateIndex": {"status": -1, "info": "Index already exists with a different definition"},
    }])
    with pytest.raises(NexusStorageError, match="command_index=0"):
        NexusAdmin(db_client=mock_connector).create_principal("alice")
    mock_connector.query.assert_called_once()


def test_failed_lookup_cannot_create_a_principal(mock_connector):
    mock_connector.query.side_effect = [
        ([{"CreateIndex": {"status": 0}}], []),
        failed(403, "forbidden"),
    ]
    with pytest.raises(NexusStorageError, match="forbidden"):
        NexusAdmin(db_client=mock_connector).create_principal("alice")
    assert mock_connector.query.call_count == 2


@pytest.mark.parametrize("outcome, code", [("unknown", "write_unconfirmed"), ("applied", "result_unavailable")])
def test_write_failure_preserves_code_without_replay(mock_connector, outcome, code):
    mock_connector.query.return_value = failed(500, code, outcome=outcome)
    with pytest.raises(NexusStorageError) as failure:
        run_query(mock_connector, [{"AddEntity": {"class": "Example"}}])
    error = failure.value.__cause__
    assert error.code == code
    assert error.outcome == outcome
    assert error.status is None
    assert error.query_status == 500
    assert error.command_index is None
    mock_connector.query.assert_called_once()


def test_search_failure_is_not_an_empty_result(mock_connector):
    mock_connector.query.return_value = failed(500, "result_unavailable", outcome="applied")
    with pytest.raises(NexusStorageError, match="result_unavailable") as failure:
        Memory(db_client=mock_connector).search()
    assert failure.value.__cause__.command_index is None
    mock_connector.query.assert_called_once()


@pytest.mark.parametrize("status", [0, 2])
def test_conditional_add_accepts_existing_records(mock_connector, status):
    response = [{"AddEntity": {"status": status}}]
    mock_connector.query.return_value = response, []
    assert run_query(mock_connector, [{"AddEntity": {}}]) == (response, [])


def test_skipped_connection_is_not_a_completed_link(mock_connector):
    mock_connector.query.return_value = [{"AddConnection": {"status": 1}}], []
    with pytest.raises(NexusStorageError):
        run_query(mock_connector, [{"AddConnection": {}}])
