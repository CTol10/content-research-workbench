export type Direction = {
  name: string
  description: string
  target: string
  tags: Record<string, string>
  criteria?: string[]
  routing_criteria?: string[]
  comment_routing_criteria?: string[]
}
export type Project = {
  goal: string
  audience: string
  scope: string
  standards: string
  queries: string[]
  sources: { url: string; title: string }[]
  directions: Record<string, Direction>
}
export type Job = {
  id: string
  goal: string
  project: Project
  state: 'running' | 'login' | 'failed' | 'partial' | 'completed'
  result: { processed?: number; remaining?: number; search_error?: string }
  login: { url?: string; message?: string }
  login_window: boolean
  has_results: boolean
  created: number
  error?: { stage?: string; message?: string; error_type?: string } | null
}
export type Health = { status: string; postgres: boolean; model: boolean; tool_model: boolean }
export const sentiments = ['正面', '中性', '负面'] as const
export type Sentiment = typeof sentiments[number]
export type Label = { tags: Record<string, Sentiment>; has_comparison: '是' | '否' }
export type Comment = {
  id: string; text: string; direction: string; status: 'reviewed' | 'unresolved' | 'model_only';
  effective: Label | null; error: string; target: string; diagnosis_pending: boolean;
}
export type Post = {
  id: string; title: string; url: string; platform: string; model_direction: string;
  context: { target: string; summary: string }; comments: Comment[];
  comment_warning: string; transcription_incomplete: boolean; confirmed_direction?: string;
}
export type Report = {
  totals: { posts: number; comments: number; reviewed: number; unresolved: number; out_of_scope: number };
  directions: Record<string, { name: string; tags: Record<string, Record<Sentiment, number>> }>;
  posts: Post[];
}
export type Review = {
  id: string; revision: number; text: string; direction: string; target: string | null;
  prediction: Label; error: string; evidence: Record<string, string>;
  data: { context: { target: string }; title?: string };
  correction: { direction: string; label: Label; note: string; target?: string; learn?: boolean } | null;
  diagnosis: unknown;
}
export type EvidenceStatus = { ready: boolean; chunks: number; embedding: string }
export type ResearchResult = {
  answer: string;
  citations: { id: string; kind: 'body' | 'narration' | 'comment'; title: string; url: string; text: string }[];
  tool_trace: string[];
}

function authToken(): string {
  const url = new URL(window.location.href)
  const fromQuery = url.searchParams.get('token')
  const fromHash = url.hash.startsWith('#token=') ? decodeURIComponent(url.hash.slice('#token='.length)) : ''
  const candidate = fromQuery || fromHash
  if (candidate) {
    localStorage.setItem('workbench_token', candidate)
    if (fromQuery) url.searchParams.delete('token')
    if (fromHash) url.hash = 'task'
    window.history.replaceState(null, '', url)
    return candidate
  }
  return localStorage.getItem('workbench_token') || ''
}

export class ApiError extends Error {
  status: number

  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

function responseError(data: unknown, fallback: string): string {
  const detail = (data as { detail?: unknown } | null)?.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    const message = detail.map((issue: { msg?: string }) => issue.msg).filter(Boolean).join('；')
    if (message) return message
  }
  return fallback
}

export async function api<T>(path: string, body?: object, signal?: AbortSignal): Promise<T> {
  const token = authToken()
  const headers: Record<string, string> = token ? { Authorization: `Bearer ${token}` } : {}
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const response = await fetch(`/api/v1${path}`, {
    signal,
    ...(body === undefined ? {} : { method: 'POST', body: JSON.stringify(body) }),
    headers,
  })
  const data = await response.json().catch(() => null)
  if (!response.ok || data === null) {
    throw new ApiError(responseError(data, `工作台请求失败（HTTP ${response.status}）`), response.status)
  }
  return data as T
}

function downloadFilename(disposition: string | null, fallback: string): string {
  if (!disposition) return fallback
  const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i)
  if (encoded) {
    try { return decodeURIComponent(encoded[1].trim()) } catch { /* use fallback */ }
  }
  const plain = disposition.match(/filename="?([^";]+)"?/i)
  return plain?.[1] ?? fallback
}

export async function download(path: string, fallbackName: string): Promise<void> {
  const token = authToken()
  const headers: Record<string, string> = token ? { Authorization: `Bearer ${token}` } : {}
  const response = await fetch(`/api/v1${path}`, { headers })
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    throw new ApiError(responseError(data, `下载失败（HTTP ${response.status}）`), response.status)
  }
  const blob = await response.blob()
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = downloadFilename(response.headers.get('content-disposition'), fallbackName)
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export const jobPath = (id: string) => `/jobs/${id}`
export const jobStates = {
  running: '采集或分析中', login: '等待登录', failed: '运行失败', partial: '部分完成', completed: '已完成',
} as const

export function saveJson(filename: string, data: unknown) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
