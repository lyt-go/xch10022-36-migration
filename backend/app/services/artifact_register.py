"""遗物登记领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

「入库归档」同时承担交接协议：
- 旧客户端只发 {action: "入库归档"}，校验原有字段，返回兼容回执，不补造柜位；
- 新客户端可带交接批号、申报柜位和请求号，同一件遗物的重复/并发请求会
  合并到同一条交接台账记录上，不会多占一个柜位；
- 仓管「仓库接收」提交实际接收凭据后，实际柜位和保管人才生效；
- 修复师「领取签出」只认仓管实际签收的凭据/柜位/交接批。
"""
from __future__ import annotations

from typing import Any

from app.services import custody
from app.services.base import ActionOutcome, BaseModuleService
from app.store import store

INBOUND = "入库归档"

# 旧客户端历史上可用的动作别名，保持原参数校验与回执口径不变。
LEGACY_INBOUND_ACTIONS = {INBOUND, "确认入库"}
RECEIPT_ALIASES = custody.RECEIPT_ACTIONS
CLAIM_ALIASES = custody.CLAIM_ACTIONS | {"登记领取"}


class ArtifactRegisterService(BaseModuleService):
    MODULE = "artifact_register"
    ENTITY = "遗物档案"
    OPERATION_TERM = "确认遗物"
    ACTION_HOLD = None
    LIST_FIELDS = ["遗物编号", "出土地点", "出土层位", "遗物类型", "器物名称", "完整程度", "登记人", "备注说明"]
    REQUIRED_FIELDS = ["遗物编号", "出土地点", "出土层位"]
    STATUS_ORDER = ["待登记", "已登记", "已清洗", "已入库"]
    ACTION_RULES = {
        "确认遗物": "已登记",
        "清洗登记": "已清洗",
        "入库归档": "已入库",
        "仓库接收": "已入库",
        "领取签出": "已入库",
    }
    NEGATIVE_ACTIONS = []

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        entry = super().get_entry(entry_id)
        if entry is not None:
            case = custody.latest(custody.cases(), entry_id)
            if case is not None:
                entry = {**entry, "custody": custody.summary(case)}
        return entry

    # ---- 交接/领取的独立入口：动作协议之外，也允许按批号/凭据提交 ----
    def entry_for_custody(self, params: dict[str, Any]) -> int | None:
        rows = custody.cases()
        case = custody.find_case(
            rows,
            batch=custody.batch_of(params),
            credential=custody.credential_of(params),
            cabinet=custody.cabinet_of(params),
        )
        if case is None or not case.get("artifact_record_id"):
            return None
        return int(case["artifact_record_id"])

    def receive(self, entry_id: int | None, params: dict[str, Any]) -> ActionOutcome:
        if entry_id is None:
            entry_id = self.entry_for_custody(params)
            if entry_id is None:
                return ActionOutcome(
                    None,
                    "没有找到对应的入库交接记录，无法提交接收凭据",
                    ok=False,
                )
        return self.run_action(entry_id, "仓库接收", params=params)

    def claim_action(self, entry_id: int | None, params: dict[str, Any]) -> ActionOutcome:
        if entry_id is None:
            entry_id = self.entry_for_custody(params)
            if entry_id is None:
                return ActionOutcome(
                    None,
                    "没有找到对应的入库交接记录，无法办理领取",
                    ok=False,
                    extra={"claim": custody.orphan_claim(
                        str(params.get("遗物编号") or ""),
                        custody.batch_of(params),
                        "交接批或接收凭据没有入库交接记录",
                    )},
                )
        return self.run_action(entry_id, "领取签出", params=params)

    def custody_view(self, params: dict[str, Any]) -> dict[str, Any]:
        rows = custody.cases()
        batch = custody.batch_of(params)
        credential = custody.credential_of(params)
        cabinet = custody.cabinet_of(params)
        artifact_no = params.get("artifact_no") or params.get("遗物编号")
        artifact_record_id = params.get("artifact_record_id") or params.get("artifact_id")
        selected = rows
        if batch:
            selected = [row for row in selected if custody.same(row.get("batch"), batch)]
        if credential:
            selected = [
                row for row in selected
                if custody.matches_credential(row, credential)
                or (row.get("status") == custody.PENDING and custody.same(row.get("declared_cabinet"), credential))
            ]
        if cabinet:
            selected = [
                row for row in selected
                if custody.same(custody.occupied_cabinet(row), cabinet)
                or custody.same(custody.reserved_cabinet(row), cabinet)
            ]
        if artifact_no:
            selected = [
                row for row in selected
                if custody.same(row.get("artifact_no"), artifact_no)
            ]
        if artifact_record_id:
            selected = [
                row for row in selected
                if str(row.get("artifact_record_id")) == str(artifact_record_id)
            ]
        occupied = sorted(
            value for row in rows if (value := custody.occupied_cabinet(row))
        )
        reserved = sorted(
            value for row in rows if (value := custody.reserved_cabinet(row))
        )
        return {
            "items": [custody.summary(row) for row in selected],
            "total": len(selected),
            "occupied_cabinets": occupied,
            "reserved_cabinets": reserved,
        }

    # ---- 事务范围：入库/接收/领取都要和交接台账一起提交 ----
    def extra_modules(self, context: dict[str, Any], action: str) -> tuple[str, ...]:
        if action in LEGACY_INBOUND_ACTIONS or action in RECEIPT_ALIASES or action in CLAIM_ALIASES:
            return (custody.MODULE, "restoration_record")
        return ()

    def _run_action(
        self,
        entry_id: int,
        action: str,
        context: dict[str, Any] | None = None,
        tx: dict[str, list[dict[str, Any]]] | None = None,
    ) -> ActionOutcome:
        context = context or {}
        if action in RECEIPT_ALIASES:
            return self._receive_receipt(entry_id, action, context)
        if action in CLAIM_ALIASES:
            return self._claim(entry_id, action, context)
        if action in LEGACY_INBOUND_ACTIONS:
            return self._inbound(entry_id, action, context)
        return super()._run_action(entry_id, action, context, tx)

    # ---- 内部辅助 ----
    @staticmethod
    def _inbound_case(
        rows: list[dict[str, Any]], entry_id: int, batch: str | None,
    ) -> dict[str, Any] | None:
        """找到本次入库应归入的台账：优先同批号，其次本件未结台账，最后本件最新一条。"""
        candidate = custody.by_batch(rows, batch) if batch else None
        if candidate is not None and candidate.get("artifact_record_id") in (None, 0):
            return candidate
        active = custody.active(rows, entry_id)
        if active is not None:
            return active
        if candidate is not None and candidate.get("artifact_record_id") == entry_id:
            return candidate
        return custody.latest(rows, entry_id)

    def _entry_or_error(self, entry_id: int) -> tuple[dict[str, Any] | None, ActionOutcome | None]:
        # 必须取事务里的活记录；get_entry 会附加 custody 副本，改它不会写回。
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, ActionOutcome(None, f"{self.ENTITY} {entry_id} 不存在或已归档")
        return entry, None

    @staticmethod
    def _mark_archived(entry: dict[str, Any]) -> None:
        entry["status"] = "已入库"
        entry["pending"] = False
        entry["abnormal"] = False

    def _inbound(
        self, entry_id: int, action: str, params: dict[str, Any],
    ) -> ActionOutcome:
        """入库归档：旧协议只校验 action/id，新协议可带交接批号与柜位。"""
        entry, error = self._entry_or_error(entry_id)
        if error:
            return error

        artifact_no = str(entry.get("遗物编号") or "")
        batch = custody.batch_of(params)
        declared = custody.cabinet_of(params)
        request_id = custody.request_of(params)
        source = custody.source_of(params)
        actor = custody.operator_of(params, entry.get("登记人"))
        legacy = batch is None and declared is None

        rows = custody.cases()
        # 幂等：同一请求号已经处理过，直接回执，不重复登记交接批。
        if request_id:
            for row in rows:
                if request_id in row.get("request_ids", []):
                    self._mark_archived(entry)
                    return self._ack(
                        entry, row, action, legacy=False, idempotent=True,
                        message=f"{self.ENTITY}已入库（请求 {request_id} 已处理，未重复占用柜位）",
                    )

        # 同一件遗物的入库请求都落到同一条台账上；已领取的台账也要找得到，
        # 否则重送同批会另开一条记录、再占一个柜位。
        case = self._inbound_case(rows, entry_id, batch)

        if case is not None and case.get("status") == custody.CLAIMED:
            # 已领取：迟到的同批请求只做回执，不再改台账。
            if request_id and request_id not in case.get("request_ids", []):
                case.setdefault("request_ids", []).append(request_id)
            custody.event(case, "inbound_after_claim", actor, {"source": source, "legacy": legacy})
            custody.touch(case)
            self._mark_archived(entry)
            return self._ack(
                entry, case, action, legacy=legacy,
                message=(
                    f"遗物档案已入库；交接批 {case.get('batch')} 已由 "
                    f"{case.get('claimed_by')} 领取，未重复占用柜位"
                ),
            )

        if case is not None and case.get("status") == custody.RECEIVED:
            # 仓管已签收：迟到的客户端请求只做追认，实际柜位不为旧回执让路。
            case.setdefault("inbound_sources", [])
            if source not in case["inbound_sources"]:
                case["inbound_sources"].append(source)
            if request_id and request_id not in case.get("request_ids", []):
                case.setdefault("request_ids", []).append(request_id)
            custody.event(case, "inbound_late_ack", actor, {
                "source": source, "legacy": legacy, "declared_cabinet": declared,
                "known_by_receipt": bool(case.get("legacy_ack")),
            })
            custody.touch(case)
            self._mark_archived(entry)
            if legacy:
                return self._ack(
                    entry, case, action, legacy=True,
                    message="遗物档案已入库；仓库已按实际签收柜位登记，旧回执仅作兼容确认",
                )
            return self._ack(
                entry, case, action, legacy=False,
                message=(
                    f"遗物档案已入库；交接批 {case.get('batch')} 已由仓管签收，"
                    f"实际柜位 {case.get('actual_cabinet')}，申报柜位 {declared} 未占用"
                ),
            )

        if case is None:
            # 交接批号是全库唯一的：同一批号不能挂在两件遗物上。
            if batch:
                other = custody.by_batch(rows, batch)
                if other is not None and other.get("artifact_record_id") not in (None, 0, entry_id):
                    return ActionOutcome(
                        None,
                        f"交接批 {batch} 已属于遗物 {other.get('artifact_no')}，不能登记给 {artifact_no}",
                        ok=False,
                    )
            # 首次入库：旧客户端不写柜位（declared_cabinet 保持 None），
            # 新客户端申报的柜位要检查当前占用。
            if declared:
                owner = custody.cabinet_owner(rows, declared)
                if owner is not None:
                    return ActionOutcome(
                        None,
                        f"柜位 {declared} 已被遗物 {owner.get('artifact_no')} 占用，入库未登记",
                        ok=False,
                    )
            case = custody.new_case(
                rows,
                artifact_id=entry_id,
                artifact_no=artifact_no,
                batch=batch,
                declared_cabinet=declared,
                actor=actor,
                source=source,
                request_id=request_id,
                legacy=legacy,
            )
            self._mark_archived(entry)
            if legacy:
                return self._ack(
                    entry, case, action, legacy=True,
                    message="遗物档案已入库（兼容旧回执：本次未申报柜位，待仓库接收时核对实际柜位）",
                )
            return self._ack(
                entry, case, action, legacy=False,
                message=(
                    f"遗物档案已入库；交接批 {batch or '未提供'} 申报柜位 "
                    f"{declared or '未提供'}，待仓管接收确认"
                ),
            )

        # 已有一条待接收台账：另一客户端几乎同时到达。
        if case.get("status") == custody.PENDING and case.get("artifact_record_id") in (None, 0) and batch \
                and custody.same(batch, case.get("batch")):
            # 仓管先凭批号登记了接收凭据，手持终端的入库请求这才到达：
            # 认领这条台账并补上遗物绑定，不另建台账、不另占柜位。
            case["artifact_record_id"] = entry_id
            case["artifact_no"] = artifact_no
            if declared and not case.get("declared_cabinet"):
                case["declared_cabinet"] = declared
            case["legacy_ack"] = bool(case.get("legacy_ack")) or legacy
            case.setdefault("inbound_sources", [])
            if source not in case["inbound_sources"]:
                case["inbound_sources"].append(source)
            if request_id and request_id not in case.setdefault("request_ids", []):
                case["request_ids"].append(request_id)
            custody.event(case, "inbound_adopted_receipt", actor, {
                "source": source, "batch": batch, "cabinet": declared,
            })
            custody.touch(case)
            self._mark_archived(entry)
            return self._ack(
                entry, case, action, legacy=legacy,
                message=(
                    f"遗物档案已入库；已归入仓管预登记的交接批 {batch}，"
                    "实际柜位以接收凭据为准"
                ),
            )

        if batch and case.get("batch") and not custody.same(batch, case.get("batch")):
            return ActionOutcome(
                None,
                f"遗物 {artifact_no} 已有交接批 {case.get('batch')} 待接收，"
                f"交接批 {batch} 不能覆盖，未登记",
                ok=False,
            )
        if declared and case.get("declared_cabinet") and not custody.same(declared, case.get("declared_cabinet")):
            return ActionOutcome(
                None,
                f"遗物 {artifact_no} 本次已申报柜位 {case.get('declared_cabinet')}，"
                f"申报柜位 {declared} 不一致，未登记",
                ok=False,
            )
        if declared and not case.get("declared_cabinet"):
            owner = custody.cabinet_owner(rows, declared, exclude_id=case.get("id"))
            if owner is not None and not custody.same(owner.get("artifact_no"), artifact_no):
                return ActionOutcome(
                    None,
                    f"柜位 {declared} 已被遗物 {owner.get('artifact_no')} 占用，入库未登记",
                    ok=False,
                )
            case["declared_cabinet"] = declared
        if batch and not case.get("batch"):
            case["batch"] = batch
        if source not in case.setdefault("inbound_sources", []):
            case["inbound_sources"].append(source)
        if request_id and request_id not in case.setdefault("request_ids", []):
            case["request_ids"].append(request_id)
        case["legacy_ack"] = bool(case.get("legacy_ack")) or legacy
        custody.event(case, "inbound_merged", actor, {
            "source": source, "batch": batch, "cabinet": declared, "legacy": legacy,
        })
        custody.touch(case)
        self._mark_archived(entry)
        return self._ack(
            entry, case, action, legacy=legacy,
            message=(
                "遗物档案已入库；同一件遗物的入库请求已合并，"
                f"未重复占用柜位（当前交接批 {case.get('batch') or '未提供'}）"
            ),
        )

    @staticmethod
    def _snapshot(entry: dict[str, Any], case: dict[str, Any]) -> dict[str, Any]:
        """回执里的条目副本：带上交接摘要，避免调用方误改事务里的活记录。"""
        return {**entry, "custody": custody.summary(case)}

    def _ack(
        self,
        entry: dict[str, Any],
        case: dict[str, Any],
        action: str,
        *,
        legacy: bool,
        message: str,
        idempotent: bool = False,
    ) -> ActionOutcome:
        # entry 是事务里的活记录（状态已写回）；回执里再拼一份带 custody 的副本，
        # 客户端拿到回执就能核对柜位，但不影响已提交的状态。
        entry_view = {**entry, "custody": custody.summary(case)}
        extra = {
            "receipt": {
                "ok": True,
                "message": message,
                "entry": entry_view,
                "compatible": True,
                "legacy": legacy,
                "idempotent": idempotent,
                "custody": custody.summary(case),
            },
            "compatible_receipt": {
                "ok": True,
                "message": message,
                "entry": entry_view,
                "legacy": legacy,
            },
            "custody": custody.summary(case),
            "cabinet_occupied": custody.occupied_cabinet(case),
        }
        return ActionOutcome(entry_view, message, ok=True, extra=extra)

    def _receive_receipt(
        self, entry_id: int, action: str, params: dict[str, Any],
    ) -> ActionOutcome:
        """仓管提交实际接收凭据：实际柜位、保管人此时才落定。"""
        entry, error = self._entry_or_error(entry_id)
        if error:
            return error
        batch = custody.batch_of(params)
        cabinet = custody.cabinet_of(params)
        credential = custody.credential_of(params)
        custodian = custody.operator_of(params, entry.get("登记人"))
        request_id = custody.request_of(params)
        rows = custody.cases()
        case = custody.by_batch(rows, batch) or custody.active(rows, entry_id)

        if case is None:
            if batch:
                other = custody.by_batch(rows, batch)
                if other is not None:
                    return ActionOutcome(
                        None,
                        f"交接批 {batch} 已属于遗物 {other.get('artifact_no')}，不能签收给 "
                        f"{entry.get('遗物编号')}",
                        ok=False,
                    )
                # 仓管凭交接批先行签收：手持终端的入库请求可能还压在网络上，
                # 但实际接收凭据已经能确认这批交接。台账按批号建立，
                # 遗物档案的入库状态等该件自己的入库请求到达时再改。
                case = custody.new_case(
                    rows,
                    artifact_id=entry_id,
                    artifact_no=str(entry.get("遗物编号") or ""),
                    batch=batch,
                    declared_cabinet=None,
                    actor=custodian,
                    source="仓库签收",
                    request_id=request_id,
                    legacy=False,
                )
                custody.event(case, "receipt_before_inbound", custodian, {"batch": batch})
                entry_was_already = False
            else:
                return ActionOutcome(
                    None,
                    f"遗物 {entry.get('遗物编号')} 尚未办理入库归档，且未提供交接批号，无法提交接收凭据",
                    ok=False,
                )
        else:
            entry_was_already = entry.get("status") == "已入库"
        if batch and not custody.same(batch, case.get("batch")):
            if case.get("status") == custody.PENDING and not case.get("batch"):
                # 旧工作台先到、只建了无批号台账；手持终端随后（或仓管）
                # 带批号到达时补上批号，不另开一条交接记录。
                case["batch"] = batch
            else:
                return ActionOutcome(
                    None,
                    f"交接批 {batch} 与在案交接批 {case.get('batch')} 不一致，接收凭据未登记",
                    ok=False,
                )
        if not cabinet:
            return ActionOutcome(
                None, "缺少实际柜位，仓库接收凭据未登记", ok=False,
            )
        if request_id and request_id in case.get("request_ids", []):
            return ActionOutcome(
                self._snapshot(entry, case), f"请求 {request_id} 已处理，接收凭据未重复登记",
                ok=True, extra={"receipt": custody.receipt_view(case), "custody": custody.summary(case)},
            )

        if case.get("status") == custody.RECEIVED:
            if custody.same(cabinet, case.get("actual_cabinet")):
                # 重复提交同一接收凭据：幂等，不新增占用，也不会让旧客户端另占柜位。
                if entry.get("status") == "已入库" or case.get("artifact_record_id") == entry_id:
                    self._mark_archived(entry)
                return ActionOutcome(
                    self._snapshot(entry, case),
                    f"交接批 {case.get('batch')} 已按柜位 {case.get('actual_cabinet')} 签收，重复提交未新增占用",
                    ok=True,
                    extra={"receipt": custody.receipt_view(case), "custody": custody.summary(case),
                           "idempotent": True},
                )
            return ActionOutcome(
                None,
                f"交接批 {case.get('batch')} 已按柜位 {case.get('actual_cabinet')} 签收，"
                f"不能改记为柜位 {cabinet}",
                ok=False,
            )
        if case.get("status") == custody.CLAIMED:
            return ActionOutcome(
                None, f"交接批 {case.get('batch')} 已领取，不能再签收", ok=False,
            )

        owner = custody.cabinet_owner(rows, cabinet, exclude_id=case.get("id"))
        if owner is not None:
            return ActionOutcome(
                None,
                f"实际柜位 {cabinet} 已被遗物 {owner.get('artifact_no')} 占用，签收未登记",
                ok=False,
            )

        if credential:
            for other in rows:
                if other.get("id") != case.get("id") and custody.same(other.get("receipt_no"), credential):
                    return ActionOutcome(
                        None, f"接收凭据 {credential} 已被其他交接批使用", ok=False,
                    )

        case["actual_cabinet"] = cabinet
        case["receipt_no"] = credential or f"RCV-{case['id']:04d}"
        case["received_by"] = custodian
        case["received_at"] = custody.now()
        case["status"] = custody.RECEIVED
        if request_id and request_id not in case.setdefault("request_ids", []):
            case["request_ids"].append(request_id)
        custody.event(case, "received", custodian, {
            "cabinet": cabinet, "credential": case["receipt_no"],
        })
        custody.touch(case)
        # 只有遗物档案原本已入库（旧回执或新入库请求已到）才改它的状态；
        # 仓管先行签收的台账等该件的入库请求到达时再归档。
        if entry_was_already:
            self._mark_archived(entry)

        entry_view = self._snapshot(entry, case)
        extra = {
            "receipt": custody.receipt_view(case),
            "custody": custody.summary(case),
            "cabinet_occupied": cabinet,
        }
        pending = case.get("pending_claim")
        if pending:
            extra["resumable_claim"] = {
                **case["pending_claim"],
                "can_resume": True,
                "next_action": "交接已确认，可按同一凭据重新提交「开始修复」或「办理领取」",
            }
        if not entry_was_already:
            # 仓管先行签收：凭据已生效，但该件的入库请求尚未到达，
            # 回执要说明还差哪一步，不能假装已经入库。
            extra["awaiting_inbound"] = True
            extra["next_action"] = "等待该件交接批的入库请求到达，档案将按本次实际柜位归档"
            return ActionOutcome(
                entry_view,
                f"交接批 {case.get('batch')} 的接收凭据已登记，实际柜位 {cabinet}，"
                "该件入库请求尚未到达，凭据已可用于后续领取核对",
                ok=True, extra=extra,
            )
        return ActionOutcome(
            entry_view,
            f"交接批 {case.get('batch') or '（未编号）'} 已签收，实际柜位 {cabinet}，凭据 {case['receipt_no']}",
            ok=True, extra=extra,
        )

    def _resolve_claim_case(
        self, entry_id: int, params: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str | None]:
        rows = custody.cases()
        batch = custody.batch_of(params)
        credential = custody.credential_of(params)
        cabinet = custody.cabinet_of(params)
        if not (batch or credential or cabinet):
            return None, "缺少交接批号或接收凭据，无法办理领取"
        case = custody.find_case(rows, batch=batch, credential=credential, cabinet=cabinet)
        if case is None:
            if batch:
                return None, f"交接批 {batch} 没有入库交接记录，不能据此领取"
            if credential:
                return None, f"凭据 {credential} 不是任何接收凭据，不能据此领取"
            return None, f"柜位 {cabinet} 没有接收记录，不能据此领取"
        bound = case.get("artifact_record_id")
        if bound not in (None, 0) and bound != entry_id:
            label = "交接批" if batch else ("凭据" if credential else "柜位")
            value = batch or credential or cabinet
            return None, (
                f"{label} {value} 属于遗物 {case.get('artifact_no')}，"
                "不能用于本件领取"
            )
        return case, None

    def _claim(
        self, entry_id: int, action: str, params: dict[str, Any],
    ) -> ActionOutcome:
        """凭仓管实际签收的交接批/凭据办理领取。"""
        entry, error = self._entry_or_error(entry_id)
        if error:
            return error
        claimant = custody.operator_of(params, entry.get("登记人"))
        claim_case, reason = self._resolve_claim_case(entry_id, params)

        if claim_case is None:
            return ActionOutcome(
                None, reason or "无法核对接收凭据",
                ok=False, extra={"claim": custody.orphan_claim(
                    str(entry.get("遗物编号") or ""), custody.batch_of(params),
                    reason or "无法核对接收凭据")},
            )

        if claim_case.get("status") == custody.CLAIMED:
            if custody.same(claim_case.get("claimed_by"), claimant):
                return ActionOutcome(
                    self._snapshot(entry, claim_case),
                    f"交接批 {claim_case.get('batch')} 已由 {claimant} 领取，本次为重复领取确认",
                    ok=True,
                    extra={"claim": custody.claim_view(claim_case, idempotent=True),
                           "custody": custody.summary(claim_case)},
                )
            return ActionOutcome(
                None,
                f"交接批 {claim_case.get('batch')} 已由 {claim_case.get('claimed_by')} 领取，"
                f"{claimant} 不能重复签出",
                ok=False,
                extra={"claim": custody.claim_view(claim_case)},
            )

        if claim_case.get("status") != custody.RECEIVED:
            # 交接还没被仓管确认：登记一个待续办申请，返回可续办的依据，
            # 不占用柜位、不改变入库状态。
            custody.record_pending_claim(
                claim_case, claimant=claimant, restoration_id=None,
            )
            return ActionOutcome(
                self._snapshot(entry, claim_case),
                f"交接批 {claim_case.get('batch') or '（未编号）'} 尚未由仓管签收，"
                "领取申请已登记，可待接收凭据提交后续办",
                ok=False,
                extra={
                    "claim": custody.resumable_claim(claim_case, "交接未确认"),
                    "resumable": True,
                    "can_resume": True,
                    "custody": custody.summary(claim_case),
                },
            )

        claim_case["status"] = custody.CLAIMED
        claim_case["claimed_by"] = claimant
        claim_case["claimed_at"] = custody.now()
        claim_case["pending_claim"] = None
        if params.get("restoration_record_id"):
            try:
                claim_case["restoration_record_id"] = int(params["restoration_record_id"])
            except (TypeError, ValueError):
                pass
        custody.event(claim_case, "claimed", claimant, {
            "cabinet": claim_case.get("actual_cabinet"),
            "credential": claim_case.get("receipt_no"),
            "legacy_receipt": claim_case.get("legacy_ack"),
        })
        custody.touch(claim_case)
        message = (
            f"遗物 {entry.get('遗物编号')} 已由 {claimant} 领取；"
            f"实际柜位 {claim_case.get('actual_cabinet')}，"
            f"实际保管人 {claim_case.get('received_by')}"
        )
        if claim_case.get("legacy_ack"):
            message += "（本次入库曾由旧工作台回执成功，已按仓管签收追认实际保管人和柜位）"
        return ActionOutcome(
            self._snapshot(entry, claim_case), message, ok=True,
            extra={"claim": custody.claim_view(claim_case), "custody": custody.summary(claim_case)},
        )

    # ---- 供文物修复读取 ----
    def custody_probe(
        self, entry_id: int, params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        params = params or {}
        rows = custody.cases()
        batch = custody.batch_of(params)
        credential = custody.credential_of(params)
        cabinet = custody.cabinet_of(params)
        case = custody.find_case(
            rows, batch=batch, credential=credential, cabinet=cabinet,
            artifact_id=None if (batch or credential or cabinet) else entry_id,
        )

        if case is None:
            return {
                "linked": False,
                "can_start": False,
                "status": None,
                "artifact_record_id": entry_id,
                "reason": "该遗物没有入库交接记录，无法关联仓库签收",
                "next_action": "先办理入库归档并提交交接批号",
            }
        bound = case.get("artifact_record_id")
        if bound not in (None, 0) and bound != entry_id:
            return {
                "linked": False,
                "can_start": False,
                "status": case.get("status"),
                "artifact_record_id": entry_id,
                "reason": f"交接批 {case.get('batch')} 属于遗物 {case.get('artifact_no')}",
                "next_action": "换用本件遗物对应的交接批或接收凭据",
            }
        linked = bool(case.get("receipt_no") and case.get("actual_cabinet"))
        result = {
            "linked": linked,
            "can_start": linked,
            "can_start_restoration": linked and case.get("status") == custody.RECEIVED,
            "status": case.get("status"),
            "artifact_record_id": entry_id,
            "batch": case.get("batch"),
            "receipt_no": case.get("receipt_no"),
            "actual_cabinet": case.get("actual_cabinet"),
            "custodian": case.get("received_by"),
            "claimed_by": case.get("claimed_by"),
            "legacy_ack": case.get("legacy_ack", False),
            "custody": custody.summary(case),
        }
        if not linked:
            result["reason"] = "交接尚未由仓管签收，领取请求无法关联实际仓库签收"
            result["resumable"] = custody.resumable_claim(case, "交接未确认")
            result["can_resume"] = True
            result["next_action"] = result["resumable"]["next_action"]
        elif case.get("status") == custody.CLAIMED:
            result["reason"] = f"已由 {case.get('claimed_by')} 领取"
            result["next_action"] = "无需重复领取；如需修复请直接使用已领取记录"
        return result

    def domain_snapshot(self) -> dict[str, Any]:
        snapshot = super().domain_snapshot()
        rows = custody.cases()
        snapshot["custody"] = {
            "pending": sum(1 for row in rows if row.get("status") == custody.PENDING),
            "received": sum(1 for row in rows if row.get("status") == custody.RECEIVED),
            "claimed": sum(1 for row in rows if row.get("status") == custody.CLAIMED),
            "occupied_cabinets": sorted(
                value for row in rows if (value := custody.occupied_cabinet(row))
            ),
        }
        return snapshot
