import logging
from uuid import uuid4

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response


logger = logging.getLogger("thermalai")


class TraceIDMiddleware(BaseHTTPMiddleware):

    async def dispatch(
        self,
        request: Request,
        call_next,
    ) -> Response:

        trace_id = request.headers.get("X-Trace-ID")

        if not trace_id:
            trace_id = str(uuid4())

        request.state.trace_id = trace_id

        logger.info(
            "Request started | trace_id=%s | method=%s | path=%s",
            trace_id,
            request.method,
            request.url.path,
        )

        try:
            response = await call_next(request)

            response.headers["X-Trace-ID"] = trace_id

            logger.info(
                "Request completed | trace_id=%s | status=%s",
                trace_id,
                response.status_code,
            )

            return response

        except Exception:
            logger.exception(
                "Request failed | trace_id=%s | method=%s | path=%s",
                trace_id,
                request.method,
                request.url.path,
            )

            raise