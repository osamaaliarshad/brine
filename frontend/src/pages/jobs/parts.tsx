import { CircleCheck, CircleDashed, CircleX } from 'lucide-react'
import { Link } from 'react-router'
import type { JobSummary, StateDot, StateResult } from '@/api/types'
import { JsonTree } from '@/components/JsonView'
import { Pill } from '@/components/ui'
import { cn } from '@/lib/cn'

export function Target({ job }: { job: Pick<JobSummary, 'kind' | 'target' | 'target_type'> }) {
  if (job.kind === 'runner') return <span className="text-muted">master</span>
  if (!job.target) return <span className="text-muted">—</span>
  return (
    <span className="inline-flex items-center gap-1.5">
      <Pill title={job.target}>{job.target}</Pill>
      {job.target_type && job.target_type !== 'glob' && (
        <span className="text-xs text-muted">{job.target_type}</span>
      )}
    </span>
  )
}

/** "4/4 ✓", "3/4 · 1 failed", "2/4 · 1 caught up · 1 waiting to catch up", "0/2 returned". */
export function JobOutcome({ job }: { job: JobSummary }) {
  const pending = job.expected > 0 ? job.expected - job.returned - job.caught_up - job.catching_up : 0
  // Minions that missed it: answered a catch-up run of it later, or may yet.
  const late = (
    <>
      {job.caught_up > 0 && <span className="text-muted">· {job.caught_up} caught up</span>}
      {job.catching_up > 0 && <span className="text-muted">· {job.catching_up} waiting to catch up</span>}
    </>
  )
  if (job.failed > 0)
    return (
      <span className="inline-flex items-center gap-1.5 text-danger">
        <CircleX className="size-4" aria-hidden />
        {job.failed} failed
        {job.expected > 0 && <span className="text-muted">· {job.returned}/{job.expected}</span>}
        {late}
      </span>
    )
  if (job.returned === 0 && job.caught_up === 0)
    return (
      <span className="inline-flex items-center gap-1.5 text-muted">
        <CircleDashed className="size-4" aria-hidden />
        {job.expected > 0 ? `0/${job.expected} returned` : 'No return'}
        {late}
      </span>
    )
  // Neutral while some may still catch up: not done, but nothing's wrong either.
  const colour = pending ? 'text-warn' : job.catching_up ? undefined : 'text-online'
  return (
    <span className={cn('inline-flex items-center gap-1.5', colour)}>
      <CircleCheck className="size-4" aria-hidden />
      {job.expected > 0 ? `${job.returned}/${job.expected}` : 'Done'}
      {late}
      {pending > 0 && <span className="text-muted">· {pending} missing</span>}
    </span>
  )
}

function dotClass(state: Pick<StateDot, 'result' | 'changed'>): string {
  if (state.result === false) return 'bg-danger'
  if (state.result === null) return 'bg-warn'
  return state.changed ? 'bg-online' : 'bg-online/35'
}

function dotLabel(state: Pick<StateDot, 'result' | 'changed'>): string {
  if (state.result === false) return 'failed'
  if (state.result === null) return 'would change (test)'
  return state.changed ? 'changed' : 'ok, no change'
}

/** One square per state, like SaltGUI's highstate view. Long runs show counts instead. */
export function StateDots({ states, max = 60 }: { states: StateDot[]; max?: number }) {
  if (states.length > max) return null
  return (
    <div className="flex max-w-md flex-wrap gap-1" role="list" aria-label="States">
      {states.map((s, i) => (
        <span
          key={`${s.id}-${i}`}
          role="listitem"
          title={`${s.function} ${s.id}: ${dotLabel(s)}`}
          aria-label={`${s.id}: ${dotLabel(s)}`}
          className={cn('size-3 rounded-[3px]', dotClass(s))}
        />
      ))}
    </div>
  )
}

export function StateLegend() {
  const items: [string, Pick<StateDot, 'result' | 'changed'>][] = [
    ['ok', { result: true, changed: false }],
    ['changed', { result: true, changed: true }],
    ['would change', { result: null, changed: false }],
    ['failed', { result: false, changed: false }],
  ]
  return (
    <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted">
      {items.map(([label, s]) => (
        <span key={label} className="inline-flex items-center gap-1.5">
          <span className={cn('size-2.5 rounded-[3px]', dotClass(s))} aria-hidden />
          {label}
        </span>
      ))}
    </div>
  )
}

const CODE = 'mt-1.5 max-h-80 overflow-auto rounded-md border bg-surface-2 px-3 py-2 font-mono text-[13px] whitespace-pre'

/** What a state changed (or would): cmd.run's command and a file's diff as code, anything else as a tree. */
function Changes({ state }: { state: StateResult }) {
  const { cmd, diff, ...rest } = state.changes ?? {}
  const more = Object.keys(rest).length > 0
  return (
    <>
      {typeof cmd === 'string' && (
        <pre className={CODE} aria-label="Command">
          {cmd.trimEnd()}
        </pre>
      )}
      {typeof diff === 'string' && (
        <pre className={CODE} aria-label="Diff">
          {diff.trimEnd()}
        </pre>
      )}
      {more && (
        <div className="mt-1.5 text-fg">
          <JsonTree value={typeof cmd === 'string' || typeof diff === 'string' ? rest : state.changes} expandDepth={2} />
        </div>
      )}
    </>
  )
}

export function StateTable({ states }: { states: StateResult[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[640px] table-fixed text-sm">
        <thead className="text-left text-xs uppercase tracking-wider text-muted">
          <tr>
            <th className="w-8 py-2 pr-2 font-medium" aria-label="Result" />
            <th className="w-1/3 py-2 pr-4 font-medium">State</th>
            <th className="py-2 pr-4 font-medium">Comment</th>
            <th className="w-20 py-2 text-right font-medium">Time</th>
          </tr>
        </thead>
        <tbody>
          {states.map((s, i) => (
            <tr key={`${s.id}-${i}`} className="border-t align-top">
              <td className="py-2 pr-2">
                <span className={cn('mt-1 block size-3 rounded-[3px]', dotClass(s))} title={dotLabel(s)} />
              </td>
              <td className="py-2 pr-4">
                <div className="font-medium break-words">{s.id}</div>
                <div className="font-mono text-xs break-all text-muted">
                  {s.function}
                  {s.name && s.name !== s.id && ` · ${s.name.trim().split('\n')[0]}`}
                  {s.sls && ` · ${s.sls}`}
                </div>
                {s.result === null ? (
                  <span className="mt-0.5 inline-block rounded bg-warn/15 px-1 text-xs text-warn">would change</span>
                ) : (
                  s.changed && <span className="mt-0.5 inline-block rounded bg-online/15 px-1 text-xs text-online">changed</span>
                )}
                <div className="text-xs text-muted">
                  {s.jid && (
                    <Link to={`/jobs/${s.jid}`} className="text-accent hover:underline">
                      its job
                    </Link>
                  )}
                </div>
              </td>
              <td className="min-w-0 py-2 pr-4">
                {/* What would change is often only in the comment (test mode, nothing in changes). */}
                <div
                  className={cn(
                    'font-mono text-[13px] break-words whitespace-pre-wrap',
                    s.result === true && !s.changed ? 'text-muted' : 'text-fg',
                  )}
                >
                  {s.comment.trimEnd() || '—'}
                </div>
                <Changes state={s} />
              </td>
              <td className="py-2 text-right whitespace-nowrap text-muted tabular-nums">
                {s.duration_ms === null ? '—' : `${s.duration_ms < 1000 ? Math.round(s.duration_ms) + ' ms' : (s.duration_ms / 1000).toFixed(1) + ' s'}`}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
