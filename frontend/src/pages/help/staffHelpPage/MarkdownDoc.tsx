/**
 * Lightweight, XSS-safe pure-React Markdown renderer for bundled user guides.
 *
 * Renders headings (with anchor IDs), paragraphs, bold/italic/inline-code,
 * bullet & ordered lists, blockquote callouts (<Banner>), dividers, and
 * Markdown tables (via the design system <Table>, obeying FD-13).
 * Renders escaped React nodes directly (no raw HTML injection).
 */
import type { JSX, ReactNode } from 'react'
import { Banner, Table } from '../../../design/components'
import { slugifyHeading } from '../guideCatalog'
import styles from '../help.module.css'

type Block =
  | { kind: 'h1'; text: string }
  | { kind: 'h2'; text: string }
  | { kind: 'h3'; text: string }
  | { kind: 'hr' }
  | { kind: 'quote'; text: string }
  | { kind: 'ul'; items: string[] }
  | { kind: 'ol'; items: string[] }
  | { kind: 'table'; headers: string[]; rows: string[][] }
  | { kind: 'p'; text: string }

function renderInline(text: string): ReactNode[] {
  const parts: ReactNode[] = []
  // Match **bold**, *italic*, or `code` in order.
  const tokenRe = /(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`)/g
  let lastIndex = 0
  let key = 0

  for (const match of text.matchAll(tokenRe)) {
    const idx = match.index ?? 0
    if (idx > lastIndex) {
      parts.push(text.slice(lastIndex, idx))
    }
    const raw = match[0]
    if (raw.startsWith('**') && raw.endsWith('**')) {
      parts.push(<strong key={key++}>{raw.slice(2, -2)}</strong>)
    } else if (raw.startsWith('*') && raw.endsWith('*')) {
      parts.push(<em key={key++}>{raw.slice(1, -1)}</em>)
    } else if (raw.startsWith('`') && raw.endsWith('`')) {
      parts.push(
        <code key={key++} className={styles.inlineCode}>
          {raw.slice(1, -1)}
        </code>,
      )
    }
    lastIndex = idx + raw.length
  }
  if (lastIndex < text.length) {
    parts.push(text.slice(lastIndex))
  }
  return parts
}

function splitTableRow(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, '')
    .replace(/\|$/, '')
    .split('|')
    .map((cell) => cell.trim())
}

function isTableSeparator(line: string): boolean {
  return /^\|?[\s:-]+(?:\|[\s:-]+)+\|?$/.test(line.trim())
}

function parseBlocks(markdown: string): Block[] {
  const lines = markdown.split(/\r?\n/)
  const blocks: Block[] = []
  let i = 0

  while (i < lines.length) {
    const line = lines[i] ?? ''
    const trimmed = line.trim()

    if (!trimmed) {
      i += 1
      continue
    }

    if (/^---+$/.test(trimmed)) {
      blocks.push({ kind: 'hr' })
      i += 1
      continue
    }

    const h1 = /^#\s+(.+)$/.exec(trimmed)
    if (h1?.[1]) {
      blocks.push({ kind: 'h1', text: h1[1].trim() })
      i += 1
      continue
    }
    const h2 = /^##\s+(.+)$/.exec(trimmed)
    if (h2?.[1]) {
      blocks.push({ kind: 'h2', text: h2[1].trim() })
      i += 1
      continue
    }
    const h3 = /^###\s+(.+)$/.exec(trimmed)
    if (h3?.[1]) {
      blocks.push({ kind: 'h3', text: h3[1].trim() })
      i += 1
      continue
    }

    if (trimmed.startsWith('>')) {
      const quoteLines: string[] = []
      while (i < lines.length && (lines[i] ?? '').trim().startsWith('>')) {
        quoteLines.push((lines[i] ?? '').trim().replace(/^>\s?/, ''))
        i += 1
      }
      blocks.push({ kind: 'quote', text: quoteLines.join(' ') })
      continue
    }

    // Markdown pipe table: header row + separator row + 1..N data rows.
    if (trimmed.includes('|') && i + 1 < lines.length && isTableSeparator(lines[i + 1] ?? '')) {
      const headers = splitTableRow(trimmed)
      i += 2
      const rows: string[][] = []
      while (i < lines.length && (lines[i] ?? '').trim().includes('|')) {
        rows.push(splitTableRow(lines[i] ?? ''))
        i += 1
      }
      blocks.push({ kind: 'table', headers, rows })
      continue
    }

    if (/^-\s+/.test(trimmed)) {
      const items: string[] = []
      while (i < lines.length) {
        const cur = (lines[i] ?? '').trim()
        if (/^-\s+/.test(cur)) {
          items.push(cur.replace(/^-\s+/, ''))
          i += 1
        } else if (/^\s{2,}-\s+/.test(lines[i] ?? '')) {
          items.push(cur.replace(/^-\s+/, ''))
          i += 1
        } else {
          break
        }
      }
      blocks.push({ kind: 'ul', items })
      continue
    }

    if (/^\d+\.\s+/.test(trimmed)) {
      const items: string[] = []
      while (i < lines.length) {
        const cur = (lines[i] ?? '').trim()
        if (/^\d+\.\s+/.test(cur)) {
          items.push(cur.replace(/^\d+\.\s+/, ''))
          i += 1
        } else if (/^\s{2,}-\s+/.test(lines[i] ?? '') && items.length > 0) {
          items[items.length - 1] = `${items[items.length - 1]} ${cur.replace(/^-\s+/, '— ')}`
          i += 1
        } else {
          break
        }
      }
      blocks.push({ kind: 'ol', items })
      continue
    }

    const paraLines: string[] = [trimmed]
    i += 1
    while (i < lines.length) {
      const next = (lines[i] ?? '').trim()
      if (
        !next ||
        /^#{1,3}\s+/.test(next) ||
        /^---+$/.test(next) ||
        next.startsWith('>') ||
        /^-\s+/.test(next) ||
        /^\d+\.\s+/.test(next)
      ) {
        break
      }
      paraLines.push(next)
      i += 1
    }
    blocks.push({ kind: 'p', text: paraLines.join(' ') })
  }

  return blocks
}

export function MarkdownDoc({ markdown }: { markdown: string }): JSX.Element {
  const blocks = parseBlocks(markdown)

  return (
    <article className={styles.article}>
      {blocks.map((block, idx) => {
        if (block.kind === 'hr') {
          return <hr key={idx} className={styles.divider} />
        }
        if (block.kind === 'h1') {
          return (
            <h2 key={idx} className={styles.h1}>
              {renderInline(block.text)}
            </h2>
          )
        }
        if (block.kind === 'h2') {
          return (
            <h3 key={idx} id={slugifyHeading(block.text)} className={styles.h2}>
              {renderInline(block.text)}
            </h3>
          )
        }
        if (block.kind === 'h3') {
          return (
            <h4 key={idx} id={slugifyHeading(block.text)} className={styles.h3}>
              {renderInline(block.text)}
            </h4>
          )
        }
        if (block.kind === 'quote') {
          return (
            <Banner key={idx} variant="info">
              {renderInline(block.text)}
            </Banner>
          )
        }
        if (block.kind === 'ul') {
          return (
            <ul key={idx} className={styles.ul}>
              {block.items.map((item, j) => (
                <li key={j}>{renderInline(item)}</li>
              ))}
            </ul>
          )
        }
        if (block.kind === 'ol') {
          return (
            <ol key={idx} className={styles.ol}>
              {block.items.map((item, j) => (
                <li key={j}>{renderInline(item)}</li>
              ))}
            </ol>
          )
        }
        if (block.kind === 'table') {
          return (
            <div key={idx} className={styles.tableWrap}>
              <Table
                columns={block.headers.map((h) => ({ title: h }))}
                rows={block.rows.map((row) => ({
                  cells: block.headers.map((_, colIdx) => (
                    <span key={colIdx}>{renderInline(row[colIdx] ?? '')}</span>
                  )),
                }))}
              />
            </div>
          )
        }
        return (
          <p key={idx} className={styles.p}>
            {renderInline(block.text)}
          </p>
        )
      })}
    </article>
  )
}
