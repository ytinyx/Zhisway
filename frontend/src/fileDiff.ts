import type { Approval } from './protocol'

export interface FileDiffRow {
  kind: 'context' | 'add' | 'remove'
  oldLine: number | null
  newLine: number | null
  text: string
  ending: string
  startsChange: boolean
}

export interface FileDiff {
  rows: FileDiffRow[]
  added: number
  removed: number
  alignmentLimited: boolean
}

const ALIGNMENT_CELL_LIMIT = 1_000_000

export function proposedDiff(approval: Approval | undefined) {
  if (!approval) return null
  const { old_string: before, new_string: after, content } = approval.args
  if (approval.name === 'edit_file' && typeof before === 'string' && typeof after === 'string') {
    return buildFileDiff(before, after)
  }
  if (approval.name === 'write_file' && typeof content === 'string') return buildFileDiff(null, content)
  return null
}

function lines(text: string | null): string[] {
  return text?.match(/[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+$/g) ?? []
}

// Align the changed middle via the longest common subsequence. Trimming
// exact edges first keeps small edits in otherwise large files inexpensive.
function middleMatches(old: string[], next: string[], start: number, oldEnd: number, nextEnd: number) {
  const width = nextEnd - start + 1
  const height = oldEnd - start + 1
  if (width === 1 || height === 1) return []
  if (width * height > ALIGNMENT_CELL_LIMIT) return null

  const lengths = new Uint32Array(width * height)
  for (let i = height - 2; i >= 0; i--) {
    for (let j = width - 2; j >= 0; j--) {
      const index = i * width + j
      lengths[index] = old[start + i] === next[start + j]
        ? lengths[index + width + 1] + 1
        : Math.max(lengths[index + width], lengths[index + 1])
    }
  }

  const matches: [number, number][] = []
  let i = 0
  let j = 0
  while (i < height - 1 && j < width - 1) {
    const index = i * width + j
    if (old[start + i] === next[start + j]) {
      matches.push([start + i, start + j])
      i++
      j++
    } else if (lengths[index + width] >= lengths[index + 1]) {
      i++
    } else {
      j++
    }
  }
  return matches
}

export function buildFileDiff(before: string | null, after: string | null): FileDiff {
  const old = lines(before)
  const next = lines(after)
  const rows: FileDiffRow[] = []
  let i = 0
  let j = 0
  let added = 0
  let removed = 0
  let oldEnd = old.length
  let nextEnd = next.length
  const append = (kind: FileDiffRow['kind'], line: string) => {
    const ending = line.match(/\r\n$|[\r\n]$/)?.[0] ?? ''
    const startsChange = kind !== 'context' && (rows.length === 0 || rows[rows.length - 1].kind === 'context')
    rows.push({
      kind,
      oldLine: kind === 'add' ? null : ++i,
      newLine: kind === 'remove' ? null : ++j,
      text: line.slice(0, line.length - ending.length),
      ending,
      startsChange,
    })
  }
  const appendGap = (oldStop: number, nextStop: number) => {
    removed += oldStop - i
    added += nextStop - j
    while (i < oldStop) append('remove', old[i])
    while (j < nextStop) append('add', next[j])
  }

  while (i < oldEnd && j < nextEnd && old[i] === next[j]) append('context', old[i])
  while (oldEnd > i && nextEnd > j && old[oldEnd - 1] === next[nextEnd - 1]) {
    oldEnd--
    nextEnd--
  }

  const matches = middleMatches(old, next, i, oldEnd, nextEnd)
  for (const [oldMatch, nextMatch] of matches ?? []) {
    appendGap(oldMatch, nextMatch)
    append('context', old[i])
  }
  appendGap(oldEnd, nextEnd)
  while (i < old.length) append('context', old[i])

  return { rows, added, removed, alignmentLimited: matches === null }
}
