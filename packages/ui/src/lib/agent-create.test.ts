import { describe, expect, it } from 'vitest'

import { agentCreateBody } from './agent-create'
import example from './agent-create.example.json'

describe('agentCreateBody', () => {
  // packages/engine/tests/test_agent_form_body.py gives the same file to the engine's model.
  it('is what the engine takes, key for key', () => {
    const body = agentCreateBody({
      name: ' Support bot ',
      description: 'Answers support questions',
      projectId: '00000000-0000-4000-8000-000000000001',
    })
    expect(body).toEqual(example)
  })
})
