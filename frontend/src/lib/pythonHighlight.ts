// Colors for Python (custom grains, beacons, modules in the file roots), as an editor shows them.
// A tokenizer, not a parser: every character is kept, so each line reads as it is in the file.
import type { Token, TokenKind } from '@/lib/yamlHighlight'

const KEYWORDS =
  'and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield match case'
const CONSTANTS = 'True False None self cls'

const PATTERN = new RegExp(
  [
    /(#[^\n]*)/.source, // comment
    // strings, triple-quoted ones across lines (an unclosed one runs to the end)
    /((?:[rRbBuUfF]{1,2})?(?:"""[\s\S]*?(?:"""|$(?![\s\S]))|'''[\s\S]*?(?:'''|$(?![\s\S]))|"(?:[^"\\\n]|\\.)*"?|'(?:[^'\\\n]|\\.)*'?))/.source,
    /(@[\w.]+)/.source, // decorator
    /\b(def|class)(\s+)(\w+)/.source, // a definition and its name
    `\\b(${KEYWORDS.replaceAll(' ', '|')})\\b`,
    `\\b(${CONSTANTS.replaceAll(' ', '|')})\\b`,
    /\b(0[xXoObB][\da-fA-F_]+|\d[\d_]*(?:\.\d*)?(?:[eE][-+]?\d+)?j?)\b/.source,
  ].join('|'),
  'g',
)

/** Each line's tokens. */
export function highlightPython(source: string): Token[][] {
  const flat: Token[] = []
  const push = (text: string, kind?: TokenKind) => text && flat.push(kind ? { text, kind } : { text })
  let at = 0
  for (const m of source.matchAll(PATTERN)) {
    push(source.slice(at, m.index))
    const [, comment, string, decorator, def, space, name, keyword, constant, number] = m
    if (comment) push(comment, 'comment')
    else if (string) push(string, 'string')
    else if (decorator) push(decorator, 'fn')
    else if (def) {
      push(def, 'jinja')
      push(space!)
      push(name!, 'fn')
    } else if (keyword) push(keyword, 'jinja')
    else if (constant) push(constant, 'key')
    else push(number!, 'number')
    at = m.index + m[0].length
  }
  push(source.slice(at))
  return byLine(flat)
}

/** Tokens that may span lines (triple-quoted strings) as one list per line. */
export function byLine(flat: Token[]): Token[][] {
  const lines: Token[][] = [[]]
  for (const token of flat)
    token.text.split('\n').forEach((part, i) => {
      if (i > 0) lines.push([])
      if (part) lines.at(-1)!.push({ ...token, text: part })
    })
  return lines
}
