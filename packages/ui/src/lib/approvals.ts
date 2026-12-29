/**
 * A tool call that waits for a person, as GET /v1/mcp/approvals answers it.
 */
export type ApprovalStatus = 'pending' | 'approved' | 'rejected' | 'expired' | 'used'

export interface Approval {
  id: string
  organization_id: string
  tool_id: string | null
  tool_name: string
  agent_session_id: string
  requested_by: string | null
  risk_level: string | null
  status: ApprovalStatus
  created_at: string
  expires_at: string
  decided_by: string | null
  decided_at: string | null
  rejection_reason: string | null
  used_at: string | null
  outcome: 'success' | 'failed' | null
  request_sha256: string | null
  request: string | null
}

export const APPROVAL_STATUSES: ApprovalStatus[] = ['pending', 'approved', 'used', 'rejected', 'expired']

export const STATUS_LABEL: Record<ApprovalStatus, string> = {
  pending: 'Waiting',
  approved: 'Approved, not sent',
  used: 'Sent',
  rejected: 'Rejected',
  expired: 'Expired',
}

/** A decision and the call it released are told apart: approving sends nothing. */
export function whatHappened(approval: Approval): string {
  switch (approval.status) {
    case 'pending':
      return 'Nothing has been sent. The call waits for a decision.'
    case 'approved':
      return 'Approved, and nothing has been sent. The call runs once, when the agent sends the same request again.'
    case 'used':
      if (approval.outcome === 'success') return 'The call was sent once, and the tool answered.'
      if (approval.outcome === 'failed') return 'The call was sent once and failed. The tool may still have acted.'
      return 'The approval is spent. The outcome of the call is not recorded.'
    case 'rejected':
      return 'Rejected. Nothing was sent.'
    case 'expired':
      return 'Expired. Nothing was sent.'
  }
}

/**
 * The stored request, indented for reading. Only white space between JSON tokens is added:
 * every string stays as it came, so a character the gateway wrote as \uXXXX stays written
 * that way. JSON.parse followed by JSON.stringify would turn it back into the character.
 */
export function indentRequest(request: string): string {
  let out = ''
  let depth = 0
  let inString = false
  let escaped = false
  const newline = () => '\n' + '  '.repeat(depth)

  for (let i = 0; i < request.length; i++) {
    const c = request[i]
    if (inString) {
      out += c
      if (escaped) escaped = false
      else if (c === '\\') escaped = true
      else if (c === '"') inString = false
    } else if (c === '"') {
      inString = true
      out += c
    } else if (c === '{' || c === '[') {
      const close = c === '{' ? '}' : ']'
      if (request[i + 1] === close) {
        out += c + close
        i++
      } else {
        depth++
        out += c + newline()
      }
    } else if (c === '}' || c === ']') {
      depth = Math.max(0, depth - 1)
      out += newline() + c
    } else if (c === ',') {
      out += c + newline()
    } else if (c === ':') {
      out += ': '
    } else {
      out += c
    }
  }
  return out
}
