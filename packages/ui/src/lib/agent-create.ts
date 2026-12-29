/**
 * The body of POST /v1/agents, as the creation form sends it.
 *
 * Every key is a field of the engine's AgentCreate model: the engine drops a key it does not
 * know without a word. agent-create.example.json is this function's answer for one form, and
 * packages/engine/tests/test_agent_form_body.py gives that file to the engine's model.
 */
export interface AgentForm {
  name: string
  description: string
  projectId: string
}

export function agentCreateBody(form: AgentForm) {
  return {
    name: form.name.trim(),
    description: form.description,
    project_id: form.projectId,
  }
}
