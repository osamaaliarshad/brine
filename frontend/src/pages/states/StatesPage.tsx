import { useMemo } from 'react'
import { Link, useSearchParams } from 'react-router'
import { useStateFile, useStateFiles } from '@/api/queries'
import { PageHeader } from '@/components/PageHeader'
import { Card } from '@/components/ui'
import { highlightPython } from '@/lib/pythonHighlight'
import { highlightShell, isShellFile } from '@/lib/shellHighlight'
import { highlightYaml, isYamlFile, type Token, type TokenKind } from '@/lib/yamlHighlight'
import { FileTree } from '@/pages/states/FileTree'

function Empty({ children }: { children: React.ReactNode }) {
  return <div className="px-6 py-12 text-center text-muted">{children}</div>
}

// Each kind of token in a state file, in the theme's code colors.
const TOKEN_CLASS: Record<TokenKind, string> = {
  key: 'text-code-key',
  fn: 'text-code-fn',
  string: 'text-code-string',
  number: 'text-code-number',
  comment: 'text-code-comment italic',
  jinja: 'text-code-jinja',
  punct: 'text-muted',
}

/** A file's text with line numbers; Salt states, other YAML, Python and shell in color. */
function FileText({ content, path }: { content: string; path: string | null }) {
  const lines = useMemo(
    () =>
      isYamlFile(path)
        ? highlightYaml(content)
        : /\.py$/i.test(path ?? '')
          ? highlightPython(content)
          : isShellFile(path, content)
            ? highlightShell(content)
            : content.split('\n').map((text): Token[] => [{ text }]),
    [content, path],
  )
  return (
    <pre className="overflow-x-auto p-4 font-mono text-[13px] leading-relaxed sm:px-6">
      {lines.map((tokens, i) => (
        <div key={i} className="flex">
          <span className="w-10 shrink-0 pr-4 text-right text-muted select-none">{i + 1}</span>
          <code>
            {tokens.some((token) => token.text)
              ? tokens.map((token, j) => (
                  <span key={j} className={token.kind && TOKEN_CLASS[token.kind]}>
                    {token.text}
                  </span>
                ))
              : ' '}
          </code>
        </div>
      ))}
    </pre>
  )
}

function FilesTab() {
  const [params, setParams] = useSearchParams()
  const files = useStateFiles(true)
  const selected = params.get('file') ?? files.data?.find((f) => f.path === 'top.sls')?.path ?? files.data?.[0]?.path ?? null
  const file = useStateFile(selected)
  const open = (path: string) => {
    const next = new URLSearchParams(params)
    next.set('file', path)
    setParams(next, { replace: true })
  }
  if (files.isPending) return <Empty>Loading files…</Empty>
  if (files.isError) return <Empty>Couldn't list state files: {files.error.message}</Empty>
  if (files.data.length === 0) return <Empty>No files in the master's file roots.</Empty>
  return (
    // Beside the file, the tree takes the panel's height and scrolls within it.
    <div className="grid md:min-h-[28rem] md:grow md:grid-cols-[16rem_1fr]">
      <div className="border-b md:relative md:border-r md:border-b-0">
        <div className="flex max-h-72 flex-col md:absolute md:inset-0 md:max-h-none">
          <FileTree paths={[...new Set(files.data.map((f) => f.path))]} selected={selected} onOpen={open} />
        </div>
      </div>
      <div className="min-w-0">
        <div className="border-b px-4 py-3 font-mono text-sm sm:px-6">
          {file.data?.full_path ?? selected}
          {file.data?.truncated && <span className="ml-2 text-warn">(truncated)</span>}
        </div>
        {file.isPending ? (
          <p className="px-6 py-10 text-center text-muted">Loading…</p>
        ) : file.isError ? (
          <p className="px-6 py-10 text-center text-muted">Couldn't read {selected}: {file.error.message}</p>
        ) : (
          <FileText content={file.data.content} path={selected} />
        )}
      </div>
    </div>
  )
}

export function StatesPage() {
  return (
    <>
      <PageHeader title="States" subtitle="The state files in the master's file roots." />
      <Card fill className="overflow-hidden">
        <FilesTab />
      </Card>
      <p className="mt-3 text-sm text-muted">
        Results of state runs are under{' '}
        <Link to="/jobs?tab=states" className="text-accent hover:underline">
          Jobs › State runs
        </Link>
        .
      </p>
    </>
  )
}
