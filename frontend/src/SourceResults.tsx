import { Download } from 'lucide-react'
import { useState } from 'react'
import { download } from './api'

export type SourceSelection = { batch_id: string; row_ids: number[] }

export type SearchRow = {
  id: number; source: string; title: string; url: string; published: string
  summary: string; desktop_required: boolean
}
export type Batch = {
  id: string; state: 'running' | 'completed' | 'failed'; completed: number; total: number
  rows?: SearchRow[]; matched?: number; undated?: number; failed_domains?: string[]
  failed_requests?: number; capped_requests?: number; error?: string; index_error?: string
  native_reports?: {
    source: string; keyword: string; pages: number; matched: number; oldest?: string; oldest_observed?: string
    undated?: number; limited?: boolean; error?: string
  }[]
}

const pageSize = 20
const jobLimit = 100

export function SourceResults({ batch, disabled, onUse, showExport = true }: {
  batch: Batch; disabled: boolean; onUse: (selection: SourceSelection) => void; showExport?: boolean
}) {
  const [selected, setSelected] = useState(new Set<number>())
  const [page, setPage] = useState(0)
  const [exporting, setExporting] = useState(false)
  const [exportError, setExportError] = useState('')
  const rows = batch?.rows ?? []
  const available = rows.filter(row => !row.desktop_required)
  const pageCount = Math.ceil(rows.length / pageSize)
  const busy = batch.state === 'running'

  async function exportBatch() {
    setExporting(true)
    setExportError('')
    try {
      await download(`/source-search/${batch.id}/export`, `原始底表-${batch.id.slice(0, 8)}.xlsx`)
    } catch (problem) {
      setExportError((problem as Error).message)
    } finally {
      setExporting(false)
    }
  }

  if (batch.state === 'running') {
    return <div role="status" className="stack search-progress">
      <span>已处理 {batch.completed} / {batch.total} 个查询</span>
      <progress aria-label="查询进度" value={batch.completed} max={batch.total} />
    </div>
  }
  return <section className="stack" aria-label="帖子检索结果">
    {batch.error && <p className="error" role="alert">{batch.error}</p>}
    {exportError && <p className="error" role="alert">{exportError}</p>}
    {batch.index_error && batch.index_error !== batch.error && <p className="notice">{batch.index_error}</p>}
    {Boolean(batch.native_reports?.length) && <div className="notice">
      <ul>
        {batch.native_reports?.map(report => <li key={JSON.stringify([report.source, report.keyword])}>
          <strong>{report.source} · {report.keyword}</strong>
          {report.pages > 0 && ` · 读取 ${report.pages} 批，区间内命中 ${report.matched} 条`}
          {report.oldest && `，最早命中 ${report.oldest}`}
          {report.oldest_observed && report.oldest_observed !== report.oldest &&
            ` · 最早读到 ${report.oldest_observed}`}
          {Boolean(report.undated) && ` · 排除 ${report.undated} 条日期无法确认的结果`}
          {report.limited && ' · 达到本次取数上限'}
          {report.error && ` · ${report.error}`}
        </li>)}
      </ul>
    </div>}
    {batch.state === 'completed' && !rows.length && <p className="empty" role="status">这个范围内没有符合条件的帖子。</p>}
    {Boolean(batch.failed_requests) && <details className="notice">
      <summary>{batch.failed_requests} 个查询失败，域名可展开查看</summary>
      <p>{batch.failed_domains?.join('、')}</p>
    </details>}
    {Boolean(batch.undated || batch.capped_requests) && <p className="muted">
      {Boolean(batch.undated) && `排除了 ${batch.undated} 个日期未知的结果。 `}
      {Boolean(batch.capped_requests) && `${batch.capped_requests} 个查询达到搜索接口的返回上限。`}
    </p>}
    {rows.length > 0 && <>
      <div className="action-row submit">
        <p role="status"><strong>{rows.length} 篇帖子</strong>
          {batch.matched && batch.matched > rows.length ? ` · 从 ${batch.matched} 篇中保留最近发布的帖子` : ''}
        </p>
        {showExport && <button type="button" className="button search-export" disabled={exporting}
          onClick={() => void exportBatch()}>
          <Download size={16} aria-hidden="true" />{exporting ? '正在导出…' : '导出本批 Excel'}</button>}
      </div>
      <div className="action-row">
        <button type="button" className="button" disabled={!available.length || busy || disabled}
          onClick={() => setSelected(new Set(available.slice(0, jobLimit).map(row => row.id)))}>
          {available.length > jobLimit ? '选择前 100 篇可采集帖子' : '选择全部可采集帖子'}
        </button>
        <button type="button" className="button quiet" disabled={!selected.size || busy || disabled}
          onClick={() => setSelected(new Set())}>取消选择</button>
        <button type="button" className="button primary" disabled={!selected.size || busy || disabled}
          onClick={() => onUse({ batch_id: batch.id, row_ids: [...selected] })}>将所选 {selected.size} 篇用作任务输入</button>
      </div>
      {available.length < rows.length && <p className="notice">微信来源可随底表导出，评论采集需在微信桌面端运行。</p>}
      <ul className="search-results">
        {rows.slice(page * pageSize, (page + 1) * pageSize).map(row => <li key={row.id}>
          <label className="check search-post">
            <input type="checkbox" checked={selected.has(row.id)}
              disabled={row.desktop_required || (!selected.has(row.id) && selected.size >= jobLimit) || busy || disabled}
              onChange={event => setSelected(previous => {
                const next = new Set(previous)
                if (event.target.checked) next.add(row.id)
                else next.delete(row.id)
                return next
              })} />
            <span>{row.title}</span>
          </label>
          <p className="muted">{row.source} · {row.published.slice(0, 10)}</p>
          {row.summary && <p className="search-excerpt">{row.summary}</p>}
          <a className="source" href={row.url} target="_blank" rel="noreferrer">查看原帖</a>
        </li>)}
      </ul>
      {pageCount > 1 && <div className="action-row">
        <button type="button" className="button" disabled={page === 0} onClick={() => setPage(page - 1)}>上一页</button>
        <span className="muted" role="status">第 {page + 1} / {pageCount} 页</span>
        <button type="button" className="button" disabled={page + 1 === pageCount} onClick={() => setPage(page + 1)}>下一页</button>
      </div>}
    </>}
  </section>
}
