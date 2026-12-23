"""Build Nexus expressions and translate SDK failures at the query boundary."""

from aperturedb.CommonLibrary import execute_query
from aperturedb.QueryError import QueryError

from aperture_nexus.exceptions import NexusConnectionError, NexusError, NexusStorageError


AUTH_FAILURE_CODES = ("unauthenticated", "token_expired")


def run_query(client, commands, blobs=None, *, operation="ApertureDB query"):
    """Return checked results. An empty connection does not satisfy a Nexus write."""
    try:
        _, response, output = execute_query(
            client, commands, blobs, success_statuses=(0, 2), raise_on_error=True
        )
    except QueryError as error:
        if error.code in AUTH_FAILURE_CODES or isinstance(error.__cause__, OSError):
            raise NexusConnectionError(f"{operation} failed. {error}") from error
        raise NexusStorageError(f"{operation} — {error}") from error
    except NexusError:
        raise
    except Exception as error:
        raise NexusConnectionError(f"{operation} failed. {error}") from error
    return response, output


def literal(value):
    """Preserve application data when an expression could interpret it as syntax."""
    if isinstance(value, str) and value.startswith("$"):
        return "$" + value
    if isinstance(value, (list, dict)):
        return {"json": value}
    return value
