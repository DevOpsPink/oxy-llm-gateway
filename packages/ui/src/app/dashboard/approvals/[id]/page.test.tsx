import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import ApprovalPage from './page'

const push = vi.fn()
const router = { push }
vi.mock('next/navigation', () => ({
  useParams: () => ({ id: 'request-1' }),
  useRouter: () => router,
}))
vi.mock('@/components/header', () => ({ Header: () => null }))
vi.mock('@/lib/supabase/client', () => ({
  createClient: () => ({
    auth: {
      getSession: async () => ({ data: { session: { access_token: 'jwt', user: { id: 'me' } } } }),
    },
  }),
}))

const approval = {
  id: 'request-1',
  tool_name: 'drop_index',
  status: 'pending',
  requested_by: 'the-agent',
  agent_session_id: 'session-1',
  risk_level: 'high',
  created_at: '2026-12-29T01:00:00Z',
  expires_at: '2026-12-29T02:00:00Z',
  request: '{"parameters":{"index":"orders\\u202ex"},"tool_name":"drop_index"}',
}

const answer = (status: number, body: unknown) => ({ ok: status < 400, status, json: async () => body })
const fetchMock = vi.fn()

beforeEach(() => {
  fetchMock.mockReset()
  global.fetch = fetchMock
  // A browser that has reached the engine holds its cookie. Without one, the request helper
  // asks the engine for it first, which would take the first of the answers planted here.
  document.cookie = 'csrf_token=test-token'
})

describe('the approval page', () => {
  it('shows the call as the gateway wrote it and sends the decision', async () => {
    fetchMock
      .mockResolvedValueOnce(answer(200, { approval }))
      .mockResolvedValueOnce(answer(200, { success: true }))
      .mockResolvedValueOnce(answer(200, { approval: { ...approval, status: 'approved' } }))
    const { container } = render(<ApprovalPage />)

    await screen.findByRole('button', { name: 'Approve this call' })
    expect(container.querySelector('pre')?.textContent).toContain('"orders\\u202ex"')

    await userEvent.click(screen.getByRole('button', { name: 'Approve this call' }))
    await screen.findByText(/nothing has been sent\. The call runs once/i)

    const [url, options] = fetchMock.mock.calls[1]
    expect(url).toMatch(/\/v1\/mcp\/approvals\/request-1$/)
    expect(options.method).toBe('POST')
    expect(JSON.parse(options.body)).toEqual({ action: 'approve' })
    expect(screen.queryByRole('button', { name: 'Approve this call' })).not.toBeInTheDocument()
  })

  it('offers no decision on the person’s own call', async () => {
    fetchMock.mockResolvedValueOnce(answer(200, { approval: { ...approval, requested_by: 'me' } }))
    render(<ApprovalPage />)

    await screen.findByText(/another owner or admin decides it/i)
    expect(screen.queryByRole('button', { name: 'Approve this call' })).not.toBeInTheDocument()
  })

  it('says why a decision was refused', async () => {
    fetchMock
      .mockResolvedValueOnce(answer(200, { approval }))
      .mockResolvedValueOnce(answer(409, { detail: 'The request is already rejected' }))
      .mockResolvedValueOnce(answer(200, { approval: { ...approval, status: 'rejected' } }))
    render(<ApprovalPage />)

    await userEvent.click(await screen.findByRole('button', { name: 'Reject' }))
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('already rejected'))
    expect(screen.getByText('Rejected. Nothing was sent.')).toBeInTheDocument()
  })
})
