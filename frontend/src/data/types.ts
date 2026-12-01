/** 工作台的记录、分页结果与操作回执。 */

export type EntryRow = {
  id: number
  status: string
  pending: boolean
  abnormal: boolean
  [field: string]: string | number | boolean
}

export type ModuleMeta = {
  key: string
  name: string
  entity: string
  desc: string
  fields: string[]
  statuses: string[]
  actions: string[]
  actionTargets: Record<string, string>
  hold?: { action: string; source: string; match_field: string; source_status: string; message: string } | null
  metrics: string[]
}

export type PageResult = {
  items: EntryRow[]
  total: number
  page: number
  size: number
}

export type ActionResult = {
  ok: boolean
  message: string
  // 交接/领取协议新增的可选上下文；旧调用只有 ok 和 message。
  entry?: EntryRow
  receipt?: { receipt_no: string | null; batch: string | null; cabinet: string | null; custodian: string | null }
  claim?: { status: string | null; actual_cabinet: string | null; custodian: string | null; linked_receipt: boolean }
  custody?: { batch: string | null; actual_cabinet: string | null; status: string | null } | null
  can_resume?: boolean
  linked_receipt?: boolean
  next_action?: string
}

export type OverviewResult = {
  cards: { label: string; value: number }[]
  modules: { name: string; created: number; pending: number; abnormal: number }[]
}
