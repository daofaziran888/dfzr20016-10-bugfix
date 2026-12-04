/** 工作台的记录、分页结果与操作回执。 */

export type EntryRow = {
  id: number
  status: string
  pending: boolean
  abnormal: boolean
  [field: string]: string | number | boolean | undefined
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

/** 复核回流回执：汇总一次复核确认与其关联的标注样本。 */
export type BackflowReceipt = {
  ok: boolean
  回执编号: string
  幂等键: string
  复核ID: number
  复核编号: string
  回流状态: string
  状态说明: string
  原预测分类: string
  人工判定: string
  修正原因: string
  复核人: string
  负责人: string
  样本: EntryRow | null
  样本ID: number | null
  样本编号: string
  样本状态: string
  错误: string
  可恢复: boolean
  可确认样本: boolean
  来源查询: string
}

export type ActionResult = {
  ok: boolean
  message: string
  entry?: EntryRow | BackflowReceipt | null
}

export type OverviewResult = {
  cards: { label: string; value: number }[]
  modules: { name: string; created: number; pending: number; abnormal: number }[]
}
