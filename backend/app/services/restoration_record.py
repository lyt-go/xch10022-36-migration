"""文物修复领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

「开始修复」先向遗物登记核对领取凭据：
- 能关联到仓管实际签收的交接批/凭据/柜位时，才允许开工，并追认本次领取的
  实际保管人与柜位（即使当初是旧工作台返回的入库成功）；
- 交接尚未确认时返回可续办的依据，而不是简单拒绝；
- 重送同一批不会重复领取，也不会再占一个柜位。
"""
from __future__ import annotations

from typing import Any

from app.services import custody
from app.services.base import ActionOutcome, BaseModuleService

START = "开始修复"
CABINET_FIELDS = ("实际柜位", "柜位", "保管柜位")
CUSTODIAN_FIELDS = ("实际保管人", "保管人")
RECEIPT_FIELDS = ("接收凭据", "领取凭据", "凭据编号")
BATCH_FIELDS = ("交接批号", "交接批")
ARTIFACT_FIELDS = ("遗物编号", "修复对象编号", "修复对象")


class RestorationRecordService(BaseModuleService):
    MODULE = "restoration_record"
    ENTITY = "修复档案"
    OPERATION_TERM = "开始修复"
    ACTION_HOLD = None
    LIST_FIELDS = ["修复对象", "病害类型", "修复方法", "修复材料", "修复周期", "修复师", "修复状态", "备注说明"]
    REQUIRED_FIELDS = ["修复对象", "病害类型", "修复方法"]
    STATUS_ORDER = ["待修复", "修复中", "已修复", "需重做"]
    ACTION_RULES = {"开始修复": "修复中", "完成修复": "已修复", "申请重做": "需重做"}
    NEGATIVE_ACTIONS = []

    def extra_modules(self, context: dict[str, Any], action: str) -> tuple[str, ...]:
        if action == START:
            return ("artifact_register", custody.MODULE)
        return ()

    def _run_action(
        self,
        entry_id: int,
        action: str,
        context: dict[str, Any] | None = None,
        tx: dict[str, list[dict[str, Any]]] | None = None,
    ) -> ActionOutcome:
        if action != START:
            return super()._run_action(entry_id, action, context, tx)
        context = context or {}
        entry = self.get_entry(entry_id)
        if entry is None:
            return ActionOutcome(None, f"{self.ENTITY} {entry_id} 不存在或已归档")

        from app.services import service_for

        artifact_service = service_for("artifact_register")
        target_no, artifact = self._resolve_artifact(artifact_service, entry, context)
        if target_no is None:
            # 修复档案本身没有可关联的遗物编号，但请求带了交接批/凭据：
            # 仍然尝试按凭据核对，无法核对时给出续办依据。
            probe = self._probe_by_params(artifact_service, context)
            if probe and probe.get("linked"):
                return self._start(entry, probe, context)
            return self._hold(entry, probe or {
                "linked": False,
                "can_resume": True,
                "reason": "修复档案未关联遗物编号，无法核对仓库签收",
                "next_action": "补充修复对象的遗物编号，或提供交接批号/接收凭据",
            }, context)

        probe = None
        if artifact is not None:
            probe = artifact_service.custody_probe(artifact["id"], self._merged(entry, context))
        else:
            # 修复对象写了遗物编号，但没有对应的遗物档案：仍可凭交接批核对，
            # 核对不上时给出明确的续办依据，而不是抛出异常。
            probe = self._probe_by_params(artifact_service, self._merged(entry, context))
            if probe is None:
                probe = {
                    "linked": False,
                    "can_resume": False,
                    "reason": f"修复对象 {target_no} 没有对应的遗物档案，无法关联仓库签收",
                    "next_action": "先在遗物登记中登记该遗物并办理入库交接",
                }
        if probe.get("linked"):
            return self._start(entry, probe, context)
        return self._hold(entry, probe, context)

    # ---- 关联与核对 ----
    def _resolve_artifact(
        self, artifact_service, entry: dict[str, Any], params: dict[str, Any],
    ) -> tuple[str | None, dict[str, Any] | None]:
        # 修复档案按“修复对象”关联遗物：既可以是遗物编号，也可以直接是记录 id。
        # 同号遗物有多条历史记录时，优先取有交接台账的那条，再取最近一条。
        value = next(
            (str(entry.get(field) or "").strip() for field in ARTIFACT_FIELDS
             if str(entry.get(field) or "").strip()),
            "",
        )
        if not value:
            return None, None
        matches = [
            artifact
            for artifact in artifact_service.list_entries(page=1, size=1_000_000)[0]
            if custody.same(artifact.get("遗物编号"), value) or str(artifact.get("id")) == value
        ]
        if not matches:
            return value, None
        with_custody = [
            artifact for artifact in matches
            if custody.of_artifact(custody.cases(), artifact["id"])
        ]
        return value, (with_custody or matches)[-1]

    def _probe_by_params(self, artifact_service, params: dict[str, Any]) -> dict[str, Any] | None:
        batch = custody.batch_of(params)
        credential = custody.credential_of(params)
        cabinet = custody.cabinet_of(params)
        if not (batch or credential or cabinet):
            return None
        rows = custody.cases()
        case = custody.find_case(rows, batch=batch, credential=credential, cabinet=cabinet)
        if case is None:
            return {
                "linked": False,
                "can_resume": False,
                "reason": "交接批或接收凭据没有入库交接记录",
                "next_action": "先通过入库归档登记交接批，再由仓管提交实际接收凭据",
            }
        bound = case.get("artifact_record_id")
        return artifact_service.custody_probe(bound, params)

    @staticmethod
    def _merged(entry: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        merged = dict(params)
        for field, aliases in (
            ("batch", BATCH_FIELDS), ("credential", RECEIPT_FIELDS), ("cabinet", CABINET_FIELDS),
        ):
            if field in merged and merged[field]:
                continue
            for alias in aliases:
                value = str(entry.get(alias) or "").strip()
                if value:
                    merged[field] = value
                    break
        return merged

    # ---- 开工与暂扣 ----
    def _start(
        self, entry: dict[str, Any], probe: dict[str, Any], params: dict[str, Any],
    ) -> ActionOutcome:
        case = None
        rows = custody.cases()
        if probe.get("batch"):
            case = custody.by_batch(rows, probe["batch"])
        if case is None and probe.get("artifact_record_id") is not None:
            case = custody.active(rows, int(probe["artifact_record_id"]))

        claimant = custody.operator_of(params, entry.get("修复师"))
        if case is not None:
            if case.get("status") == custody.CLAIMED:
                if not custody.same(case.get("claimed_by"), claimant):
                    return ActionOutcome(
                        None,
                        f"交接批 {case.get('batch')} 已由 {case.get('claimed_by')} 领取，"
                        f"{claimant} 不能据同一批开工",
                        ok=False,
                        extra={"claim": custody.claim_view(case)},
                    )
            elif case.get("status") == custody.RECEIVED:
                case["status"] = custody.CLAIMED
                case["claimed_by"] = claimant
                case["claimed_at"] = custody.now()
                case["pending_claim"] = None
                case["restoration_record_id"] = entry["id"]
                custody.event(case, "restoration_started", claimant, {
                    "restoration_record_id": entry["id"],
                    "cabinet": case.get("actual_cabinet"),
                    "credential": case.get("receipt_no"),
                })
                custody.touch(case)

        entry["status"] = self.ACTION_RULES[START]
        entry["pending"] = True
        entry["abnormal"] = False
        entry["修复状态"] = "修复中"
        if case is not None:
            for field in CABINET_FIELDS:
                if field in entry and case.get("actual_cabinet"):
                    entry[field] = case["actual_cabinet"]
            for field in CUSTODIAN_FIELDS:
                if field in entry and case.get("received_by"):
                    entry[field] = case["received_by"]
            for field in RECEIPT_FIELDS:
                if field in entry and case.get("receipt_no"):
                    entry[field] = case["receipt_no"]
            for field in BATCH_FIELDS:
                if field in entry and case.get("batch"):
                    entry[field] = case["batch"]

        claim = custody.claim_view(case, idempotent=bool(
            case and case.get("restoration_record_id") == entry["id"]
            and case.get("claimed_at")
        )) if case else None
        message = (
            f"{self.ENTITY}已开始修复；领取已关联交接批 {probe.get('batch')}，"
            f"实际柜位 {probe.get('actual_cabinet')}，实际保管人 {probe.get('custodian')}"
        )
        if probe.get("legacy_ack"):
            message += "（入库旧回执已按实际签收追认保管人与柜位）"
        return ActionOutcome(
            entry, message, ok=True,
            extra={
                "claim": claim,
                "linked_receipt": True,
                "actual_cabinet": probe.get("actual_cabinet"),
                "custodian": probe.get("custodian"),
                "custody": probe.get("custody"),
            },
        )

    def _hold(
        self, entry: dict[str, Any], probe: dict[str, Any], params: dict[str, Any],
    ) -> ActionOutcome:
        """交接未确认：不改状态、不占柜位，只返回可续办的依据。"""
        case = None
        rows = custody.cases()
        if probe.get("batch"):
            case = custody.by_batch(rows, probe["batch"])
        if case is not None and case.get("status") == custody.PENDING:
            custody.record_pending_claim(
                case,
                claimant=custody.operator_of(params, entry.get("修复师")),
                restoration_id=entry["id"],
            )
            probe = {**probe, "resumable": custody.resumable_claim(case, probe.get("reason", "交接未确认"))}
        resumable = bool(probe.get("can_resume", True))
        tail = (
            "已返回可续办依据，交接确认后按同一批号/凭据重试"
            if resumable else "请先完成入库交接，再凭批号/凭据重试"
        )
        return ActionOutcome(
            entry,
            f"{self.ENTITY}暂不能开始修复：{probe.get('reason', '交接未确认')}；{tail}",
            ok=False,
            extra={
                "claim": probe.get("resumable"),
                "resumable": resumable,
                "can_resume": resumable,
                "linked_receipt": False,
                "next_action": probe.get("next_action"),
                "custody": probe.get("custody"),
            },
        )
