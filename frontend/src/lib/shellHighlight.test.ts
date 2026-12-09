import { describe, expect, it } from 'vitest'
import { highlightShell, isShellFile } from '@/lib/shellHighlight'

const tokens = (source: string) => highlightShell(source).map((line) => line.map((t) => [t.text, t.kind ?? '']))

describe('highlightShell', () => {
  it('colors the #! line, comments, keywords, variables, strings and function names', () => {
    expect(tokens('#!/bin/bash\nset -e  # stop\nmain() {\n  if [ "$1" = up ]; then echo ${HOME} $# 3; fi\n}')).toEqual([
      [['#!/bin/bash', 'comment']],
      [['set -e  ', ''], ['# stop', 'comment']],
      [['main', 'fn'], ['() {', '']],
      [
        ['  ', ''], ['if', 'jinja'], [' [ ', ''], ['"$1"', 'string'], [' = up ]; ', ''], ['then', 'jinja'],
        [' echo ', ''], ['${HOME}', 'key'], [' ', ''], ['$#', 'key'], [' ', ''], ['3', 'number'], ['; ', ''], ['fi', 'jinja'],
      ],
      [['}', '']],
    ])
  })

  it("keeps every character, and doesn't color words that only contain a keyword", () => {
    const source = "apt-get install -y done-thing 'a\nb' x#y\n"
    expect(highlightShell(source).map((l) => l.map((t) => t.text).join('')).join('\n')).toBe(source)
    expect(tokens(source)[0]).toEqual([['apt-get install -y done-thing ', ''], ["'a", 'string']])
    expect(tokens(source)[1]).toEqual([["b'", 'string'], [' x#y', '']])
  })

  it('knows a script by its name or its #! line', () => {
    expect(isShellFile('install-minion.sh', '')).toBe(true)
    expect(isShellFile('bin/bringup', '#!/usr/bin/env bash\n')).toBe(true)
    expect(isShellFile('bin/tool', '#!/usr/bin/env python3\n')).toBe(false)
  })
})
