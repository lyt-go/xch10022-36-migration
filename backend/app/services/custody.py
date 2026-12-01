"""交接台账：入库交接批、仓库实际接收凭据与领取签出的唯一事实来源。

设计约定：
- 一次入库交付对应一条台账记录（case），同一件遗物的旧客户端入库和
  手持终端交接请求会落到同一条记录上，旧回执和新协议不会各占一份。
- 柜位只有两种来源：客户端申报（declared_cabinet）和仓管签收
  （actual_cabinet）。领取、修复开工只认仓管签收的实际柜位；
  迁移时不会给任何历史记录补写柜位。
- 台账和业务记录在同一个 SQLite 写事务里提交，并发入库、签收、领取
  不会出现“状态成功但柜位没记上”的半笔交接。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

MODULE = "artifact_custody"

PENDING = "待接收"
RECEIVED = "已接收"
CLAIMED = "已领取"
ACTIVE_STATUSES = (PENDING, RECEIVED)

INBOUND_ACTIONS = {"入库归档"}
RECEIPT_ACTIONS = {"仓库接收", "接收确认", "确认接收", "签收入库", "仓管签收"}
CLAIM_ACTIONS = {"领取签出", "办理领取", "领取", "签出", "领取签收"}

BATCH_KEYS = (
    "batch", "batch_no", "batchNo", "handover_batch", "handover_batch_no",
    "交接批号", "交接批次",
)
CABINET_KEYS = (
    "cabinet", "cabinet_code", "cabinet_slot", "cabinetCode", "slot",
    "柜位", "实际柜位", "柜号", "实际柜号",
)
CREDENTIAL_KEYS = (
    "credential", "receipt_no", "receipt", "token", "receiptNo",
    "凭据", "凭据编号", "接收凭据", "签收凭据",
)
OPERATOR_KEYS = (
    "operator", "claimant", "received_by", "custodian", "操作人",
    "领取人", "修复师", "签收人", "保管人", "仓管",
)
REQUEST_KEYS = ("request_id", "requestId", "请求号", "idempotency_key")
SOURCE_KEYS = ("source", "client", "terminal", "终端", "来源")
REMARK_KEYS = ("remark", "备注", "备注说明")


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def first(params: dict[str, Any], names: tuple[str, ...]) -> str | None:
    """按中英文别名取第一个非空值；空串按未提供处理。"""
    for name in names:
        if name in params:
            value = params.get(name)
            if value is not None and str(value).strip():
                return str(value).strip()
    return None


def batch_of(params: dict[str, Any]) -> str | None:
    return first(params, BATCH_KEYS)


def cabinet_of(params: dict[str, Any]) -> str | None:
    return first(params, CABINET_KEYS)


def credential_of(params: dict[str, Any]) -> str | None:
    return first(params, CREDENTIAL_KEYS)


def operator_of(params: dict[str, Any], fallback: str | None = None) -> str:
    return first(params, OPERATOR_KEYS) or (str(fallback).strip() if fallback else "") or "未署名"


def request_of(params: dict[str, Any]) -> str | None:
    return first(params, REQUEST_KEYS)


def source_of(params: dict[str, Any]) -> str:
    return first(params, SOURCE_KEYS) or "旧工作台"


def same(value: Any, other: Any) -> bool:
    return str(value or "").strip().casefold() == str(other or "").strip().casefold()


def cases() -> list[dict[str, Any]]:
    """返回台账的活列表；在事务内新增的记录会直接写回同一份快照。"""
    return _rows()


def _rows() -> list[dict[str, Any]]:
    from app.store import store

    return store.rows(MODULE)


def next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


def of_artifact(rows: list[dict[str, Any]], artifact_id: int) -> list[dict[str, Any]]:
    return [row for row in rows if int(row.get("artifact_record_id", 0)) == artifact_id]


def latest(rows: list[dict[str, Any]], artifact_id: int) -> dict[str, Any] | None:
    matched = of_artifact(rows, artifact_id)
    return matched[-1] if matched else None


def active(rows: list[dict[str, Any]], artifact_id: int) -> dict[str, Any] | None:
    matched = [
        row for row in of_artifact(rows, artifact_id)
        if row.get("status") in ACTIVE_STATUSES
    ]
    return matched[-1] if matched else None


def by_batch(rows: list[dict[str, Any]], batch: str | None) -> dict[str, Any] | None:
    if not batch:
        return None
    matched = [row for row in rows if same(row.get("batch"), batch)]
    return matched[-1] if matched else None


def occupied_cabinet(case: dict[str, Any]) -> str | None:
    """实际占用的柜位：只有仓管签收后的实际柜位才算占用；领取后释放。

    待接收阶段的柜位只是申报值，登记在 reserved_cabinet，供冲突检查使用，
    不能当成已占用的事实。
    """
    if case.get("status") == RECEIVED:
        return case.get("actual_cabinet")
    return None


def reserved_cabinet(case: dict[str, Any]) -> str | None:
    """待接收阶段客户端申报的柜位：只是预留，不写实际柜位。"""
    if case.get("status") == PENDING:
        return case.get("declared_cabinet")
    return None


def cabinet_owner(
    rows: list[dict[str, Any]], cabinet: str, exclude_id: int | None = None,
) -> dict[str, Any] | None:
    """柜位冲突检查：签收后的实际柜位和待接收的申报柜位都算先占。"""
    for row in rows:
        if exclude_id is not None and row.get("id") == exclude_id:
            continue
        values = [occupied_cabinet(row), reserved_cabinet(row)]
        if any(value and same(value, cabinet) for value in values):
            return row
    return None


def event(case: dict[str, Any], kind: str, actor: str, detail: dict[str, Any] | None = None) -> None:
    case.setdefault("events", []).append(
        {"at": now(), "type": kind, "actor": actor, "detail": detail or {}}
    )


def new_case(
    rows: list[dict[str, Any]],
    *,
    artifact_id: int,
    artifact_no: str,
    batch: str | None,
    declared_cabinet: str | None,
    actor: str,
    source: str,
    request_id: str | None,
    legacy: bool,
) -> dict[str, Any]:
    case = {
        "id": next_id(rows),
        "artifact_record_id": artifact_id,
        "artifact_no": artifact_no,
        "batch": batch,
        "declared_cabinet": declared_cabinet,
        "actual_cabinet": None,
        "status": PENDING,
        "receipt_no": None,
        "received_by": None,
        "received_at": None,
        "claimed_by": None,
        "claimed_at": None,
        "restoration_record_id": None,
        "legacy_ack": legacy,
        "legacy_success": legacy,
        "inbound_sources": [],
        "request_ids": [],
        "pending_claim": None,
        "events": [],
        "created_at": now(),
        "updated_at": now(),
    }
    if source not in case["inbound_sources"]:
        case["inbound_sources"].append(source)
    if request_id and request_id not in case["request_ids"]:
        case["request_ids"].append(request_id)
    event(case, "inbound", actor, {"batch": batch, "cabinet": declared_cabinet,
                                   "source": source, "legacy": legacy})
    rows.append(case)
    return case


def touch(case: dict[str, Any]) -> None:
    case["updated_at"] = now()


def summary(case: dict[str, Any] | None) -> dict[str, Any] | None:
    """对外摘要：同时给英文内部键和中文业务键，前端/旧客户端各取所需。"""
    if case is None:
        return None
    return {
        "id": case["id"],
        "artifact_record_id": case["artifact_record_id"],
        "artifact_no": case["artifact_no"],
        "batch": case.get("batch"),
        "declared_cabinet": case.get("declared_cabinet"),
        "actual_cabinet": case.get("actual_cabinet"),
        "status": case.get("status"),
        "receipt_no": case.get("receipt_no"),
        "received_by": case.get("received_by"),
        "received_at": case.get("received_at"),
        "claimed_by": case.get("claimed_by"),
        "claimed_at": case.get("claimed_at"),
        "restoration_record_id": case.get("restoration_record_id"),
        "legacy_ack": case.get("legacy_ack", False),
        "occupies_cabinet": occupied_cabinet(case),
        "reserved_cabinet": reserved_cabinet(case),
        "pending_claim": case.get("pending_claim"),
        "events": case.get("events", []),
        "交接批号": case.get("batch"),
        "申报柜位": case.get("declared_cabinet"),
        "实际柜位": case.get("actual_cabinet"),
        "接收凭据": case.get("receipt_no"),
        "接收人": case.get("received_by"),
        "领取人": case.get("claimed_by"),
        "状态": case.get("status"),
    }


def receipt_view(case: dict[str, Any]) -> dict[str, Any]:
    return {
        "receipt_no": case.get("receipt_no"),
        "batch": case.get("batch"),
        "cabinet": case.get("actual_cabinet"),
        "custodian": case.get("received_by"),
        "received_at": case.get("received_at"),
        "artifact_no": case.get("artifact_no"),
        "artifact_record_id": case.get("artifact_record_id"),
        "status": case.get("status"),
        "retroactively_recognized": bool(case.get("legacy_ack")),
        "凭据编号": case.get("receipt_no"),
        "交接批号": case.get("batch"),
        "实际柜位": case.get("actual_cabinet"),
        "保管人": case.get("received_by"),
        "签收时间": case.get("received_at"),
    }


def pending_receipt_view(case: dict[str, Any]) -> dict[str, Any]:
    """接收凭据已登记、但对应入库请求尚未到达时的回执。"""
    return {
        "receipt_no": case.get("receipt_no"),
        "batch": case.get("batch"),
        "cabinet": case.get("actual_cabinet"),
        "custodian": case.get("received_by"),
        "received_at": case.get("received_at"),
        "artifact_no": case.get("artifact_no"),
        "status": case.get("status"),
        "awaiting_inbound": case.get("status") == PENDING,
        "凭据编号": case.get("receipt_no"),
        "交接批号": case.get("batch"),
        "实际柜位": case.get("actual_cabinet"),
        "保管人": case.get("received_by"),
    }


def claim_view(
    case: dict[str, Any], *, restored: bool = False, idempotent: bool = False,
) -> dict[str, Any]:
    return {
        "claim_id": f"CLM-{case['id']:04d}",
        "status": case.get("status"),
        "artifact_no": case.get("artifact_no"),
        "artifact_record_id": case.get("artifact_record_id"),
        "batch": case.get("batch"),
        "receipt_no": case.get("receipt_no"),
        "linked_receipt": bool(case.get("receipt_no") and case.get("actual_cabinet")),
        "actual_cabinet": case.get("actual_cabinet"),
        "custodian": case.get("received_by"),
        "claimant": case.get("claimed_by"),
        "restoration_record_id": case.get("restoration_record_id"),
        "claimed_at": case.get("claimed_at"),
        "idempotent": idempotent,
        "compatible_with_legacy_receipt": bool(case.get("legacy_ack")),
        "receipt": receipt_view(case) if case.get("receipt_no") else None,
        "凭据编号": case.get("receipt_no"),
        "实际柜位": case.get("actual_cabinet"),
        "实际保管人": case.get("received_by"),
        "领取人": case.get("claimed_by"),
        "交接批号": case.get("batch"),
    }


def resumable_claim(case: dict[str, Any], reason: str) -> dict[str, Any]:
    """交接未确认时返回的续办凭据：不是领取结果，只是可据此重试的申请。"""
    pending = case.get("pending_claim") or {}
    return {
        "claim_id": f"CLM-{case['id']:04d}",
        "status": PENDING,
        "artifact_no": case.get("artifact_no"),
        "artifact_record_id": case.get("artifact_record_id"),
        "batch": case.get("batch"),
        "requested_cabinet": case.get("declared_cabinet"),
        "actual_cabinet": None,
        "receipt_no": None,
        "linked_receipt": False,
        "can_resume": True,
        "claimant": pending.get("claimant"),
        "requested_at": pending.get("requested_at"),
        "reason": reason,
        "next_action": (
            "待仓管提交实际接收凭据后，以同一交接批号和凭据重新提交「开始修复」"
            "或「办理领取」；本次申请不会占用柜位、也不会记为已领取"
        ),
        "batch_value": case.get("batch"),
        "凭据编号": None,
        "状态": PENDING,
    }


def orphan_claim(artifact_no: str, batch: str | None, reason: str) -> dict[str, Any]:
    return {
        "claim_id": None,
        "status": PENDING,
        "artifact_no": artifact_no,
        "batch": batch,
        "linked_receipt": False,
        "can_resume": False,
        "reason": reason,
        "next_action": "先通过入库归档登记交接批，再由仓管提交实际接收凭据",
        "状态": PENDING,
    }


def record_pending_claim(
    case: dict[str, Any], *, claimant: str, restoration_id: int | None,
) -> None:
    case["pending_claim"] = {
        "claimant": claimant,
        "restoration_record_id": restoration_id,
        "requested_at": now(),
    }
    event(case, "claim_requested", claimant, {"restoration_record_id": restoration_id})
    touch(case)


def matches_credential(case: dict[str, Any], credential: str) -> bool:
    """领取凭据可以是签收凭据编号，也可以是仓管实际签收的柜位/交接批。"""
    if not case.get("receipt_no"):
        return False
    return any(
        same(credential, value)
        for value in (case.get("receipt_no"), case.get("actual_cabinet"), case.get("batch"))
        if value
    )


def find_case(
    rows: list[dict[str, Any]],
    *,
    batch: str | None = None,
    credential: str | None = None,
    cabinet: str | None = None,
    artifact_id: int | None = None,
) -> dict[str, Any] | None:
    """按引用找台账：签收凭据优先，其次用待接收批的申报柜位/批号。

    待接收阶段的申报柜位只能作为“找到这批、但还没签收”的弱引用，
    找到后后续逻辑必须返回可续办而不是宣布领取成功。
    """
    if batch:
        return by_batch(rows, batch)
    if credential:
        matched = [row for row in rows if matches_credential(row, credential)]
        if matched:
            return matched[-1]
        matched = [
            row for row in rows
            if row.get("status") == PENDING
            and (same(row.get("declared_cabinet"), credential) or same(row.get("batch"), credential))
        ]
        return matched[-1] if matched else None
    if cabinet:
        matched = [
            row for row in rows
            if row.get("actual_cabinet") and same(row.get("actual_cabinet"), cabinet)
        ]
        if matched:
            return matched[-1]
        matched = [
            row for row in rows
            if row.get("status") == PENDING and same(row.get("declared_cabinet"), cabinet)
        ]
        return matched[-1] if matched else None
    if artifact_id is not None:
        return active(rows, artifact_id) or latest(rows, artifact_id)
    return None
