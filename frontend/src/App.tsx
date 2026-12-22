import { Activity, BarChart3, ClipboardList, FlaskConical, Search, SquareChartGantt } from 'lucide-react'
import { useEffect, useState } from 'react'
import { EvaluationPage, ResearchPage, ResultsPage } from './AnalysisPages'
import { ProjectPage } from './ProjectPage'
import { api, jobPath, jobStates, type Health, type Job, type Project } from './api'

const pages = {
  task: { name: '分析任务', icon: ClipboardList },
  results: { name: '结果与复核', icon: BarChart3 },
  research: { name: '证据问答', icon: Search },
  evaluation: { name: '评测', icon: FlaskConical },
}
type Page = keyof typeof pages

function readAddress(): { page: Page; jobId: string } {
  const [page, jobId = ''] = location.hash.slice(1).split('/')
  const valid = Object.hasOwn(pages, page) ? page as Page : 'task'
  return { page: valid, jobId }
}

function navigate(page: Page, jobId = '') {
  location.hash = jobId ? `${page}/${jobId}` : page
}

export function App() {
  const [{ page, jobId }, setAddress] = useState(readAddress)
  const [jobs, setJobs] = useState<Job[]>([])
  const [initial, setInitial] = useState<Project | null>(null)
  const [health, setHealth] = useState<Health | null>(null)
  const [startupError, setStartupError] = useState('')
  const [pollError, setPollError] = useState('')
  const job = jobs.find(item => item.id === jobId) ?? null

  useEffect(() => {
    const listener = () => setAddress(readAddress())
    window.addEventListener('hashchange', listener)
    return () => window.removeEventListener('hashchange', listener)
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    Promise.all([
      api<Project>('/project/default', undefined, controller.signal),
      api<Health>('/health', undefined, controller.signal),
    ]).then(([project, status]) => {
      setInitial(project)
      setHealth(status)
    }).catch(problem => { if (!controller.signal.aborted) setStartupError(problem.message) })
    return () => controller.abort()
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    let timeout: ReturnType<typeof setTimeout>
    async function poll() {
      try {
        const rows = await api<Job[]>('/jobs', undefined, controller.signal)
        if (!controller.signal.aborted) { setJobs(rows); setPollError('') }
      } catch (problem) { if (!controller.signal.aborted) setPollError((problem as Error).message) }
      if (!controller.signal.aborted) timeout = setTimeout(() => void poll(), 2500)
    }
    void poll()
    return () => { controller.abort(); clearTimeout(timeout) }
  }, [])

  function adopt(updated: Job) {
    setJobs(previous => [updated, ...previous.filter(item => item.id !== updated.id)]
      .sort((a, b) => b.created - a.created))
  }

  return <div className="workspace">
    <a href="#main-content" className="skip-link" onClick={event => {
      event.preventDefault(); document.getElementById('main-content')?.focus()
    }}>跳到内容</a>
    <aside className="sidebar">
      <a className="brand" href="#task">
        <span className="brand-icon"><SquareChartGantt size={22} aria-hidden="true" /></span>
        <span>舆情工作台</span>
      </a>
      <nav aria-label="主导航">
        {(Object.entries(pages) as [Page, typeof pages[Page]][]).map(([key, { name, icon: Icon }]) =>
          <a key={key} href={jobId && key !== 'task' ? `#${key}/${jobId}` : `#${key}`}
            aria-current={page === key ? 'page' : undefined}><Icon size={18} aria-hidden="true" /><span>{name}</span></a>)}
      </nav>
      <div className="connection" aria-label="服务连接状态">
        <Activity size={16} aria-hidden="true" />
        <span>{health ? '本机工作台已连接' : startupError ? '工作台未连接' : '正在连接工作台'}</span>
      </div>
    </aside>
    <main id="main-content" tabIndex={-1}>
      <header className="page-top">
        <div>
          <h1>{pages[page].name}</h1>
          {job && page !== 'task' && <p className="muted">{job.goal}</p>}
        </div>
        {jobs.length > 0 && <label className="job-picker">当前任务
          <select value={jobId} onChange={event => navigate(page === 'task' ? 'results' : page, event.target.value)}>
            <option value="">选择任务</option>
            {jobs.map(item => <option value={item.id} key={item.id}>{item.goal}</option>)}
          </select></label>}
      </header>
      {startupError && <p className="error" role="alert">{startupError}</p>}
      {pollError && !startupError && <p className="error" role="alert">{pollError}</p>}
      {page === 'task' && initial && <ProjectPage initial={initial} jobs={jobs}
        select={id => navigate('results', id)} onStarted={updated => { adopt(updated); navigate('results', updated.id) }} />}
      {page !== 'task' && !job && <section className="panel empty">选择已创建的任务，或前往 <a href="#task">分析任务</a> 新建。</section>}
      {job && page !== 'task' && <>
        <JobStatus key={job.id} job={job} adopt={adopt} />
        {page === 'results' && <ResultsPage key={job.id} job={job} />}
        {page === 'research' && <ResearchPage key={job.id} job={job} connected={Boolean(health?.postgres)} />}
        {page === 'evaluation' && <EvaluationPage key={job.id} job={job} />}
      </>}
    </main>
  </div>
}

function JobStatus({ job, adopt }: { job: Job; adopt: (job: Job) => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function act(action: string) {
    setBusy(true)
    setError('')
    try { adopt(await api<Job>(`${jobPath(job.id)}/actions`, { action })) }
    catch (problem) { setError((problem as Error).message) }
    finally { setBusy(false) }
  }

  return <section className="job-status panel" aria-label="任务进度">
    <div>
      <span className={`status-dot ${job.state}`} aria-hidden="true" />
      <strong role="status">{jobStates[job.state]}</strong>
      {typeof job.result.processed === 'number' && <span className="muted">处理 {job.result.processed} 个来源</span>}
      {job.result.search_error && <p className="notice">{job.result.search_error}</p>}
      {job.login.message && <p className="notice">{job.login.message}</p>}
      {job.error?.message && <p className="notice" role="alert">{job.error.message}</p>}
      {error && <p className="error" role="alert">{error}</p>}
    </div>
    <div className="action-row">
      {(job.state === 'partial' || job.state === 'failed') &&
        <button className="button" disabled={busy} onClick={() => void act('retry')}>继续未完成来源</button>}
      {job.state === 'login' && <>
        <button className="button primary" disabled={busy} onClick={() => void act('open')}>打开登录窗口</button>
        <button className="button" disabled={busy} onClick={() => void act('skip')}>跳过来源</button>
      </>}
      {job.login_window && <>
        <button className="button primary" disabled={busy} onClick={() => void act('continue')}>登录完成，继续</button>
        <button className="button" disabled={busy} onClick={() => void act('cancel')}>取消登录</button>
      </>}
    </div>
  </section>
}
