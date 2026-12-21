import { CalendarRange, RefreshCw, Search } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from './api'
import { SourceResults, type Batch, type SourceSelection } from './SourceResults'

type Question = {
  field: 'dates' | 'sources' | 'keywords'; message: string
  options?: string[]; default?: string[]; default_start?: string; default_end?: string
}
type PlanResponse = {
  ready: boolean; questions: Question[]; keywords: string[]; start: string; end: string
  id?: string; state?: Batch['state']
}

/** 底表获取子代理的前端形态：草稿解析后自动检索；信息不足时询问日期与来源。 */
export function DraftSearch({ project, disabled, onUse }: {
  project: { queries?: string[]; search_platforms?: string[]; search_domains?: string[]; search_freshness?: string }
  disabled: boolean; onUse: (selection: SourceSelection) => void
}) {
  const [batch, setBatch] = useState<Batch | null>(null)
  const [questions, setQuestions] = useState<Question[]>([])
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [platforms, setPlatforms] = useState(new Set<string>())
  const [options, setOptions] = useState<string[]>([])
  const [keywords, setKeywords] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const seen = useRef('')
  const pendingId = batch?.state === 'running' ? batch.id : null

  const acquire = useCallback(async (overrides?: { start?: string; end?: string; platforms?: string[] }) => {
    setBusy(true)
    setError('')
    try {
      const response = await api<PlanResponse>('/source-search/from-draft',
        { project, overrides: overrides ?? {} })
      setKeywords(response.keywords)
      if (response.ready && response.id) {
        setQuestions([])
        setBatch(response as unknown as Batch)
      } else {
        setBatch(null)
        setQuestions(response.questions)
        setStart(response.questions.find(item => item.field === 'dates')?.default_start ?? response.start)
        setEnd(response.questions.find(item => item.field === 'dates')?.default_end ?? response.end)
        const sources = response.questions.find(item => item.field === 'sources')
        setOptions(sources?.options ?? [])
        setPlatforms(new Set(sources?.default ?? []))
      }
    } catch (problem) {
      setError((problem as Error).message)
      setBatch(null)
      setQuestions([])
    } finally { setBusy(false) }
  }, [project])

  // 草稿更新后自动触发子代理（同一草稿只触发一次）。
  useEffect(() => {
    const fingerprint = JSON.stringify([project.queries, project.search_platforms,
      project.search_domains, project.search_freshness])
    if (!fingerprint || fingerprint === seen.current || fingerprint === '[[],[],[],null]' ||
        fingerprint === '[[],[],[],""]') return
    seen.current = fingerprint
    void acquire()
  }, [project, acquire])

  useEffect(() => {
    if (!pendingId) return
    const controller = new AbortController()
    let timeout: ReturnType<typeof setTimeout>
    async function poll() {
      try {
        const next = await api<Batch>(`/source-search/${pendingId}`, undefined, controller.signal)
        if (controller.signal.aborted) return
        setBatch(next)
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

  const datesReversed = Boolean(start && end && start > end)

  return <details className="panel source-search" open={Boolean(batch || questions.length)}>
    <summary className="source-search-heading">
      <CalendarRange size={16} aria-hidden="true" /> 底表获取 ·
      {busy || batch?.state === 'running' ? ' 检索中…' : batch?.rows?.length ? ` ${batch.rows.length} 篇候选` : ' 待确认'}
    </summary>
    <div className="panel-body stack">
      {Boolean(questions.length) && <div className="stack notice" role="alert">
        {questions.map(question => <p key={question.field}>{question.message}</p>)}
        <div className="form-row">
          <label>开始日期<input type="date" value={start} min="1900-01-01" max={end || '9999-12-30'}
            onChange={event => setStart(event.target.value)} /></label>
          <label>结束日期<input type="date" value={end} min={start || '1900-01-01'} max="9999-12-30"
            aria-invalid={datesReversed} onChange={event => setEnd(event.target.value)} /></label>
        </div>
        {datesReversed && <p className="error">结束日期须晚于或等于开始日期。</p>}
        {Boolean(options.length) && <details className="search-platforms" open>
          <summary>来源网站 · 已选 {platforms.size} / {options.length}</summary>
          <div className="search-platform-grid">{options.map(name => <label className="check" key={name}>
            <input type="checkbox" checked={platforms.has(name)} onChange={event => setPlatforms(previous => {
              const next = new Set(previous)
              if (event.target.checked) next.add(name)
              else next.delete(name)
              return next
            })} />{name}
          </label>)}</div>
        </details>}
        <button type="button" className="button primary" disabled={busy || disabled || datesReversed ||
          (questions.some(item => item.field === 'sources') && !platforms.size)}
          onClick={() => void acquire({ start, end, platforms: [...platforms] })}>
          <Search size={16} aria-hidden="true" />{busy ? '检索中…' : '确认并检索'}
        </button>
      </div>}
      {busy && !batch && <p className="muted" role="status">正在评估草稿信息并准备检索…</p>}
      {error && <p className="error" role="alert">{error}</p>}
      {Boolean(batch?.rows?.length) && <div className="action-row">
        <button type="button" className="button quiet" disabled={busy || disabled}
          onClick={() => { seen.current = ''; void acquire() }}>
          <RefreshCw size={15} aria-hidden="true" />按当前草稿重新检索
        </button>
        {keywords.length > 0 && <span className="muted">搜索词：{keywords.join('、')}</span>}
      </div>}
      {batch && <SourceResults batch={batch} disabled={disabled} onUse={onUse} showExport={false} />}
    </div>
  </details>
}
