import { Search } from 'lucide-react'
import { useEffect, useState } from 'react'
import { api } from './api'
import { SourceResults, type Batch, type SourceSelection } from './SourceResults'

type SearchOptions = {
  platforms: string[]; native_platforms: string[]; index_supplement_platforms: string[]
}

export type { SourceSelection, Batch } from './SourceResults'

export function SourceSearchPanel({ disabled, onUse }: {
  disabled: boolean; onUse: (selection: SourceSelection) => void
}) {
  const [open, setOpen] = useState(false)
  const [options, setOptions] = useState<SearchOptions | null>(null)
  const [platforms, setPlatforms] = useState(new Set<string>())
  const [keywords, setKeywords] = useState('')
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [limit, setLimit] = useState(300)
  const [batch, setBatch] = useState<Batch | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')
  const pendingId = batch?.state === 'running' ? batch.id : null
  const busy = submitting || Boolean(pendingId)
  const datesReversed = Boolean(start && end && start > end)
  const terms = [...new Set(keywords.split('\n').map(term => term.trim()).filter(Boolean))]
  const invalidTerms = terms.length > 4 || terms.some(term => Array.from(term).length > 40 || term.includes('"'))
  const nativeSelected = options?.native_platforms.filter(name => platforms.has(name)) ?? []

  useEffect(() => {
    if (!open || options) return
    const controller = new AbortController()
    api<SearchOptions>('/source-search', undefined, controller.signal).then(value => {
      setError('')
      setOptions(value)
      setPlatforms(new Set(value.platforms))
    }).catch(problem => { if (!controller.signal.aborted) setError(problem.message) })
    return () => controller.abort()
  }, [open, options])

  useEffect(() => {
    if (!pendingId) return
    const controller = new AbortController()
    let timeout: ReturnType<typeof setTimeout>
    async function poll() {
      try {
        const next = await api<Batch>(`/source-search/${pendingId}`, undefined, controller.signal)
        if (controller.signal.aborted) return
        setBatch(next)
        setError('')
        if (next.state === 'running') timeout = setTimeout(() => void poll(), 1200)
      } catch (problem) {
        if (controller.signal.aborted) return
        setError((problem as Error).message)
        timeout = setTimeout(() => void poll(), 3000)
      }
    }
    void poll()
    return () => { controller.abort(); clearTimeout(timeout) }
  }, [pendingId])

  async function search() {
    setError('')
    setSubmitting(true)
    try {
      const next = await api<Batch>('/source-search', { keywords: terms, platforms: [...platforms], start, end, limit })
      setBatch(next)
    } catch (problem) { setError((problem as Error).message) }
    finally { setSubmitting(false) }
  }

  return <details className="panel source-search" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="source-search-heading">检索帖子并生成底表</summary>
    <div className="panel-body stack">
      <form className="stack" onSubmit={event => { event.preventDefault(); void search() }}>
        <fieldset className="stack search-fields" disabled={busy || disabled}>
          <label>关键词
            <textarea required rows={2} maxLength={164} value={keywords} aria-describedby="keyword-hint"
              aria-invalid={invalidTerms} onChange={event => setKeywords(event.target.value)} placeholder="例如，青禾酒店" />
            <small id="keyword-hint" className={invalidTerms ? 'error' : 'muted'}>
              每行一个，每条最多 40 字，最多 4 条。命中任一关键词即保留。
            </small>
          </label>
          <div className="form-row">
            <label>开始日期<input type="date" required min="1900-01-01" max={end || '9999-12-30'} value={start}
              onChange={event => setStart(event.target.value)} /></label>
            <label>结束日期<input type="date" required min={start || '1900-01-01'} max="9999-12-30" value={end}
              aria-invalid={datesReversed} onChange={event => setEnd(event.target.value)} /></label>
          </div>
          {datesReversed && <p className="error" role="alert">结束日期须晚于或等于开始日期。</p>}
          <p className="muted">按北京时间的发布日期筛选，包含起止当天。</p>
          {options && <details className="search-platforms">
            <summary>来源网站 · 已选 {platforms.size} / {options.platforms.length}</summary>
            <div className="action-row">
              <button type="button" className="button" onClick={() => setPlatforms(new Set(options.platforms))}>全选来源</button>
              <button type="button" className="button quiet" onClick={() => setPlatforms(new Set())}>清空</button>
            </div>
            <div className="search-platform-grid">{options.platforms.map(name => <label className="check" key={name}>
              <input type="checkbox" checked={platforms.has(name)} onChange={event => setPlatforms(previous => {
                const next = new Set(previous)
                if (event.target.checked) next.add(name)
                else next.delete(name)
                return next
              })} />{name}
            </label>)}</div>
          </details>}
          <div className="action-row search-start">
            <label>最多保留<input type="number" required min={1} max={1000} value={limit || ''}
              onChange={event => setLimit(event.target.valueAsNumber)} /></label>
            <button type="submit" className="button primary" disabled={!platforms.size ||
              !terms.length || invalidTerms || datesReversed}>
              <Search size={16} aria-hidden="true" />{busy ? '检索中…' : '开始检索'}
            </button>
          </div>
        </fieldset>
        {options && <p className="muted">
          {options.native_platforms.join('、')}支持站内检索。其他来源通过百度站外检索兜底，
          {options.index_supplement_platforms.join('、')}也会用站外检索补充。
        </p>}
        {nativeSelected.includes('新浪微博') && <p className="muted">
          微博会打开工作台专用浏览器。如遇登录页，请在该窗口内于 90 秒内完成登录。
        </p>}
      </form>

      {error && <p className="error" role="alert">{error}</p>}
      {batch && <SourceResults batch={batch} disabled={disabled} onUse={onUse} />}
    </div>
  </details>
}
