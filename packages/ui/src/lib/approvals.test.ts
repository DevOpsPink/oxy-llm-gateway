import { describe, expect, it } from 'vitest'

import { Approval, indentRequest, whatHappened } from './approvals'

// As the gateway sends it: canonical JSON, a right-to-left override written as an escape.
const request = '{"parameters":{"index":"orders\\u202ex","list":[],"note":"a,{b}: \\"c\\" \\\\"},"tool_name":"drop"}'

describe('indentRequest', () => {
  it('adds only white space between tokens', () => {
    const indented = indentRequest(request)
    expect(indented.split('\n').length).toBeGreaterThan(4)
    expect(JSON.parse(indented)).toEqual(JSON.parse(request))
  })

  it('leaves every string as it came', () => {
    const indented = indentRequest(request)
    expect(indented).toContain('"orders\\u202ex"')
    expect(indented).not.toContain('\u202e')
    expect(indented).toContain('"a,{b}: \\"c\\" \\\\"')
    expect(indented).toContain('"list": []')
  })
})

describe('whatHappened', () => {
  const approval = (status: Approval['status'], outcome: Approval['outcome'] = null) =>
    whatHappened({ status, outcome } as Approval)

  it('never reads a decision as a call that ran', () => {
    for (const status of ['pending', 'approved', 'rejected', 'expired'] as const) {
      expect(approval(status)).toMatch(/nothing (has been|was) sent/i)
    }
  })

  it('tells a sent call by how it ended', () => {
    expect(approval('used', 'success')).toContain('the tool answered')
    expect(approval('used', 'failed')).toContain('may still have acted')
    expect(approval('used')).toContain('not recorded')
  })
})
