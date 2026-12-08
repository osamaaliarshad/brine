import { describe, expect, it } from 'vitest'
import { highlightPython } from '@/lib/pythonHighlight'

const tokens = (source: string) => highlightPython(source).map((line) => line.map((t) => [t.text, t.kind ?? '']))

describe('highlightPython', () => {
  it('colors keywords, definitions, strings, numbers and comments', () => {
    expect(tokens('def tailscale():  # grain\n    return {"ip": None, "n": 3}')).toEqual([
      [['def', 'jinja'], [' ', ''], ['tailscale', 'fn'], ['():  ', ''], ['# grain', 'comment']],
      [['    ', ''], ['return', 'jinja'], [' {', ''], ['"ip"', 'string'], [': ', ''], ['None', 'key'], [', ', ''], ['"n"', 'string'], [': ', ''], ['3', 'number'], ['}', '']],
    ])
  })

  it('keeps a docstring across lines, and every character', () => {
    const source = '@decorator\ndef f():\n    """Two\n    lines # not a comment"""\n    x_1 = f"{y}"\n'
    expect(tokens(source)[2]).toEqual([['    ', ''], ['"""Two', 'string']])
    expect(tokens(source)[3]).toEqual([['    lines # not a comment"""', 'string']])
    expect(tokens(source)[0]).toEqual([['@decorator', 'fn']])
    expect(highlightPython(source).map((l) => l.map((t) => t.text).join('')).join('\n')).toBe(source)
  })
})
