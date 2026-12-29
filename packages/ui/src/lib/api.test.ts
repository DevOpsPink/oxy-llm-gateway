import { describe, expect, it } from 'vitest'

import { handleApiError, paymentRequiredNotice } from './api'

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
