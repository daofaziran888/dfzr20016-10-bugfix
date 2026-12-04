import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, BackflowReceipt, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
  source?: string,
): Promise<PageResult> {
  const query = new URLSearchParams(filters)
  query.set('size', '200')
  if (source && source.trim()) query.set('source', source.trim())
  const items: EntryRow[] = []
  for (let page = 1; ; page++) {
    query.set('page', String(page))
    const response = await request(`/api/${key}?${query}`)
    if (!response.ok) throw new Error('业务数据读取失败')
    const result: PageResult = await response.json()
    items.push(...result.items)
    if (!result.items.length || items.length >= result.total) {
      return { ...result, items, total: items.length }
    }
  }
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
  idempotencyKey?: string,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action, idempotency_key: idempotencyKey ?? null }),
  })
  return await response.json()
}

/** 读取人工复核的复核回流回执（改判内容、回流状态、关联标注样本与来历）。 */
export async function getBackflowReceipt(reviewId: number): Promise<BackflowReceipt> {
  const response = await request(`/api/human_review/${reviewId}/backflow`)
  if (!response.ok) throw new Error('复核回流回执读取失败')
  return (await response.json()) as BackflowReceipt
}

/** 凭回执幂等续做/恢复回流：补写缺失样本或核对已有样本，重复调用不新增样本。 */
export async function recoverBackflow(reviewId: number): Promise<ActionResult & { entry?: BackflowReceipt }> {
  const response = await request(`/api/human_review/${reviewId}/backflow/recover`, {
    method: 'POST',
    body: JSON.stringify({}),
  })
  return (await response.json()) as ActionResult & { entry?: BackflowReceipt }
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}
