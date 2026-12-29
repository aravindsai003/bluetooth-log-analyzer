// The same selector + property must not be declared in two stylesheets. auth.css is loaded last, so a duplicate there silently
// overrides the design owner's value (found: .notice-error / .notice-success border-color, .row-actions gap, .input[aria-invalid]).
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { join, dirname } from 'node:path'

const CSS = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'css')
const FILES = ['style.css', 'components.css', 'a11y.css', 'icons.css', 'tokens.css', 'fonts.css', 'auth.css']

// selector -> Map(property -> value), for every rule (nested @media rules included; the at-rule header is not part of the selector).
export function declarations(css) {
  const out = new Map()
  const text = css.replace(/\/\*[\s\S]*?\*\//g, '')
  for (const m of text.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const head = m[1].trim()
    if (head.startsWith('@')) continue
    const props = new Map()
    for (const d of m[2].split(';')) {
      const i = d.indexOf(':')
      if (i > 0) props.set(d.slice(0, i).trim(), d.slice(i + 1).trim())
    }
    for (const sel of head.split(',').map((x) => x.trim().replace(/\s+/g, ' ')).filter(Boolean)) {
      const have = out.get(sel) ?? new Map()
      for (const [k, v] of props) have.set(k, v)
      out.set(sel, have)
    }
  }
  return out
}

test('parser: finds comma lists, nested @media rules and ignores comments', () => {
  const d = declarations('/* .x { a: b } */ .a, .b { gap: 1px; color: red } @media (min-width: 1px) { .a { gap: 2px } }')
  assert.equal(d.get('.a').get('gap'), '2px')
  assert.equal(d.get('.b').get('color'), 'red')
  assert.equal(d.has('.x'), false)
})

test('auth.css does not redeclare a selector + property that another stylesheet already declares', () => {
  const auth = declarations(readFileSync(join(CSS, 'auth.css'), 'utf8'))
  assert.ok(auth.size > 5, 'auth.css was read')
  const clashes = []
  for (const f of FILES.filter((x) => x !== 'auth.css')) {
    const other = declarations(readFileSync(join(CSS, f), 'utf8'))
    for (const [sel, props] of auth) {
      for (const [prop, value] of props) {
        if (other.get(sel)?.has(prop)) clashes.push(`${sel} { ${prop} } in auth.css (${value}) and ${f} (${other.get(sel).get(prop)})`)
      }
    }
  }
  assert.deepEqual(clashes, [])
})

test('every stylesheet in css/ is covered by the clash check or is a known non-app file', () => {
  const files = readdirSync(CSS).filter((f) => f.endsWith('.css'))
  const known = new Set([...FILES, 'compare.css'])
  assert.deepEqual(files.filter((f) => !known.has(f)), [], 'add new stylesheets to FILES in css-conflicts.test.mjs')
})
