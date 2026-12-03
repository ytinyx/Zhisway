import type { FileChange } from './protocol'

export interface ChangeFileRow {
  file: FileChange
  name: string
  parent: string
}

interface ChangeDirectory {
  path: string
  files: ChangeFileRow[]
}

const pathOrder = new Intl.Collator('en', { numeric: true })

function comparePath(left: string, right: string) {
  return pathOrder.compare(left, right) || (left < right ? -1 : Number(left > right))
}

function compareFile(left: ChangeFileRow, right: ChangeFileRow) {
  return comparePath(left.name, right.name) || comparePath(left.file.key, right.file.key)
}

export function describeChange(file: FileChange): ChangeFileRow {
  const path = file.path.replaceAll('\\', '/')
  const separator = path.lastIndexOf('/')
  return {
    file,
    name: path.slice(separator + 1),
    parent: separator === -1 ? '' : path.slice(0, separator),
  }
}

export function groupChanges(files: readonly FileChange[]) {
  const rootFiles: ChangeFileRow[] = []
  const byParent = new Map<string, ChangeFileRow[]>()
  for (const file of files) {
    const row = describeChange(file)
    const parent = row.parent
    if (!parent) {
      rootFiles.push(row)
      continue
    }
    const siblings = byParent.get(parent)
    if (siblings) siblings.push(row)
    else byParent.set(parent, [row])
  }

  const folders: ChangeDirectory[] = []
  const singleFiles: ChangeFileRow[] = []
  for (const [path, children] of [...byParent].sort(([left], [right]) => comparePath(left, right))) {
    if (children.length === 1) singleFiles.push(children[0])
    else folders.push({ path, files: children.sort(compareFile) })
  }
  return { rootFiles: rootFiles.sort(compareFile), folders, singleFiles }
}
