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
}

export type CoverageSpan = {
  起点: string
  终点: string
  长度: number
}

export type CoverageReport = {
  路段编号: string
  方向: string
  应测长度: number
  有效覆盖长度: number
  缺口长度: number
  缺口区间: CoverageSpan[]
  连续覆盖: boolean
  可签字: boolean
  补测回执编号?: string
  回执状态?: string
  签字要求?: string
  [key: string]: unknown
}

export type OverviewResult = {
  cards: { label: string; value: number }[]
  modules: { name: string; created: number; pending: number; abnormal: number }[]
}
