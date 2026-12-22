import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError, download } from './api'

describe('download', () => {
  let anchor: { href: string; download: string; click: ReturnType<typeof vi.fn>; remove: ReturnType<typeof vi.fn> }
  let revokeObjectURL: (url: string) => void

  beforeEach(() => {
    vi.useFakeTimers()
    const stored = new Map<string, string>()
    anchor = { href: '', download: '', click: vi.fn(), remove: vi.fn() }
    revokeObjectURL = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:test')
    vi.stubGlobal('window', {
      location: { href: 'http://127.0.0.1:8765/?token=tok-123' },
      history: { replaceState: vi.fn() },
    })
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => stored.get(key) ?? null,
      setItem: (key: string, value: string) => stored.set(key, value),
    })
    vi.stubGlobal('document', {
      createElement: vi.fn(() => anchor),
      body: { appendChild: vi.fn() },
    })
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('uses the authenticated API route and decoded filename', async () => {
    const fetchMock = vi.fn(async () => new Response('xlsx', {
      status: 200,
      headers: { 'content-disposition': "attachment; filename*=UTF-8''%E5%88%86%E6%9E%90.xlsx" },
    }))
    vi.stubGlobal('fetch', fetchMock)

    await download('/jobs/job-1/export', 'fallback.xlsx')
    vi.runAllTimers()

    expect(fetchMock).toHaveBeenCalledWith('/api/v1/jobs/job-1/export', {
      headers: { Authorization: 'Bearer tok-123' },
    })
    expect(anchor.href).toBe('blob:test')
    expect(anchor.download).toBe('分析.xlsx')
    expect(anchor.click).toHaveBeenCalledOnce()
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:test')
  })

  it('surfaces the server error for a rejected download', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(
      JSON.stringify({ detail: '需要有效的访问令牌' }),
      { status: 401, headers: { 'content-type': 'application/json' } },
    )))

    await expect(download('/jobs/job-1/export', 'fallback.xlsx')).rejects.toMatchObject({
      name: ApiError.name,
      status: 401,
      message: '需要有效的访问令牌',
    })
  })

  it('reads the initial token from the URL fragment and clears it from the route', async () => {
    const replaceState = vi.fn()
    vi.stubGlobal('window', {
      location: { href: 'http://127.0.0.1:8765/#token=fragment-token' },
      history: { replaceState },
    })
    const fetchMock = vi.fn(async () => new Response('xlsx', { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)

    await download('/source-search/batch-1/export', 'fallback.xlsx')

    expect(fetchMock).toHaveBeenCalledWith('/api/v1/source-search/batch-1/export', {
      headers: { Authorization: 'Bearer fragment-token' },
    })
    const nextUrl = replaceState.mock.calls[0][2] as URL
    expect(nextUrl.hash).toBe('#task')
  })
})
