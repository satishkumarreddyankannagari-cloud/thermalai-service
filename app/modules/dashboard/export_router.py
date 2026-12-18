"""Export a bounded, already-visible dashboard snapshot; never query business data."""
from fastapi import APIRouter, Depends, HTTPException, Response, Request
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from app.core.access import assigned_permissions, is_admin_family, is_root_admin
from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.modules.users.models import User

from .export_policy import can_export
from .export_schemas import DashboardExportSnapshot, ExportFormat, MAX_BODY_BYTES


class BoundedExportRoute(APIRoute):
    """Bound the actual request body before FastAPI parses JSON."""
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def bounded(request: Request):
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_BODY_BYTES:
                    raise HTTPException(413, 'Dashboard export exceeds the size limit')
                body.extend(chunk)
            # Recreate the request with a replayable receive channel (no private Starlette attributes).
            sent = False
            async def receive():
                nonlocal sent
                if sent:
                    return await request.receive()
                sent = True
                return {'type': 'http.request', 'body': bytes(body), 'more_body': False}
            return await handler(Request(request.scope, receive))

        return bounded


router = APIRouter(prefix='/api/dashboard-exports', tags=['Dashboard exports'], route_class=BoundedExportRoute)


@router.post('/{format}', response_class=Response, responses={
    200: {'description': 'Downloadable dashboard snapshot', 'headers': {
        'Content-Disposition': {'schema': {'type': 'string'}},
        'Cache-Control': {'schema': {'type': 'string'}},
    }, 'content': {
        'application/pdf': {'schema': {'type': 'string', 'format': 'binary'}},
        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': {'schema': {'type': 'string', 'format': 'binary'}},
    }},
    401: {'description': 'Authentication required'},
    403: {'description': 'Dashboard view not permitted'},
    413: {'description': 'Snapshot too large'},
    422: {'description': 'Invalid snapshot or PDF font cannot render supplied text'},
})
def export_dashboard(format: ExportFormat, snapshot: DashboardExportSnapshot,
                     user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    root = is_root_admin(db, user)
    if not can_export(snapshot, owner_id=user.id, root=root, admin_family=is_admin_family(db, user),
                      permissions=set() if root else assigned_permissions(db, user)):
        raise HTTPException(403, 'Dashboard export not permitted')
    from .export_render import UnsupportedPdfText, render_export

    try:
        data, media_type, filename = render_export(snapshot, format)
    except UnsupportedPdfText as exc:
        raise HTTPException(422, str(exc)) from exc
    return Response(data, media_type=media_type, headers={
        'Content-Disposition': f'attachment; filename="{filename}"',
        'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff',
    })
