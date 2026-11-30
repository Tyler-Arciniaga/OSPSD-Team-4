"""Keep query strings out of uvicorn's access log.

uvicorn logs every request as `'%s - "%s %s HTTP/%s" %d'`, and the third
argument is the path **with** its query string. Several query strings carry
secrets or private content:

- `/auth/callback?code=…&state=…` (Clerk's authorization code and our state)
- `/v1/connections/{provider}/callback?code=…&state=…` (provider codes)
- `/v1/issue-status?title=…` (issue titles)

So every path is logged without its query string. The method, path and
status are kept, which is what the access log is for.
"""

import logging

ACCESS_LOGGER = "uvicorn.access"

# Position of the path in uvicorn's access-log arguments:
# (client address, method, path with query string, HTTP version, status).
_PATH_ARG = 2


class DropQueryString(logging.Filter):
    """Remove the query string from the path in an access-log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) > _PATH_ARG:
            path = args[_PATH_ARG]
            if isinstance(path, str) and "?" in path:
                record.args = (
                    *args[:_PATH_ARG],
                    path.split("?", 1)[0],
                    *args[_PATH_ARG + 1 :],
                )
        return True


def install() -> None:
    """Add the filter to uvicorn's access logger, once."""
    access = logging.getLogger(ACCESS_LOGGER)
    if not any(isinstance(f, DropQueryString) for f in access.filters):
        access.addFilter(DropQueryString())
