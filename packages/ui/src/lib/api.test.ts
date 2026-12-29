import { afterEach, describe, expect, it, vi } from 'vitest'

import { authenticatedFetch, handleApiError, paymentRequiredNotice } from './api'

describe('authenticatedFetch', () => {
  afterEach(() => {
    document.cookie = 'csrf_token=; max-age=0'
    vi.unstubAllGlobals()
    vi.unstubAllEnvs()
  })

  // The engine's part: it sets the cookie on a request that carries credentials.
  const engine = () => {
    vi.stubEnv('NEXT_PUBLIC_API_URL', 'http://engine')
    const fetch = vi.fn(async (url: string, options?: RequestInit) => {
      if (options?.credentials === 'include') document.cookie = 'csrf_token=from-the-engine'
      return new Response('{}')
    })
    vi.stubGlobal('fetch', fetch)
    return fetch
  }

  it('gets the cookie first when the browser has none, so the first change is not refused', async () => {
    const fetch = engine()
    await authenticatedFetch('http://engine/management/project', { method: 'POST' }, 'token')

    expect(fetch.mock.calls.map(([url]) => url)).toEqual([
      'http://engine/health',
      'http://engine/management/project',
    ])
    expect(new Headers(fetch.mock.calls[1][1]?.headers).get('X-CSRF-Token')).toBe('from-the-engine')
  })

  it('asks nothing extra for a read, or when the cookie is there', async () => {
    const fetch = engine()
    await authenticatedFetch('http://engine/v1/agents', {}, 'token')
    await authenticatedFetch('http://engine/v1/agents', { method: 'POST' }, 'token')

    expect(fetch).toHaveBeenCalledTimes(2)
  })
})

describe('handleApiError', () => {
  const answer = (status: number, body: unknown) => new Response(JSON.stringify(body), { status })

  it('names each field a 422 refused', async () => {
    const detail = [
      { loc: ['body', 'project_id'], msg: 'Field required', type: 'missing' },
      { loc: ['body', 'name'], msg: 'String should have at least 1 character' },
    ]
    expect(await handleApiError(answer(422, { detail }))).toBe(
      'project_id: Field required, name: String should have at least 1 character',
    )
  })

  it('keeps a detail that is a sentence', async () => {
    expect(await handleApiError(answer(403, { detail: 'Only admins can create agents' }))).toBe(
      'Only admins can create agents',
    )
  })
})

describe('paymentRequiredNotice', () => {
  it('says a spent budget is spent, and that nothing resets it', () => {
    const notice = paymentRequiredNotice({
      error: { code: 'BUDGET_EXCEEDED', message: 'Budget limit of $5 exceeded.' },
    })
    expect(notice.title).toBe('Budget spent')
    expect(notice.billing).toBe(false)
    expect(notice.description).toContain('nothing resets it')
    expect(notice.description).not.toMatch(/subscription|billing/i)
  })

  it('keeps the billing notice for any other 402', () => {
    for (const body of [null, {}, { detail: 'No active subscription' }, { error: { code: 'PLAN_REQUIRED' } }, 'text']) {
      const notice = paymentRequiredNotice(body)
      expect(notice.title).toBe('Subscription Required')
      expect(notice.billing).toBe(true)
    }
  })
})
