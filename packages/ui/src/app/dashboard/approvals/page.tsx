'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { User } from '@supabase/supabase-js'
import { Header } from '@/components/header'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { authenticatedFetch, handleApiError, safeErrorMessage } from '@/lib/api'
import { createClient } from '@/lib/supabase/client'
import { APPROVAL_STATUSES, Approval, ApprovalStatus, STATUS_LABEL } from '@/lib/approvals'

export default function ApprovalsPage() {
  const router = useRouter()
  const [supabase] = useState(() => createClient())
  const [user, setUser] = useState<User | null>(null)
  const [status, setStatus] = useState<ApprovalStatus>('pending')
  const [approvals, setApprovals] = useState<Approval[]>([])
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    // An answer for a status the person has left behind is dropped.
    let current = true
    const load = async () => {
      setLoading(true)
      setError(null)
      setApprovals([])
      const { data: { session } } = await supabase.auth.getSession()
      if (!session) {
        router.push('/login')
        return
      }
      setUser(session.user)
      try {
        const response = await authenticatedFetch(
          `${process.env.NEXT_PUBLIC_API_URL}/v1/mcp/approvals?status=${status}`, {}, session.access_token)
        if (response.ok) {
          const body = await response.json()
          if (current) setApprovals(body.approvals)
        } else {
          const message = await handleApiError(response)
          if (current) setError(message)
        }
      } catch (e) {
        if (current) setError(safeErrorMessage(e))
      }
      if (current) setLoading(false)
    }
    load()
    return () => {
      current = false
    }
  }, [router, supabase, status])

  return (
    <div className="min-h-screen bg-slate-50">
      <Header user={user} title="Tool approvals" />
      <main className="max-w-4xl mx-auto px-4 sm:px-6 lg:px-8 py-12 space-y-6">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">Tool approvals</h1>
          <p className="text-slate-600 mt-1">
            Calls to tools that need a person. An owner or admin who did not make the call decides.
          </p>
        </div>

        <div className="flex flex-wrap gap-2" role="group" aria-label="Filter by status">
          {APPROVAL_STATUSES.map((s) => (
            <Button
              key={s}
              size="sm"
              variant={s === status ? 'default' : 'outline'}
              aria-pressed={s === status}
              onClick={() => setStatus(s)}
            >
              {STATUS_LABEL[s]}
            </Button>
          ))}
        </div>

        {error && (
          <div role="alert" className="rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-800">
            {error}
          </div>
        )}

        {loading && <Skeleton className="h-40 w-full rounded-xl" />}

        {!loading && !error && approvals.length === 0 && (
          <p className="rounded-xl border border-slate-200 bg-white p-6 text-sm text-slate-600">
            No requests with this status.
          </p>
        )}

        <ul className="space-y-3">
          {approvals.map((approval) => (
            <li key={approval.id}>
              <Link
                href={`/dashboard/approvals/${approval.id}`}
                className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-200 bg-white p-4 hover:border-[#0066FF]"
              >
                <span className="font-semibold text-slate-900 break-all">
                  <bdi>{approval.tool_name}</bdi>
                </span>
                {approval.risk_level && <Badge variant="secondary">{approval.risk_level} risk</Badge>}
                <span className="ml-auto text-sm text-slate-500">{new Date(approval.created_at).toLocaleString()}</span>
              </Link>
            </li>
          ))}
        </ul>
      </main>
    </div>
  )
}
