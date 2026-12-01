"""统一资源接口：查询、导出、登记和动作按模块 key 分派到领域服务。"""
from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.schemas import ActionPayload, ActionResult, CustodyPayload, EntryPayload, PageResult
from app.services import service_for

router = APIRouter(prefix="/api", tags=["业务资源"])


def require_service(module: str):
    service = service_for(module)
    if service is None:
        raise HTTPException(status_code=404, detail=f"未知业务模块：{module}")
    return service


@router.get("/{module}", response_model=PageResult[dict])
def list_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> PageResult[dict]:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, total = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=page, size=size)
    return PageResult(items=items, total=total, page=page, size=size)


@router.get("/{module}/export")
def export_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> StreamingResponse:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, _ = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=1, size=1_000_000)
    output = io.StringIO()
    output.write("\ufeff")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["id", *service.LIST_FIELDS, "status"])
    for item in items:
        values = [item.get("id"), *(item.get(field, "") for field in service.LIST_FIELDS),
                  item.get("status", "")]
        writer.writerow([
            "'" + str(value) if str(value or "").startswith(("=", "+", "-", "@")) else value
            for value in values
        ])
    return StreamingResponse(
        iter([output.getvalue()]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{module}.csv"'},
    )


@router.get("/{module}/custody", response_model=dict)
def list_custody(module: str, request: Request) -> dict[str, Any]:
    """交接台账回查：旧客户端重连后核对柜位占用与领取状态。"""
    service = require_service(module)
    viewer = getattr(service, "custody_view", None)
    if viewer is None:
        raise HTTPException(status_code=404, detail=f"模块 {module} 没有交接台账")
    return viewer(dict(request.query_params))


@router.get("/{module}/{entry_id}", response_model=dict)
def get_entry(module: str, entry_id: int) -> dict[str, Any]:
    service = require_service(module)
    entry = service.get_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY} {entry_id} 不存在或已归档")
    return entry


@router.post("/{module}", response_model=ActionResult)
def create_entry(module: str, payload: EntryPayload) -> ActionResult:
    service = require_service(module)
    entry, missing = service.create_entry(payload.values)
    if missing:
        return ActionResult(ok=False, message=f"缺少必填字段：{'、'.join(missing)}")
    return ActionResult(ok=True, message=f"{service.ENTITY}已登记", entry=entry)


def _receipt(result, module: str) -> ActionResult:
    """把动作结果转成回执：旧字段不变，交接/领取上下文平铺在顶层。"""
    extra = dict(result.extra or {})
    extra.setdefault("module", module)
    return ActionResult(
        ok=bool(result), message=result.message, entry=result.entry, **extra)


@router.post("/{module}/{entry_id}/actions", response_model=ActionResult)
def run_action(module: str, entry_id: int, payload: ActionPayload) -> ActionResult:
    service = require_service(module)
    params = payload.model_dump()
    result = service.run_action(entry_id, payload.action.strip(), params=params)
    return _receipt(result, module)


@router.post("/{module}/{entry_id}/receipt", response_model=ActionResult)
def submit_receipt(module: str, entry_id: int, payload: CustodyPayload) -> ActionResult:
    """仓管提交实际接收凭据；entry_id 为遗物档案 id。"""
    service = require_service(module)
    handler = getattr(service, "receive", None)
    if handler is None:
        raise HTTPException(status_code=404, detail=f"模块 {module} 不支持接收凭据")
    params = payload.model_dump()
    params.pop("action", None)
    return _receipt(handler(entry_id, params), module)


@router.post("/{module}/{entry_id}/claim", response_model=ActionResult)
def submit_claim(module: str, entry_id: int, payload: CustodyPayload) -> ActionResult:
    """修复师凭已签收的交接批/接收凭据办理领取；entry_id 为遗物档案 id。"""
    service = require_service(module)
    handler = getattr(service, "claim_action", None)
    if handler is None:
        raise HTTPException(status_code=404, detail=f"模块 {module} 不支持领取签出")
    params = payload.model_dump()
    params.pop("action", None)
    return _receipt(handler(entry_id, params), module)


@router.get("/{module}/{entry_id}/custody", response_model=dict)
def get_custody(module: str, entry_id: int) -> dict[str, Any]:
    service = require_service(module)
    viewer = getattr(service, "custody_view", None)
    if viewer is None:
        raise HTTPException(status_code=404, detail=f"模块 {module} 没有交接台账")
    return viewer({"artifact_record_id": entry_id})


@router.post("/{module}/receipt", response_model=ActionResult)
def submit_receipt_by_batch(module: str, payload: CustodyPayload) -> ActionResult:
    """按交接批号/接收凭据提交实际接收凭据（无需先查记录 id）。"""
    service = require_service(module)
    handler = getattr(service, "receive", None)
    if handler is None:
        raise HTTPException(status_code=404, detail=f"模块 {module} 不支持接收凭据")
    params = payload.model_dump()
    params.pop("action", None)
    return _receipt(handler(None, params), module)


@router.post("/{module}/claim", response_model=ActionResult)
def submit_claim_by_batch(module: str, payload: CustodyPayload) -> ActionResult:
    """按交接批号/接收凭据办理领取（无需先查记录 id）。"""
    service = require_service(module)
    handler = getattr(service, "claim_action", None)
    if handler is None:
        raise HTTPException(status_code=404, detail=f"模块 {module} 不支持领取签出")
    params = payload.model_dump()
    params.pop("action", None)
    return _receipt(handler(None, params), module)


@router.get("/{module}/custody", response_model=dict)
def list_custody(module: str, request: Request) -> dict[str, Any]:
    """交接台账回查：旧客户端重连后核对柜位占用与领取状态。"""
    service = require_service(module)
    viewer = getattr(service, "custody_view", None)
    if viewer is None:
        raise HTTPException(status_code=404, detail=f"模块 {module} 没有交接台账")
    return viewer(dict(request.query_params))

