import { ArrowRight, FileUp, Play, Sparkles } from 'lucide-react'
import { useRef, useState } from 'react'
import { api, jobStates, type Job, type Project } from './api'
import { DraftSearch } from './DraftSearch'
import { SourceSearchPanel, type SourceSelection } from './SourceSearchPanel'

type Props = { initial: Project; jobs: Job[]; select: (id: string) => void; onStarted: (job: Job) => void }
type Material = { filename: string; posts: object[] } | { selection: SourceSelection }

export function ProjectPage({ initial, jobs, select, onStarted }: Props) {
  const [project, setProject] = useState(initial)
  const [brief, setBrief] = useState('')
  const [links, setLinks] = useState(initial.sources.map(source => source.url).join('\n'))
  const [directions, setDirections] = useState(JSON.stringify(initial.directions, null, 2))
  const [material, setMaterial] = useState<Material | null>(null)
  const [video, setVideo] = useState(true)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const taskHeading = useRef<HTMLHeadingElement>(null)
  const file = material && 'posts' in material ? material : null
  const found = material && 'selection' in material ? material.selection : null

  function adopt(next: Project) {
    setProject(next)
    setLinks(next.sources.map(source => source.url).join('\n'))
    setDirections(JSON.stringify(next.directions, null, 2))
  }

  async function run(action: string, work: () => Promise<void>) {
    setBusy(action)
    setError('')
    try { await work() } catch (problem) { setError((problem as Error).message) }
    finally { setBusy('') }
  }

  return <div className="stack">
    <div className="project-grid">
    <section className="panel" aria-labelledby="task-heading">
      <div className="panel-heading"><h2 id="task-heading" ref={taskHeading} tabIndex={-1}>新建分析任务</h2></div>
      <div className="panel-body stack">
        <div className="draft">
          <label htmlFor="brief">用自然语言生成任务草稿</label>
          <textarea id="brief" rows={3} maxLength={6000} value={brief} onChange={event => setBrief(event.target.value)}
            placeholder="例如，检索懂车帝、微博关于尊界V800刹车断轴的讨论。草稿解析出关键词、来源和时间范围后自动检索底表，缺信息才需要补充确认。" />
          <button className="button" disabled={!brief.trim() || Boolean(busy)}
            onClick={() => void run('draft', async () => {
              adopt(await api<Project>('/project/draft', { brief, standards: project.standards }))
            })}><Sparkles aria-hidden="true" size={16} />{busy === 'draft' ? '生成中…' : '生成草稿'}</button>
        </div>
        <DraftSearch project={project} disabled={Boolean(busy)} onUse={selection => {
          setMaterial({ selection })
          setError('')
        }} />
        <form className="stack" onSubmit={event => {
          event.preventDefault()
          void run('start', async () => {
            const sources = links.split(/\s+/).filter(Boolean).map(url => project.sources.find(item => item.url === url) ?? { url, title: '' })
            const job = await api<Job>('/jobs', {
              project: { ...project, directions: JSON.parse(directions), sources: material ? [] : sources },
              posts: file?.posts ?? null,
              source_search: found,
              process_video: video,
            })
            onStarted(job)
          })
        }}>
          <label>分析目标<input required maxLength={2000} value={project.goal}
            onChange={event => setProject({ ...project, goal: event.target.value })} /></label>
          <div className="form-row">
            <label>目标人群<input required maxLength={2000} value={project.audience}
              onChange={event => setProject({ ...project, audience: event.target.value })} /></label>
            <label>分析范围<input required maxLength={2000} value={project.scope}
              onChange={event => setProject({ ...project, scope: event.target.value })} /></label>
          </div>
          <label>评价标准<textarea rows={2} maxLength={10000} value={project.standards}
            onChange={event => setProject({ ...project, standards: event.target.value })} /></label>
          <label>帖子链接<textarea rows={3} value={links} disabled={Boolean(material)}
            onChange={event => setLinks(event.target.value)} placeholder="每行一个链接。留空时按任务配置发现公开来源。" /></label>
          <div className="action-row">
            <label className="upload"><FileUp size={16} aria-hidden="true" />导入帖子 JSON
              <input type="file" accept=".json,application/json" disabled={Boolean(busy)} onChange={event => {
                const file = event.target.files?.[0]
                event.target.value = ''
                if (!file) return
                void run('file', async () => {
                  if (file.size > 8 * 1024 * 1024) throw new Error('JSON 文件不能超过 8 MB')
                  const posts: unknown = JSON.parse((await file.text()).replace(/^\uFEFF/, ''))
                  if (!Array.isArray(posts) || !posts.length) throw new Error('请导入非空的帖子 JSON 数组')
                  setMaterial({ filename: file.name, posts })
                })
              }} /></label>
            {material && <><span className="file-name" role="status">
              {file ? `${file.filename} · ${file.posts.length} 篇` : `检索底表 · ${found?.row_ids.length} 篇`}
            </span>
              <button type="button" className="button quiet" disabled={Boolean(busy)}
                onClick={() => setMaterial(null)}>移除</button></>}
          </div>
          <details>
            <summary>评价方向与标签（JSON）</summary>
            <label className="stack">方向配置<textarea rows={12} className="code" spellCheck={false} value={directions}
              onChange={event => setDirections(event.target.value)} /></label>
          </details>
          <div className="action-row submit">
            <label className="check"><input type="checkbox" checked={video} disabled={Boolean(file)}
              onChange={event => setVideo(event.target.checked)} />提取视频口播</label>
            <button type="submit" className="button primary" disabled={Boolean(busy)}>
              <Play size={16} aria-hidden="true" />{busy === 'start' ? '启动中…' : '开始分析'}
            </button>
          </div>
        </form>
        {error && <p className="error" role="alert">{error}</p>}
      </div>
    </section>
    <aside className="panel recent" aria-labelledby="recent-heading">
      <div className="panel-heading"><h2 id="recent-heading">最近任务</h2><span className="muted">{jobs.length}</span></div>
      <div className="recent-list">
        {jobs.length === 0 && <p className="empty">任务启动后会显示在这里。</p>}
        {jobs.map(job => <button key={job.id} className="recent-job" onClick={() => select(job.id)}>
          <span><strong>{job.goal}</strong><small>{jobStates[job.state]}</small></span>
          <ArrowRight size={17} aria-hidden="true" />
        </button>)}
      </div>
    </aside>
    </div>
    <SourceSearchPanel disabled={Boolean(busy)} onUse={selection => {
      setMaterial({ selection })
      setError('')
    }} />
  </div>
}
