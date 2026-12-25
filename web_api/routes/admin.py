"""Admin Panel FastAPI router (employee search, inventory, permissions, usage, audit, live presence)."""
from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

from fastapi import APIRouter, Cookie, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from db.engine import db_rls_context
from security.enterprise_auth import AdminAuthorizationError


class ResourcePermissionUpdateInput(BaseModel):
    allowed_units: list[str] = Field(default_factory=list)
    restricted_columns: list[str] = Field(default_factory=list)
    operations: list[str] = Field(default_factory=list)
    reason: str = Field(default="", max_length=500)


class ResourceRevokeInput(BaseModel):
    reason: str = Field(default="", max_length=500)


def create_admin_router(server_mod: Any) -> APIRouter:
    """Build the Admin Panel APIRouter bound dynamically to `web_api.server` runtime services."""
    router = APIRouter(prefix="/api/admin", tags=["admin"])
    current_user_dep = server_mod._current_user
    cookie_name = server_mod.COOKIE

    @router.get("/employees")
    def admin_search_employees(
        q: str = Query(default="", max_length=256),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=25, ge=1, le=100),
        user: dict = Depends(current_user_dep),
    ):
        try:
            return server_mod.ENTERPRISE_AUTH.search_employees(user["id"], query=q, page=page, page_size=page_size)
        except AdminAuthorizationError as exc:
            raise HTTPException(403, str(exc)) from exc

    @router.get("/presence/stream")
    async def admin_presence_stream(
        request: Request,
        session: str | None = Cookie(None, alias=cookie_name),
        user: dict = Depends(current_user_dep),
    ):
        """Admin-only real-time SSE stream of authoritative employee Online/Offline presence."""
        try:
            admin_prof = server_mod.ENTERPRISE_AUTH.require_admin(user["id"], "manage_org_policies")
        except AdminAuthorizationError as exc:
            raise HTTPException(403, str(exc)) from exc

        org_id = str(admin_prof.get("org_id") or "org_default")
        token_hash = hashlib.sha256(session.encode("utf-8")).hexdigest() if session else ""
        admin_uid = int(user["id"])

        def _fetch_online_ids() -> set[int]:
            with db_rls_context(
                org_id=org_id,
                user_id=admin_uid,
                is_admin=True,
                session_token_hash=token_hash,
            ):
                return server_mod.ENTERPRISE_AUTH._active_session_user_ids(org_id)

        async def event_gen():
            sub = server_mod.EVENT_BROKER.subscribe_presence(org_id)
            _, queue = sub
            try:
                last_online = await asyncio.to_thread(_fetch_online_ids)
                yield f"event: presence_snapshot\ndata: {json.dumps({'online_user_ids': sorted(last_online)})}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    triggered = False
                    try:
                        await asyncio.wait_for(queue.get(), timeout=5.0)
                        triggered = True
                        while not queue.empty():
                            try:
                                queue.get_nowait()
                            except asyncio.QueueEmpty:
                                break
                    except asyncio.TimeoutError:
                        pass

                    current_online = await asyncio.to_thread(_fetch_online_ids)
                    if current_online != last_online:
                        changed_ids = sorted(current_online ^ last_online)
                        updates = [
                            {
                                "user_id": uid,
                                "logged_in_status": "Online" if uid in current_online else "Offline",
                            }
                            for uid in changed_ids
                        ]
                        last_online = current_online
                        yield f"event: presence\ndata: {json.dumps({'updates': updates, 'online_user_ids': sorted(current_online)})}\n\n"
                    elif not triggered:
                        yield "event: heartbeat\ndata: {}\n\n"
            finally:
                server_mod.EVENT_BROKER.unsubscribe_presence(org_id, sub)

        return StreamingResponse(
            event_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @router.get("/employees/{target_user_id}")
    def admin_get_employee(target_user_id: int, user: dict = Depends(current_user_dep)):
        try:
            return server_mod.ENTERPRISE_AUTH.get_admin_employee_details(user["id"], target_user_id)
        except AdminAuthorizationError as exc:
            raise HTTPException(403, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    @router.get("/employees/{target_user_id}/resources")
    def admin_get_employee_resources(
        target_user_id: int,
        type: str = Query(default="all", max_length=32),
        access: str = Query(default="all", max_length=32),
        q: str = Query(default="", max_length=256),
        user: dict = Depends(current_user_dep),
    ):
        try:
            admin_prof = server_mod.ENTERPRISE_AUTH.require_admin(user["id"], "manage_org_policies")
            server_mod._sync_org_disk_files_to_registry(admin_prof.get("org_id") or "org_default")
            return server_mod.ENTERPRISE_AUTH.list_employee_resources(
                user["id"],
                target_user_id,
                type_filter=type,
                access_filter=access,
                search=q,
            )
        except AdminAuthorizationError as exc:
            raise HTTPException(403, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    @router.put("/employees/{target_user_id}/resources/{resource_id}/permissions")
    def admin_update_employee_resource_permissions(
        target_user_id: int,
        resource_id: str,
        payload: ResourcePermissionUpdateInput,
        user: dict = Depends(current_user_dep),
    ):
        try:
            res = server_mod.ENTERPRISE_AUTH.set_employee_resource_permissions(
                user["id"],
                target_user_id,
                resource_id,
                allowed_units=payload.allowed_units,
                restricted_columns=payload.restricted_columns,
                operations=payload.operations,
                reason=payload.reason,
            )
            ops_set = set(res.get("permission_scope", {}).get("operations") or [])
            if "Read" not in ops_set and "AI Query" not in ops_set:
                disc = server_mod._disconnect_resource_for_employee(target_user_id, resource_id, cancel_jobs=True)
                server_mod.EVENT_BROKER.publish_user_event(
                    target_user_id,
                    "resource_revoked",
                    {
                        "resource_id": resource_id,
                        "resource_kind": disc["resource_kind"],
                        "resource_name": disc["resource_name"],
                        "source_ids": disc["source_ids"],
                    },
                )
            else:
                server_mod.EVENT_BROKER.publish_user_event(
                    target_user_id,
                    "permissions_updated",
                    {"resource_id": resource_id},
                )
            server_mod._invalidate_employee_permission_caches(target_user_id)
            return res
        except AdminAuthorizationError as exc:
            raise HTTPException(403, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.post("/employees/{target_user_id}/resources/{resource_id}/revoke")
    def admin_revoke_employee_resource_access(
        target_user_id: int,
        resource_id: str,
        payload: ResourceRevokeInput,
        user: dict = Depends(current_user_dep),
    ):
        try:
            res = server_mod.ENTERPRISE_AUTH.revoke_employee_resource_access(
                user["id"],
                target_user_id,
                resource_id,
                reason=payload.reason,
            )
            disc = server_mod._disconnect_resource_for_employee(target_user_id, resource_id, cancel_jobs=True)
            server_mod._invalidate_employee_permission_caches(target_user_id)
            server_mod.EVENT_BROKER.publish_user_event(
                target_user_id,
                "resource_revoked",
                {
                    "resource_id": resource_id,
                    "resource_kind": disc["resource_kind"],
                    "resource_name": disc["resource_name"],
                    "source_ids": disc["source_ids"],
                },
            )
            return res
        except AdminAuthorizationError as exc:
            raise HTTPException(403, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    @router.get("/employees/{target_user_id}/usage")
    def admin_get_employee_usage(
        target_user_id: int,
        resource_type: str = Query(default="", max_length=64),
        activity_type: str = Query(default="", max_length=64),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=25, ge=1, le=100),
        user: dict = Depends(current_user_dep),
    ):
        try:
            return server_mod.ENTERPRISE_AUTH.list_employee_usage(
                user["id"],
                target_user_id,
                resource_type=resource_type,
                activity_type=activity_type,
                page=page,
                page_size=page_size,
            )
        except AdminAuthorizationError as exc:
            raise HTTPException(403, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    @router.get("/employees/{target_user_id}/audit")
    def admin_get_employee_audit(
        target_user_id: int,
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=25, ge=1, le=100),
        user: dict = Depends(current_user_dep),
    ):
        try:
            return server_mod.ENTERPRISE_AUTH.list_employee_audit_history(
                user["id"],
                target_user_id,
                page=page,
                page_size=page_size,
            )
        except AdminAuthorizationError as exc:
            raise HTTPException(403, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc

    return router
