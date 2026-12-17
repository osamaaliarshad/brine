import { CircleCheck, Trash2 } from 'lucide-react'
import { useState } from 'react'
import { useEditWatch, useWatches } from '@/api/queries'
import type { MinionStatus, PackageWatch } from '@/api/types'
import { Select } from '@/components/Listbox'
import { MinionChip } from '@/components/MinionChip'
import { Card } from '@/components/ui'
import { cn } from '@/lib/cn'
import { formatAbsolute, formatRelative } from '@/lib/time'
import { CONTROL } from '@/pages/fleet/FleetToolbar'

const TARGET_TYPES = [
  { value: 'nodegroup', label: 'Nodegroup' },
  { value: 'glob', label: 'Glob' },
] as const

const FIELD = 'h-10 min-w-0 rounded-lg border bg-bg px-3 text-sm outline-none focus:border-accent'

function plural(n: number, word: string) {
  return `${n} ${word}${n === 1 ? '' : 's'}`
}

function Verdict({ watch }: { watch: PackageWatch }) {
  switch (watch.state) {
    case 'done':
      return (
        <span className="inline-flex items-center gap-1.5 font-medium text-online">
          <CircleCheck className="size-4" aria-hidden /> Gone from all {plural(watch.clean.length, 'minion')}: the
          state that removes it can go
        </span>
      )
    case 'present':
      return <span>Still on {plural(watch.present.length, 'minion')}</span>
    case 'waiting':
      return <span>Not seen, but {plural(watch.unseen.length, 'minion')} not read since the watch began</span>
    case 'no_minions':
      return <span className="text-muted">No minions match {watch.target}</span>
    case 'error':
      return <span className="text-danger">{watch.error}</span>
  }
}

function Watch({ watch, now, statusOf, canEdit }: {
  watch: PackageWatch
  now: number
  statusOf: Record<string, MinionStatus>
  canEdit: boolean
}) {
  const edit = useEditWatch()
  const done = watch.state === 'done'
  return (
    <Card className={cn('p-4 sm:p-5', done && 'border-online bg-online/5')}>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="font-mono font-semibold">{watch.package}</h3>
        <span className="flex items-center gap-3 text-sm text-muted">
          <span title={formatAbsolute(watch.created_at)}>
            on {watch.target_type} <span className="font-mono">{watch.target}</span> · since{' '}
            {formatRelative(watch.created_at, now)}
          </span>
          {canEdit && (
            <button
              type="button"
              aria-label={`Stop watching ${watch.package}`}
              title="Stop watching"
              disabled={edit.isPending}
              onClick={() => edit.mutate(watch.id)}
              className="rounded-md p-1 hover:bg-surface-2 hover:text-fg"
            >
              <Trash2 className="size-4" aria-hidden />
            </button>
          )}
        </span>
      </div>
      {watch.note && <p className="mt-1 text-sm text-muted">{watch.note}</p>}
      <p className="mt-3 text-sm">
        <Verdict watch={watch} />
      </p>
      {watch.present.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-2">
          {watch.present.map((p) => (
            <span key={p.minion_id} className="inline-flex items-center gap-1.5">
              <MinionChip id={p.minion_id} status={statusOf[p.minion_id]} />
              <span className="font-mono text-xs text-muted">{p.version}</span>
            </span>
          ))}
        </div>
      )}
      {watch.unseen.length > 0 && (
        <div className="mt-3 flex flex-wrap items-center gap-2 text-sm text-muted">
          Not read since:
          {watch.unseen.map((m) => (
            <MinionChip key={m} id={m} status={statusOf[m]} />
          ))}
        </div>
      )}
    </Card>
  )
}

function AddWatch() {
  const edit = useEditWatch()
  const [pkg, setPkg] = useState('')
  const [target, setTarget] = useState('')
  const [targetType, setTargetType] = useState<'nodegroup' | 'glob'>('nodegroup')
  const [note, setNote] = useState('')
  return (
    <form
      className="flex flex-wrap items-center gap-2"
      onSubmit={(event) => {
        event.preventDefault()
        edit.mutate(
          { package: pkg.trim(), target: target.trim(), target_type: targetType, note: note.trim() || null },
          { onSuccess: () => [setPkg, setTarget, setNote].forEach((set) => set('')) },
        )
      }}
    >
      <input aria-label="Package" placeholder="Package, e.g. foxglove-agent" value={pkg} onChange={(e) => setPkg(e.target.value)}
        required spellCheck={false} autoComplete="off" className={cn(FIELD, 'flex-1 basis-48 font-mono')} />
      <Select label="Target type" value={targetType} options={TARGET_TYPES} onChange={setTargetType}
        className="w-36" buttonClassName={cn(CONTROL, 'cursor-pointer')} />
      <input aria-label="Target" placeholder={targetType === 'glob' ? 'rover-*' : 'vehicles'} value={target}
        onChange={(e) => setTarget(e.target.value)} required spellCheck={false} autoComplete="off"
        className={cn(FIELD, 'w-40 font-mono')} />
      <input aria-label="Note" placeholder="Note, e.g. remove salt vehicle.foxglove_agent" value={note}
        onChange={(e) => setNote(e.target.value)} className={cn(FIELD, 'flex-1 basis-64')} />
      <button type="submit" disabled={edit.isPending} className={CONTROL}>Watch</button>
      {edit.isError && <p className="basis-full text-sm text-danger">{edit.error.message}</p>}
    </form>
  )
}

/** Packages being retired: each is watched until no minion in its target has it, so the Salt state
 * removing it can be deleted. Done ones also show on Issues. */
export function RetirementsView({ now, statusOf, canEdit }: {
  now: number
  statusOf: Record<string, MinionStatus>
  canEdit: boolean
}) {
  const query = useWatches()
  return (
    <div className="flex flex-col gap-3 border-t p-3 sm:gap-4 sm:p-4">
      <p className="text-sm text-muted">
        A package a Salt state removes, watched until none of its minions has it and each has had its packages read since
        the watch began. Then the state can go.
      </p>
      {canEdit && <AddWatch />}
      {query.isPending ? (
        <p className="py-6 text-center text-muted">Loading watches…</p>
      ) : query.isError ? (
        <p className="py-6 text-center text-muted">Couldn't load watches: {query.error.message}</p>
      ) : query.data.length === 0 ? (
        <p className="py-6 text-center text-muted">Nothing is being watched.</p>
      ) : (
        <div className="grid gap-3 sm:gap-4 lg:grid-cols-2">
          {query.data.map((w) => (
            <Watch key={w.id} watch={w} now={now} statusOf={statusOf} canEdit={canEdit} />
          ))}
        </div>
      )}
    </div>
  )
}
