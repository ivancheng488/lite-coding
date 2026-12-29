export type Repo = { id: string; name: string; branch: string }
export type Summary = { id: string; title: string; status: string; repo: string; updated: number }
export type Trace = { id: number; kind: string; text: string; version?: number; status?: string }
export type Task = Summary & {
  events: Trace[]
  version: number
  diff: string
  request: string
  tokens: number
  engine: string
  model?: string
  verification: string
}
export type State = {
  repos: Repo[]
  tasks: Summary[]
  model: string
  budget: number
  docker: boolean
}

export async function request<T>(url: string, body?: unknown): Promise<T> {
  const res = await fetch(
    '/api/' + url,
    body === undefined
      ? {}
      : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        },
  )
  if (!res.ok) {
    const info = await res.json().catch(() => null)
    throw Error(typeof info?.detail === 'string' ? info.detail : '请求失败，请检查输入和本地服务')
  }
  return res.json()
}

export async function readFolder(list: FileList) {
  const files: Record<string, string> = Object.create(null)
  const decoder = new TextDecoder('utf-8', { fatal: true })
  const name = list[0].webkitRelativePath.split('/')[0]
  let size = 0,
    skipped = 0
  for (const file of list) {
    const path = file.webkitRelativePath.slice(name.length + 1)
    if (
      /(^|\/)(\.git|\.ssh|\.venv|\.aws|\.lite|\.npmrc|\.netrc|\.pypirc|id_rsa|id_ed25519|node_modules|__pycache__|dist|build|\.DS_Store)(\/|$)|(^|\/)\.env|\.(pem|key|p12)$/i.test(
        path,
      ) ||
      file.size > 300000
    ) {
      skipped++
      continue
    }
    let value
    try {
      value = decoder.decode(await file.arrayBuffer())
    } catch {
      skipped++
      continue
    }
    if (value.includes('\0')) {
      skipped++
      continue
    }
    files[path] = value
    size += file.size
    if (size > 8000000 || Object.keys(files).length > 1500)
      throw Error('目录过大，请选择 8 MB、1500 个文本文件以内的目录')
  }
  return { name, files, skipped }
}
