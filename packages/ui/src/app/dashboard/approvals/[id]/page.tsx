'use client'

import { useCallback, useEffect, useState } from 'react'
import Link from 'next/link'
import { useParams, useRouter } from 'next/navigation'
import { User } from '@supabase/supabase-js'
import { Header } from '@/components/header'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { Textarea } from '@/components/ui/textarea'
import { authenticatedFetch, handleApiError, safeErrorMessage } from '@/lib/api'
import { createClient } from '@/lib/supabase/client'
import { Approval, STATUS_LABEL, indentRequest, whatHappened } from '@/lib/approvals'

const when = (value: string | null) => (value ? new Date(value).toLocaleString() : '')

export default function ApprovalPage() {
  const { id } = useParams<{ id: string }>()
  const router = useRouter()
  const [supabase] = useState(() => createClient())
  const [user, setUser] = useState<User | null>(null)
  const [approval, setApproval] = useState<Approval | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [reason, setReason] = useState('')
  const [loading, setLoading] = useState(true)
  const [deciding, setDeciding] = useState(false)

  const url = `${process.env.NEXT_PUBLIC_API_URL}/v1/mcp/approvals/${encodeURIComponent(id)}`

  const token = useCallback(async () => {
    const { data: { session } } = await supabase.auth.getSession()
    if (!session) router.push('/login')
    return session
  }, [router, supabase])

  const load = useCallback(async () => {
    const session = await token()
    if (!session) return
    setUser(session.user)
    try {
      const response = await authenticatedFetch(url, {}, session.access_token)
      if (response.ok) setApproval((await response.json()).approval)
      else setError(await handleApiError(response))
    } catch (e) {
      setError(safeErrorMessage(e))
    }
    setLoading(false)
  }, [token, url])

  useEffect(() => {
    load()
  }, [load])

  const decide = async (action: 'approve' | 'reject') => {
    const session = await token()
    if (!session) return
    setDeciding(true)
    setError(null)
    try {
      const body = { action, reason: action === 'reject' && reason.trim() ? reason.trim() : undefined }
      const response = await authenticatedFetch(url, { method: 'POST', body: JSON.stringify(body) }, session.access_token)
      if (!response.ok) setError(await handleApiError(response))
    } catch (e) {
      setError(safeErrorMessage(e))
    }
    // Read it again whatever the answer: someone else may have decided first.
    await load()
    setDeciding(false)
  }

  const ownCall = approval !== null && approval.requested_by === user?.id

  return (
    <div className="min-h-screen bg-slate-50">
      <Header user={user} title="Tool approval" />
      <main className="max-w-4xl mx-auto px-4 sm:px-6 lg:px-8 py-12 space-y-6">
        <Link href="/dashboard/approvals" className="text-sm text-[#0066FF] hover:underline">
          All requests
        </Link>

        {error && (
          <div role="alert" className="rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-800">
            {error}
          </div>
        )}

        {loading && <Skeleton className="h-64 w-full rounded-xl" />}

        {approval && (
          <section className="rounded-xl border border-slate-200 bg-white p-6 space-y-6">
            <div className="flex flex-wrap items-center gap-3">
              <h1 className="text-2xl font-bold text-slate-900 break-all">
                <bdi>{approval.tool_name}</bdi>
              </h1>
              <Badge variant="outline">{STATUS_LABEL[approval.status]}</Badge>
              {approval.risk_level && <Badge variant="secondary">{approval.risk_level} risk</Badge>}
            </div>

            <p className="text-slate-700">{whatHappened(approval)}</p>

            <div>
              <h2 className="text-sm font-semibold text-slate-900 mb-2">The exact call</h2>
              {approval.request ? (
                <pre
                  dir="ltr"
                  style={{ unicodeBidi: 'bidi-override' }}
                  className="overflow-x-auto whitespace-pre-wrap break-all rounded-lg bg-slate-900 p-4 text-sm text-slate-100"
                >
                  {indentRequest(approval.request)}
                </pre>
              ) : (
                <p className="text-sm text-slate-600">No exact call is recorded for this request, so it can send nothing.</p>
              )}
              <p className="mt-2 text-xs text-slate-500">
                Characters you could not see, or that would reorder the text, are written as \uXXXX. Letters
                of different alphabets that look alike are shown as they are.
              </p>
              {approval.request_sha256 && (
                <p className="mt-1 text-xs text-slate-500 break-all">SHA-256 {approval.request_sha256}</p>
              )}
            </div>

            <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-[auto_1fr]">
              <dt className="text-slate-500">Asked</dt>
              <dd className="text-slate-900">{when(approval.created_at)}</dd>
              <dt className="text-slate-500">Asked by user</dt>
              <dd className="text-slate-900 break-all">{approval.requested_by}</dd>
              <dt className="text-slate-500">Agent session</dt>
              <dd className="text-slate-900 break-all">{approval.agent_session_id}</dd>
              {(approval.status === 'pending' || approval.status === 'approved') && (
                <>
                  <dt className="text-slate-500">{approval.status === 'pending' ? 'Waits until' : 'Usable until'}</dt>
                  <dd className="text-slate-900">{when(approval.expires_at)}</dd>
                </>
              )}
              {approval.decided_by && (
                <>
                  <dt className="text-slate-500">Decided by user</dt>
                  <dd className="text-slate-900 break-all">{approval.decided_by}, {when(approval.decided_at)}</dd>
                </>
              )}
              {approval.used_at && (
                <>
                  <dt className="text-slate-500">Sent</dt>
                  <dd className="text-slate-900">{when(approval.used_at)}</dd>
                </>
              )}
              {approval.rejection_reason && (
                <>
                  <dt className="text-slate-500">Reason</dt>
                  <dd className="text-slate-900 break-words"><bdi>{approval.rejection_reason}</bdi></dd>
                </>
              )}
            </dl>

            {approval.status === 'pending' && (
              <div className="space-y-3 border-t border-slate-200 pt-4">
                {ownCall ? (
                  <p className="text-sm text-slate-700">You made this call, so another owner or admin decides it.</p>
                ) : (
                  <>
                    <Textarea
                      aria-label="Reason for rejecting"
                      placeholder="Reason for rejecting (optional)"
                      maxLength={500}
                      value={reason}
                      onChange={(e) => setReason(e.target.value)}
                    />
                    <div className="flex gap-3">
                      <Button onClick={() => decide('approve')} disabled={deciding || !approval.request}>
                        Approve this call
                      </Button>
                      <Button variant="outline" onClick={() => decide('reject')} disabled={deciding}>
                        Reject
                      </Button>
                    </div>
                  </>
                )}
              </div>
            )}
          </section>
        )}
      </main>
    </div>
  )
}
