"""
Unit tests for aperture_nexus._client.

All tests use mock objects — no live ApertureDB instance required.
Integration tests that exercise a real connection live in
tests/integration/test_client_integration.py.
"""

import pytest
from unittest.mock import MagicMock, patch

from aperturedb.QueryError import QueryError

from aperture_nexus._client import (
    get_connector,
    validate_connection,
    connection_description,
)
from aperture_nexus.exceptions import NexusConnectionError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_connector(host="localhost", port=55556, use_ssl=True):
    """Return a mock Connector whose config object mirrors ApertureDB's."""
    c = MagicMock()
    # Connector stores params on connector.config (source of truth).
    c.config.host = host
    c.config.port = port
    c.config.use_ssl = use_ssl
    return c


def _status_ok_response():
    """GetStatus response indicating a healthy ApertureDB instance."""
    return [{"GetStatus": {"status": 0, "info": "Server is running"}}]


def _status_error_response(status=-1, info="Server error"):
    return [{"GetStatus": {"status": status, "info": info}}]


# ---------------------------------------------------------------------------
# get_connector
# ---------------------------------------------------------------------------

class TestGetConnector:
    def test_passthrough_when_db_provided(self):
        """Connector passed in is returned unchanged (no create_connector)."""
        existing = _make_connector()
        result = get_connector(db_client=existing)
        assert result is existing

    def test_passthrough_does_not_call_create_connector(self):
        """Providing db_client= must short-circuit create_connector entirely."""
        existing = _make_connector()
        with patch("aperture_nexus._client.create_connector") as mock_create:
            result = get_connector(db_client=existing)
        mock_create.assert_not_called()
        assert result is existing

    def test_creates_connector_when_db_is_none(self):
        """When db_client=None, create_connector() is called."""
        new_connector = _make_connector()
        with patch(
            "aperture_nexus._client.create_connector",
            return_value=new_connector,
        ) as mock_create:
            result = get_connector()
        mock_create.assert_called_once_with()
        assert result is new_connector

    def test_raises_nexus_connection_error_on_assert_error(self):
        """AssertionError from create_connector → NexusConnectionError."""
        with patch(
            "aperture_nexus._client.create_connector",
            side_effect=AssertionError("No configuration found."),
        ):
            with pytest.raises(NexusConnectionError) as exc_info:
                get_connector()

        msg = str(exc_info.value)
        assert "APERTUREDB_KEY" in msg
        assert "adb-nexus validate" in msg

    def test_nexus_connection_error_chains_original_assert(self):
        """NexusConnectionError must chain the original AssertionError."""
        original = AssertionError("No configuration found.")
        with patch(
            "aperture_nexus._client.create_connector",
            side_effect=original,
        ):
            with pytest.raises(NexusConnectionError) as exc_info:
                get_connector()

        assert exc_info.value.__cause__ is original

    def test_raises_nexus_connection_error_on_unexpected_exception(self):
        """Any other exception from create_connector → NexusConnectionError."""
        with patch(
            "aperture_nexus._client.create_connector",
            side_effect=RuntimeError("something unexpected"),
        ):
            with pytest.raises(NexusConnectionError) as exc_info:
                get_connector()

        msg = str(exc_info.value)
        assert "Unexpected error" in msg
        assert "adb-nexus validate" in msg

    def test_unexpected_exception_is_chained(self):
        original = RuntimeError("boom")
        with patch(
            "aperture_nexus._client.create_connector",
            side_effect=original,
        ):
            with pytest.raises(NexusConnectionError) as exc_info:
                get_connector()

        assert exc_info.value.__cause__ is original

    def test_db_none_is_default(self):
        """No args behaves the same as get_connector(db_client=None)."""
        connector = _make_connector()
        with patch(
            "aperture_nexus._client.create_connector",
            return_value=connector,
        ):
            result = get_connector()
        assert result is connector


# ---------------------------------------------------------------------------
# validate_connection
# ---------------------------------------------------------------------------

class TestValidateConnection:
    def test_succeeds_on_status_zero(self):
        """Does not raise when GetStatus returns status=0."""
        connector = _make_connector()
        connector.query.return_value = (_status_ok_response(), [])
        # Should not raise
        validate_connection(connector)
        connector.query.assert_called_once_with([{"GetStatus": {}}], [])

    def test_raises_on_connection_error(self):
        """ConnectionError from connector.query → NexusConnectionError."""
        connector = _make_connector()
        connector.query.side_effect = ConnectionError("connection refused")
        with pytest.raises(NexusConnectionError) as exc_info:
            validate_connection(connector)

        error = exc_info.value.__cause__
        assert isinstance(error, QueryError)
        assert error.__cause__ is connector.query.side_effect
        assert error.command_index is None

    def test_raises_on_os_error(self):
        """OSError (e.g. network unreachable) → NexusConnectionError."""
        connector = _make_connector()
        connector.query.side_effect = OSError("network unreachable")
        with pytest.raises(NexusConnectionError):
            validate_connection(connector)

    @pytest.mark.parametrize("code", ["unauthenticated", "token_expired"])
    def test_credentials_rejection_preserves_the_sdk_error(self, code):
        connector = _make_connector()
        error = QueryError.from_header({
            "version": 3, "status": 401, "outcome": "rejected", "code": code,
        })
        connector.query.side_effect = error
        with pytest.raises(NexusConnectionError, match="could not authenticate") as failure:
            validate_connection(connector)
        assert failure.value.__cause__ is error
        connector.query.assert_called_once()

    def test_raises_on_unexpected_query_exception(self):
        """Unexpected exception from query → NexusConnectionError."""
        connector = _make_connector()
        connector.query.side_effect = RuntimeError("unexpected")
        with pytest.raises(NexusConnectionError) as exc_info:
            validate_connection(connector)

        assert "Unexpected error" in str(exc_info.value)

    def test_raises_on_non_zero_status(self):
        """A GetStatus response with status != 0 → NexusConnectionError."""
        connector = _make_connector()
        connector.query.return_value = (
            _status_error_response(status=-1, info="DB error"), [])
        with pytest.raises(NexusConnectionError) as exc_info:
            validate_connection(connector)

        msg = str(exc_info.value)
        assert "non-zero status" in msg or "status=-1" in msg

    def test_error_message_includes_host_port_and_scheme(self):
        """Error messages include host:port (scheme) for easier debugging."""
        connector = _make_connector(
            host="mydb.internal", port=9999, use_ssl=False)
        connector.query.side_effect = ConnectionError("refused")
        with pytest.raises(NexusConnectionError) as exc_info:
            validate_connection(connector)

        assert "mydb.internal:9999 (tcp)" in str(exc_info.value)

    def test_exceptions_are_chained(self):
        """Original exceptions must be chained on NexusConnectionError."""
        original = ConnectionError("refused")
        connector = _make_connector()
        connector.query.side_effect = original
        with pytest.raises(NexusConnectionError) as exc_info:
            validate_connection(connector)

        assert exc_info.value.__cause__.__cause__ is original

    def test_empty_response_raises(self):
        """An empty response list (no GetStatus body) → NexusConnectionError."""
        connector = _make_connector()
        connector.query.return_value = ([], [])
        with pytest.raises(NexusConnectionError):
            validate_connection(connector)

    def test_malformed_response_raises(self):
        """A response with no GetStatus key → NexusConnectionError."""
        connector = _make_connector()
        connector.query.return_value = ([{"SomethingElse": {}}], [])
        with pytest.raises(NexusConnectionError):
            validate_connection(connector)


# ---------------------------------------------------------------------------
# connection_description
# ---------------------------------------------------------------------------

class TestConnectionDescription:
    def test_includes_scheme_ssl(self):
        connector = _make_connector(
            host="db.example.com", port=12345, use_ssl=True)
        assert connection_description(connector) == "db.example.com:12345 (ssl)"

    def test_includes_scheme_tcp(self):
        connector = _make_connector(
            host="db.example.com", port=12345, use_ssl=False)
        assert connection_description(connector) == "db.example.com:12345 (tcp)"

    def test_returns_localhost_default(self):
        connector = _make_connector(host="localhost", port=55556, use_ssl=True)
        assert connection_description(connector) == "localhost:55556 (ssl)"

    def test_falls_back_on_missing_config(self):
        """No config attribute → safe fallback string."""
        connector = MagicMock(spec=[])  # no attributes at all
        result = connection_description(connector)
        assert result == "<ApertureDB>"

    def test_does_not_expose_credentials(self):
        """Description must not contain passwords, tokens, or usernames."""
        connector = _make_connector(host="myhost", port=55556)
        connector.config.password = "supersecret"
        connector.config.token = "mytoken"
        connector.config.username = "admin"
        desc = connection_description(connector)
        assert "supersecret" not in desc
        assert "mytoken" not in desc
        assert "admin" not in desc
