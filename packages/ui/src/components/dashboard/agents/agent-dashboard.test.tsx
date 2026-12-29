import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AgentDashboard } from './agent-dashboard'

vi.mock('@/lib/supabase/client', () => ({
  createClient: () => ({
    auth: { getSession: async () => ({ data: { session: { access_token: 'token' } } }) },
  }),
}))

const AGENT = { id: 'agent-1', name: 'Support bot', agent_type: 'custom', status: 'active', created_at: '2026-01-01T00:00:00Z' }

describe('AgentDashboard', () => {
  const sent: { url: string; method: string; headers: Headers }[] = []

  beforeEach(() => {
    sent.length = 0
    process.env.NEXT_PUBLIC_API_URL = 'http://engine.test'
    document.cookie = 'csrf_token=from-the-cookie'
    vi.stubGlobal('fetch', vi.fn(async (url: string, options: RequestInit = {}) => {
      sent.push({ url, method: options.method ?? 'GET', headers: new Headers(options.headers) })
      return new Response(JSON.stringify({ agents: [AGENT] }), { status: 200 })
    }))
  })

  afterEach(() => vi.unstubAllGlobals())

  // The engine refuses (403) a request from the dashboard that changes something without this header.
  it('pauses an agent with the header the engine asks for', async () => {
    const user = userEvent.setup()
    render(<AgentDashboard />)
    await screen.findByText('Support bot')

    const card = screen.getByText('Support bot').closest('div.cursor-pointer') as HTMLElement
    await user.click(card.querySelector('button') as HTMLButtonElement)
    await user.click(await screen.findByRole('menuitem', { name: /Pause Agent/ }))

    await waitFor(() => expect(sent.some((r) => r.method === 'POST')).toBe(true))
    const pause = sent.find((r) => r.method === 'POST')!
    expect(pause.url).toBe('http://engine.test/v1/agents/agent-1/pause')
    expect(pause.headers.get('X-CSRF-Token')).toBe('from-the-cookie')
    expect(pause.headers.get('Authorization')).toBe('Bearer token')
  })
})
