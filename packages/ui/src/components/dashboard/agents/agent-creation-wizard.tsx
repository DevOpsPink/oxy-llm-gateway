'use client'

/**
 * AI Agent Creation Wizard
 * ========================
 *
 * Two steps:
 * 1. Identity (name, description, project)
 * 2. Launch (review and create)
 *
 * The form holds only what the engine acts on. What limits an agent is set
 * elsewhere, and the review step says where.
 */

import { useCallback, useEffect, useState } from 'react'
import Link from 'next/link'
import { motion, AnimatePresence } from 'framer-motion'
import { Bot, Rocket, ChevronRight, ChevronLeft, Check, Sparkles } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { Card, CardContent } from '@/components/ui/card'
import { toast } from 'sonner'
import confetti from 'canvas-confetti'
import { createClient } from '@/lib/supabase/client'
import { authenticatedFetch, handleApiError, safeErrorMessage } from '@/lib/api'
import { agentCreateBody } from '@/lib/agent-create'

// ============================================================================
// TYPES
// ============================================================================

interface AgentConfig {
  name: string
  description: string
  projectId: string
}

type Project = { id: string; name: string }

interface WizardStep {
  id: number
  title: string
  icon: React.ReactNode
}

// ============================================================================
// CONSTANTS
// ============================================================================

const DEFAULT_CONFIG: AgentConfig = {
  name: '',
  description: '',
  projectId: '',
}

// Each line is what the engine does today. Change one only with the code it describes.
const WHAT_APPLIES = [
  'Spend is capped by the budget of the project whose API key sends the request, where that project has one. An agent has no cap of its own.',
  'A model request whose messages or tool definitions hold an API key, token, private key or card number the gateway recognizes is refused before it reaches the provider. A tool call that holds one is refused when the tool is high or critical risk, or needs approval.',
  'Pausing the agent, or stopping a session, refuses the requests that name it in X-Oxy-Agent-Id or X-Oxy-Session-Id, and the tool calls of that session.',
  'A new session is refused while the agent has 10 pending or running ones.',
  'A tool call waits when requires_approval is set on its MCP server or on the tool. An owner or admin other than the caller decides it on the Approvals page, and the approved call is sent again.',
]

async function sessionToken(): Promise<string> {
  const { data: { session } } = await createClient().auth.getSession()
  if (!session?.access_token) throw new Error('Please sign in to create an agent')
  return session.access_token
}

// ============================================================================
// STEP COMPONENTS
// ============================================================================

function StepIdentity({
  config,
  onChange,
  projects,
  projectsError,
  onRetry,
}: {
  config: AgentConfig
  onChange: (updates: Partial<AgentConfig>) => void
  projects: Project[] | null
  projectsError: string | null
  onRetry: () => void
}) {
  return (
    <motion.div
      initial={{ opacity: 0, x: 20 }}
      animate={{ opacity: 1, x: 0 }}
      exit={{ opacity: 0, x: -20 }}
      className="space-y-6"
    >
      <div className="text-center mb-8">
        <h2 className="text-2xl font-bold bg-linear-to-r from-[#0066FF] to-[#00AAFF] bg-clip-text text-transparent">
          Give Your Agent an Identity
        </h2>
        <p className="text-slate-500 mt-2">
          A name, a purpose and the project it belongs to
        </p>
      </div>

      <div className="space-y-2">
        <Label htmlFor="name" className="text-sm font-semibold">Agent Name</Label>
        <Input
          id="name"
          value={config.name}
          onChange={(e) => onChange({ name: e.target.value })}
          placeholder="e.g., Support Bot, Code Assistant, Research Agent"
          className="text-lg py-6"
          maxLength={50}
        />
        <p className="text-xs text-slate-500">At least 3 characters, {config.name.length}/50</p>
      </div>

      <div className="space-y-2">
        <Label htmlFor="description" className="text-sm font-semibold">What will this agent do?</Label>
        <Textarea
          id="description"
          value={config.description}
          onChange={(e) => onChange({ description: e.target.value })}
          placeholder="Describe the agent's purpose and tasks"
          className="min-h-[100px] resize-none"
          maxLength={500}
        />
        <p className="text-xs text-slate-500">{config.description.length}/500 characters</p>
      </div>

      <div className="space-y-2">
        <Label htmlFor="project" className="text-sm font-semibold">Project</Label>
        {projectsError ? (
          <div role="alert" className="flex items-center justify-between gap-3 text-sm text-red-600">
            <span>Could not load your projects: {projectsError}</span>
            <Button type="button" variant="outline" size="sm" onClick={onRetry}>Try again</Button>
          </div>
        ) : projects === null ? (
          <p className="text-sm text-slate-500">Loading your projects...</p>
        ) : projects.length === 0 ? (
          <p className="text-sm text-slate-500">
            An agent belongs to a project, and there is none yet.{' '}
            <Link href="/dashboard" className="text-[#0066FF] underline">Create one on the dashboard</Link>.
          </p>
        ) : (
          <select
            id="project"
            value={config.projectId}
            onChange={(e) => onChange({ projectId: e.target.value })}
            className="w-full h-10 rounded-md border border-input bg-background px-3 text-sm"
          >
            <option value="" disabled>Choose a project</option>
            {projects.map(project => (
              <option key={project.id} value={project.id}>{project.name}</option>
            ))}
          </select>
        )}
      </div>
    </motion.div>
  )
}

function StepLaunch({
  config,
  projectName,
  isCreating,
  onCreate,
}: {
  config: AgentConfig
  projectName: string
  isCreating: boolean
  onCreate: () => void
}) {
  return (
    <motion.div
      initial={{ opacity: 0, x: 20 }}
      animate={{ opacity: 1, x: 0 }}
      exit={{ opacity: 0, x: -20 }}
      className="space-y-6"
    >
      <div className="text-center mb-8">
        <h2 className="text-2xl font-bold bg-linear-to-r from-[#0066FF] to-[#00AAFF] bg-clip-text text-transparent">
          Ready to Launch
        </h2>
        <p className="text-slate-500 mt-2">
          Review your agent
        </p>
      </div>

      <Card className="border-2 border-[#0066FF]/20">
        <CardContent className="pt-6 space-y-3">
          <h3 className="text-xl font-bold">{config.name}</h3>
          <p className="text-sm text-slate-500">{config.description || 'No description'}</p>
          <p className="text-sm">
            <span className="text-slate-500">Project: </span>
            <span className="font-medium">{projectName}</span>
          </p>
        </CardContent>
      </Card>

      <div className="space-y-2">
        <h3 className="text-sm font-semibold">What applies to this agent</h3>
        <ul className="list-disc pl-5 space-y-1 text-sm text-slate-500">
          {WHAT_APPLIES.map(line => <li key={line}>{line}</li>)}
        </ul>
      </div>

      <Button
        onClick={onCreate}
        disabled={isCreating}
        className="w-full py-6 text-lg bg-linear-to-r from-[#0066FF] to-[#00AAFF] hover:from-[#0055DD] hover:to-[#0099DD] shadow-lg shadow-[#0066FF]/30"
      >
        {isCreating ? (
          <>
            <motion.div
              animate={{ rotate: 360 }}
              transition={{ repeat: Infinity, duration: 1, ease: 'linear' }}
              className="mr-2"
            >
              <Sparkles className="w-5 h-5" />
            </motion.div>
            Creating Agent...
          </>
        ) : (
          <>
            <Rocket className="w-5 h-5 mr-2" />
            Launch Agent
          </>
        )}
      </Button>
    </motion.div>
  )
}

// ============================================================================
// MAIN COMPONENT
// ============================================================================

interface AgentCreationWizardProps {
  onComplete: (agentId: string) => void
  onCancel: () => void
}

export function AgentCreationWizard({ onComplete, onCancel }: AgentCreationWizardProps) {
  const apiUrl = process.env.NEXT_PUBLIC_API_URL
  const [step, setStep] = useState(0)
  const [config, setConfig] = useState<AgentConfig>(DEFAULT_CONFIG)
  const [isCreating, setIsCreating] = useState(false)
  const [projects, setProjects] = useState<Project[] | null>(null)
  const [projectsError, setProjectsError] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)

  const steps: WizardStep[] = [
    { id: 0, title: 'Identity', icon: <Bot className="w-4 h-4" /> },
    { id: 1, title: 'Launch', icon: <Rocket className="w-4 h-4" /> },
  ]

  const updateConfig = useCallback((updates: Partial<AgentConfig>) => {
    setConfig(prev => ({ ...prev, ...updates }))
  }, [])

  useEffect(() => {
    let stale = false
    const load = async () => {
      const response = await authenticatedFetch(`${apiUrl}/management/projects`, {}, await sessionToken())
      if (!response.ok) throw new Error(await handleApiError(response))
      return (await response.json()) as Project[]
    }
    load()
      .then((list) => {
        if (stale) return
        setProjects(list)
        // With one project there is nothing to choose.
        if (list.length === 1) updateConfig({ projectId: list[0].id })
      })
      .catch((error) => { if (!stale) setProjectsError(safeErrorMessage(error)) })
    return () => { stale = true }
  }, [apiUrl, attempt, updateConfig])

  const retryProjects = () => {
    setProjectsError(null)
    setAttempt(n => n + 1)
  }

  const canProgress = () => config.name.trim().length >= 3 && !!config.projectId

  const handleCreate = async () => {
    setIsCreating(true)

    try {
      const response = await authenticatedFetch(
        `${apiUrl}/v1/agents`,
        { method: 'POST', body: JSON.stringify(agentCreateBody(config)) },
        await sessionToken()
      )
      if (!response.ok) throw new Error(await handleApiError(response))

      const data = await response.json()

      confetti({
        particleCount: 100,
        spread: 70,
        origin: { y: 0.6 },
        colors: ['#0066FF', '#00AAFF', '#22C55E']
      })

      toast.success('Agent created', {
        description: `${config.name.trim()} is ready`
      })

      onComplete(data.agent.id)

    } catch (error) {
      toast.error('Failed to create agent', {
        description: safeErrorMessage(error)
      })
    } finally {
      setIsCreating(false)
    }
  }

  return (
    <div className="max-w-2xl mx-auto text-foreground">
      <div className="flex items-center justify-center mb-8">
        {steps.map((s, i) => (
          <div key={s.id} className="flex items-center">
            <button
              onClick={() => i < step && setStep(i)}
              disabled={i > step}
              className={`flex items-center gap-2 px-3 py-2 rounded-lg transition-all ${
                i === step
                  ? 'bg-[#0066FF] text-white shadow-lg shadow-[#0066FF]/30'
                  : i < step
                    ? 'bg-green-100 text-green-700 hover:bg-green-200'
                    : 'bg-slate-100 text-slate-500'
              }`}
            >
              {i < step ? <Check className="w-4 h-4" /> : s.icon}
              <span className="hidden sm:inline text-sm font-medium">{s.title}</span>
            </button>
            {i < steps.length - 1 && (
              <ChevronRight className={`w-4 h-4 mx-1 ${i < step ? 'text-green-500' : 'text-slate-300'}`} />
            )}
          </div>
        ))}
      </div>

      <AnimatePresence mode="wait">
        {step === 0 && (
          <StepIdentity
            key="identity"
            config={config}
            onChange={updateConfig}
            projects={projects}
            projectsError={projectsError}
            onRetry={retryProjects}
          />
        )}
        {step === 1 && (
          <StepLaunch
            key="launch"
            config={config}
            projectName={projects?.find(p => p.id === config.projectId)?.name ?? ''}
            isCreating={isCreating}
            onCreate={handleCreate}
          />
        )}
      </AnimatePresence>

      <div className="flex justify-between mt-8">
        <Button
          variant="outline"
          onClick={() => step > 0 ? setStep(step - 1) : onCancel()}
        >
          <ChevronLeft className="w-4 h-4 mr-1" />
          {step === 0 ? 'Cancel' : 'Back'}
        </Button>

        {step === 0 && (
          <Button
            onClick={() => setStep(1)}
            disabled={!canProgress()}
            className="bg-[#0066FF] hover:bg-[#0055DD]"
          >
            Continue
            <ChevronRight className="w-4 h-4 ml-1" />
          </Button>
        )}
      </div>
    </div>
  )
}

export default AgentCreationWizard
