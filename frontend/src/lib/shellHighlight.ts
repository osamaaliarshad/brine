// Colors for shell scripts (install, bring-up and helper scripts in the file roots), as an
// editor shows them. A tokenizer, not a parser: every character is kept.
import { byLine } from '@/lib/pythonHighlight'
import type { Token, TokenKind } from '@/lib/yamlHighlight'

const KEYWORDS =
  'if then else elif fi for while until do done case esac in function select return exit local export readonly declare unset shift break continue source time'

const PATTERN = new RegExp(
  [
    /(^#![^\n]*)/.source, // shebang
    /((?<![^\s;|&(])#[^\n]*)/.source, // a comment: # starting a word ($# isn't one)
    // shortcut: a variable inside "double quotes" isn't colored apart from the string; fine to read by.
    /("(?:[^"\\]|\\[\s\S])*"?|'[^']*'?)/.source,
    /(\$(?:\{[^}\n]*\}?|[A-Za-z_]\w*|[@*#?$!0-9-]))/.source, // a variable
    /([A-Za-z_][\w-]*)(?=\s*\(\s*\))/.source, // a function's name where it's defined
    `(?<![\\w-])(${KEYWORDS.replaceAll(' ', '|')})(?![\\w-])`,
    /(?<![\w.-])(\d+)(?![\w.-])/.source, // a number on its own
  ].join('|'),
  'g',
)

/** Each line's tokens. */
export function highlightShell(source: string): Token[][] {
  const flat: Token[] = []
  const push = (text: string, kind?: TokenKind) => text && flat.push(kind ? { text, kind } : { text })
  let at = 0
  for (const m of source.matchAll(PATTERN)) {
    push(source.slice(at, m.index))
    const [, shebang, comment, string, variable, fn, keyword, number] = m
    if (shebang || comment) push((shebang ?? comment)!, 'comment')
    else if (string) push(string, 'string')
    else if (variable) push(variable, 'key')
    else if (fn) push(fn, 'fn')
    else if (keyword) push(keyword, 'jinja')
    else push(number!, 'number')
    at = m.index + m[0].length
  }
  push(source.slice(at))
  return byLine(flat)
}

/** A shell script, by its name or its #! line. */
export function isShellFile(path: string | null, content: string): boolean {
  return /\.(?:sh|bash)$/i.test(path ?? '') || /^#![^\n]*\b(?:ba|z|da|k)?sh\b/.test(content)
}
