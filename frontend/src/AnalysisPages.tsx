import { ArrowUpRight, Database, Download, Search } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import {
  api, ApiError, download, jobPath, saveJson, sentiments, type Comment, type EvidenceStatus, type Job, type Label,
  type Report, type ResearchResult, type Review, type Sentiment,
} from './api'

export function SourceLink({ url }: { url: string }) {
  if (!/^https?:\/\//i.test(url)) return null
  return <a className="source" href={url} target="_blank" rel="noreferrer">打开原文<ArrowUpRight size={15} aria-hidden="true" /></a>
}

const statusLabels = { reviewed: '已复核', unresolved: '待判定', model_only: '模型结果' }
const statusOrder = { unresolved: 0, model_only: 1, reviewed: 2 }
const commentPageSize = 10

/** 帖子评论列表：每页 10 条直接分页（待判定优先），无展开/收起。 */
function CommentList({ comments, onSelect }: { comments: Comment[]; onSelect: (id: string) => void }) {
  const [page, setPage] = useState(0)
  const ordered = [...comments].sort((a, b) => statusOrder[a.status] - statusOrder[b.status])
  const pageCount = Math.ceil(ordered.length / commentPageSize)
  const current = Math.min(page, pageCount - 1)
  const visible = ordered.slice(current * commentPageSize, (current + 1) * commentPageSize)
  return <>
    <ul className="comments">
      {visible.map(comment => <li key={comment.id}>
        <div><p>{comment.text}</p>
          <div className="tag-list">
            <span className="chip">{statusLabels[comment.status]}</span>
            {comment.target && <span className="chip">{comment.target}</span>}
            {Object.entries(comment.effective?.tags ?? {}).map(([name, value]) =>
              <span className="chip" key={name}>{name} · {value}</span>)}
            {comment.diagnosis_pending && <span className="chip">归因待重试</span>}
          </div>
        </div>
        <button className="button quiet" onClick={() => onSelect(comment.id)}
          aria-label={`复核评论：${comment.text.slice(0, 30)}`}>复核</button>
      </li>)}
    </ul>
    {pageCount > 1 && <div className="action-row">
      <button type="button" className="button" disabled={current === 0}
        onClick={() => setPage(value => value - 1)}>上一页</button>
      <span className="muted" role="status">第 {current + 1} / {pageCount} 页 · 共 {ordered.length} 条评论</span>
      <button type="button" className="button" disabled={current + 1 === pageCount}
        onClick={() => setPage(value => value + 1)}>下一页</button>
    </div>}
  </>
}

export function ResultsPage({ job }: { job: Job }) {
  const [report, setReport] = useState<Report | null>(null)
  const [selected, setSelected] = useState('')
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [postPage, setPostPage] = useState(0)
  const [exporting, setExporting] = useState(false)
  const path = jobPath(job.id)

  async function exportResults() {
    setExporting(true)
    setError('')
    try {
      await download(`${path}/export`, `分析结果-${job.id.slice(0, 8)}.xlsx`)
    } catch (problem) {
      setError((problem as Error).message)
    } finally {
      setExporting(false)
    }
  }

  useEffect(() => {
    const controller = new AbortController()
    if (job.has_results) {
      api<Report>(`${path}/report`, undefined, controller.signal).then(setReport).catch(problem => {
        if (!controller.signal.aborted) setError(problem.message)
      })
    }
    return () => controller.abort()
  }, [job.has_results, job.state, path, refresh])

  return <div className="stack">
    {error && <p className="error" role="alert">{error}</p>}
    {!report && <p className="panel empty" role="status">{job.has_results ? '正在读取分析结果…' : '分析完成后，帖子和评论会显示在这里。'}</p>}
    {report && <>
      <div className="metrics">
        {([['帖子', 'posts'], ['评论', 'comments'], ['已复核', 'reviewed'], ['待判定', 'unresolved']] as const)
          .map(([label, key]) => <div className="metric panel" key={key}><span>{label}</span><strong>{report.totals[key]}</strong></div>)}
      </div>
      <div className="action-row">
        <button type="button" className="button" disabled={exporting} onClick={() => void exportResults()}>
          <Download size={16} aria-hidden="true" />{exporting ? '正在导出…' : '下载分析结果 Excel'}
        </button>
        <span className="muted">包含原始底表、评论与正文的标签和情感标注。</span>
      </div>
      {Object.entries(report.directions).map(([key, direction]) => Object.keys(direction.tags).length > 0 &&
        <section key={key} className="panel">
          <div className="panel-heading"><h2>{direction.name} · 标签分布</h2></div>
          <div className="panel-body distribution">
            {Object.entries(direction.tags).map(([tag, counts]) =>
              <div className="tag-distribution" key={tag}><strong>{tag}</strong><span>{sentiments.map(sentiment =>
                <span key={sentiment} className="chip">{sentiment} {counts[sentiment]}</span>)}</span></div>)}
          </div>
        </section>)}
      {selected && <ReviewEditor key={selected} job={job} reviewId={selected}
        close={() => { setSelected(''); setRefresh(value => value + 1) }}
        onSave={() => { setSelected(''); setRefresh(value => value + 1) }} />}
      {(() => {
        const pageSize = 10
        const pageCount = Math.ceil(report.posts.length / pageSize)
        const current = Math.min(postPage, pageCount - 1)
        return <>
          {report.posts.slice(current * pageSize, (current + 1) * pageSize).map(post => <section key={post.id} className="panel">
            <div className="panel-heading"><h2>{post.title || '未命名帖子'}</h2><SourceLink url={post.url} /></div>
            <div className="panel-body stack">
              {post.context.summary && <p className="muted">{post.context.summary}</p>}
              {post.comment_warning && <p role="status" className="notice">{post.comment_warning}</p>}
              {post.transcription_incomplete && <p role="status" className="notice">口播提取未完成。</p>}
              <CommentList comments={post.comments} onSelect={setSelected} />
            </div>
          </section>)}
          {pageCount > 1 && <div className="action-row">
            <button type="button" className="button" disabled={current === 0}
              onClick={() => setPostPage(value => value - 1)}>上一页</button>
            <span className="muted" role="status">第 {current + 1} / {pageCount} 页 · 共 {report.posts.length} 篇帖子</span>
            <button type="button" className="button" disabled={current + 1 === pageCount}
              onClick={() => setPostPage(value => value + 1)}>下一页</button>
          </div>}
        </>
      })()}
    </>}
  </div>
}

function ReviewEditor({ job, reviewId, close, onSave }: { job: Job; reviewId: string; close: () => void; onSave: () => void }) {
  const path = `${jobPath(job.id)}/reviews/${encodeURIComponent(reviewId)}`
  const [record, setRecord] = useState<Review | null>(null)
  const [direction, setDirection] = useState('')
  const [label, setLabel] = useState<Label>({ tags: {}, has_comparison: '否' })
  const [target, setTarget] = useState('')
  const [note, setNote] = useState('')
  const [learn, setLearn] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const applyRecord = useCallback((data: Review) => {
    setRecord(data)
    setDirection(data.correction?.direction ?? data.direction)
    setLabel(data.correction?.label ?? data.prediction)
    setTarget((data.correction?.direction ?? data.direction) === 'unknown' ? ''
      : data.correction?.target ?? data.target ?? data.data.context.target ?? '')
    setNote(data.correction?.note ?? '')
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    api<Review>(path, undefined, controller.signal).then(applyRecord)
      .catch(problem => { if (!controller.signal.aborted) setError(problem.message) })
    return () => controller.abort()
  }, [path, applyRecord])

  async function submit(diagnose = false) {
    if (!record) return
    setError('')
    setBusy(true)
    try {
      const saved = diagnose
        ? await api<Review>(`${path}/diagnose`, {})
        : await api<Review>(path, { revision: record.revision, direction, label, target, note, learn_note: learn })
      applyRecord(saved)
      if (!diagnose && saved.correction?.learn && !saved.diagnosis) {
        try {
          applyRecord(await api<Review>(`${path}/diagnose`, {}))
          onSave()
        } catch (problem) {
          setError(`复核已保存，归因待重试：${(problem as Error).message}`)
        }
        return
      }
      onSave()
    } catch (problem) {
      if (problem instanceof ApiError && problem.status === 409) {
        try { applyRecord(await api<Review>(path)) } catch { /* keep original error */ }
      }
      setError((problem as Error).message)
    } finally { setBusy(false) }
  }

  return <section className="panel review-panel" aria-labelledby="review-heading">
    <div className="panel-heading"><h2 id="review-heading">复核评论</h2><button className="button quiet" onClick={close}>关闭</button></div>
    <div className="panel-body stack">
      {error && <p className="error" role="alert">{error}</p>}
      {!record && !error && <p role="status" className="muted">正在读取复核记录…</p>}
      {record && <>
        <blockquote>{record.text}</blockquote>
        {record.error && <p className="notice">{record.error}</p>}
        {Object.entries(record.evidence ?? {}).map(([tag, quote]) => <p className="muted" key={tag}>{tag} · {quote}</p>)}
        <form className="stack" onSubmit={event => { event.preventDefault(); void submit() }}>
          <div className="form-row">
            <label>评价方向<select value={direction} onChange={event => {
              setDirection(event.target.value)
              setLabel({ tags: {}, has_comparison: '否' })
              setTarget('')
            }}>
              <option value="unknown">范围外</option>
              {Object.entries(job.project.directions).map(([key, spec]) => <option value={key} key={key}>{spec.name}</option>)}
            </select></label>
            <label>评价对象<input value={target} maxLength={300} disabled={direction === 'unknown'}
              onChange={event => setTarget(event.target.value)} /></label>
          </div>
          <div className="form-row">
            {Object.keys(job.project.directions[direction]?.tags ?? {}).map(tag => <label key={tag}>{tag}
              <select value={label.tags[tag] ?? ''} onChange={event => {
                const tags = { ...label.tags }
                if (event.target.value) tags[tag] = event.target.value as Sentiment
                else delete tags[tag]
                setLabel({ ...label, tags })
              }}><option value="">不标注</option>{sentiments.map(value => <option key={value}>{value}</option>)}</select>
            </label>)}
          </div>
          <label className="check"><input type="checkbox" checked={label.has_comparison === '是'}
            disabled={direction === 'unknown'} onChange={event => setLabel({ ...label, has_comparison: event.target.checked ? '是' : '否' })} />包含同类对象比较</label>
          <label>复核说明<textarea rows={2} maxLength={4000} value={note} onChange={event => setNote(event.target.value)} /></label>
          <label className="check"><input type="checkbox" checked={learn} onChange={event => setLearn(event.target.checked)} />从说明提炼规则</label>
          <div className="action-row">
            <button className="button primary" disabled={busy || (learn && !note.trim())}>{busy ? '正在保存…' : '保存复核'}</button>
            {record.correction?.learn && !record.diagnosis &&
              <button type="button" className="button" disabled={busy} onClick={() => void submit(true)}>重试归因</button>}
          </div>
        </form>
      </>}
    </div>
  </section>
}

const evidenceLabels = { body: '帖子正文', narration: '视频口播', comment: '评论原文' }
const toolLabels: Record<string, string> = { search_evidence: '检索证据', read_evidence: '读取原文', unknown_tool: '无效工具' }

export function ResearchPage({ job, connected }: { job: Job; connected: boolean }) {
  const path = jobPath(job.id)
  const [index, setIndex] = useState<EvidenceStatus | null>(null)
  const [question, setQuestion] = useState('')
  const [result, setResult] = useState<ResearchResult | null>(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    if (connected && job.has_results) {
      api<EvidenceStatus>(`${path}/evidence`, undefined, controller.signal).then(setIndex).catch(problem => {
        if (!controller.signal.aborted) setError(problem.message)
      })
    }
    return () => controller.abort()
  }, [path, connected, job.has_results, job.state])

  async function act(action: 'index' | 'ask') {
    setBusy(action)
    setError('')
    try {
      if (action === 'index') {
        setIndex(await api<EvidenceStatus>(`${path}/evidence`, {}))
        setResult(null)
      } else {
        setResult(await api<ResearchResult>(`${path}/questions`, { question }))
      }
    } catch (problem) { setError((problem as Error).message) }
    finally { setBusy('') }
  }

  return <div className="stack">
    <section className="panel">
      <div className="panel-heading"><h2>索引与查询</h2>
        <button className="button" disabled={!connected || !job.has_results || Boolean(busy)}
          onClick={() => void act('index')}><Database size={16} aria-hidden="true" />{busy === 'index' ? '建立中…' : '建立证据索引'}</button>
      </div>
      <form className="panel-body stack" onSubmit={event => { event.preventDefault(); void act('ask') }}>
        <p className="muted" role="status">{!connected ? '证据库未连接，请检查 PostgreSQL 配置。'
          : index?.ready ? `已索引 ${index.chunks} 个正文、口播和评论片段。`
          : '任务有分析结果后，可建立当前任务的证据索引。'}</p>
        <label>研究问题<textarea rows={3} minLength={2} maxLength={500} required value={question}
          placeholder="例如，评论者提到了哪些隔音问题？" onChange={event => setQuestion(event.target.value)} /></label>
        <div className="action-row"><button className="button primary"
          disabled={!index?.ready || question.trim().length < 2 || Boolean(busy)}>
          <Search size={16} aria-hidden="true" />{busy === 'ask' ? '检索与生成中…' : '检索并回答'}</button></div>
        {error && <p className="error" role="alert">{error}</p>}
      </form>
    </section>
    {result && <section className="panel" aria-labelledby="answer-heading">
      <div className="panel-heading"><h2 id="answer-heading">研究回答</h2></div>
      <div className="panel-body stack">
        <p className="answer">{result.answer}</p>
        {result.tool_trace.length > 0 && <p className="muted">工具轨迹 · {result.tool_trace.map(tool => toolLabels[tool] ?? tool).join(' → ')}</p>}
        {result.citations.length > 0 && <ol className="citations">{result.citations.map(item =>
          <li key={item.id}><div className="citation-head"><strong>{item.title}</strong>
            <span className="chip">{evidenceLabels[item.kind]}</span><SourceLink url={item.url} /></div>
            <blockquote>{item.text}</blockquote></li>)}</ol>}
      </div>
    </section>}
  </div>
}

export function EvaluationPage({ job }: { job: Job }) {
  const base = `${jobPath(job.id)}/evaluation`
  const [dataset, setDataset] = useState<File | null>(null)
  const [memory, setMemory] = useState(false)
  const [result, setResult] = useState<{ score: number } | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function act(action: 'export' | 'evaluate') {
    setBusy(true)
    setError('')
    try {
      if (action === 'export') saveJson('reviewed-comments.json', await api(`${base}/export`))
      else if (dataset) {
        if (dataset.size > 8 * 1024 * 1024) throw new Error('JSON 文件不能超过 8 MB')
        const data: unknown = JSON.parse((await dataset.text()).replace(/^\uFEFF/, ''))
        if (!Array.isArray(data)) throw new Error('评测集应为 JSON 数组')
        setResult(await api(`${base}`, { dataset: data, use_memory: memory }))
      }
    } catch (problem) { setError((problem as Error).message) }
    finally { setBusy(false) }
  }

  return <section className="panel">
    <div className="panel-heading"><h2>独立样本评测</h2><button className="button" disabled={!job.has_results || busy}
      onClick={() => void act('export')}><Download size={16} aria-hidden="true" />导出复核草稿</button></div>
    <form className="panel-body stack" onSubmit={event => { event.preventDefault(); void act('evaluate') }}>
      <label>评测集 JSON<input type="file" accept=".json,application/json" required onChange={event => {
        setDataset(event.target.files?.[0] ?? null); setResult(null)
      }} /></label>
      <label className="check"><input type="checkbox" checked={memory}
        onChange={event => { setMemory(event.target.checked); setResult(null) }} />评测时启用纠偏记忆</label>
      <div className="action-row"><button className="button primary" disabled={!job.has_results || !dataset || busy}>
        {busy ? '正在处理…' : '开始评测'}</button></div>
      {error && <p className="error" role="alert">{error}</p>}
      {result && <div className="evaluation-result"><strong>综合分 {result.score}</strong>{' '}
        <button type="button" className="button" onClick={() => saveJson('evaluation.json', result)}>下载评测报告</button></div>}
    </form>
  </section>
}
