export type Role = 'player' | 'admin'
export type Agent = 'recommendation' | 'order' | 'analytics' | 'help' | 'clarify'
export type Mode = 'rules' | 'deepseek' | 'fallback'
export type Health = { status: 'ok'; mode: 'rules' | 'deepseek'; database: 'mysql' | 'sqlite' }
export type Session = { access_token: string; identity: { role: Role; display_name: string } }
export type Companion = {
  alias: string; rank: string; price_yuan: number; rating_x100: number; style: string
}
export type Order = {
  code: string; game: string; state: string; total_cents: number; created_on: string; alias: string
}
export type Result =
  | { kind: 'recommendation'; game: string; budget_yuan: number; items: Companion[] }
  | { kind: 'profile'; profile: Companion & {game: string} }
  | { kind: 'spending'; days: number | null; total_cents: number; completed_count: number }
  | { kind: 'profile_unavailable' }
  | { kind: 'order'; order: Order }
  | {
      kind: 'analytics'; game: string; days: number; start: string; end: string
      order_count?: number; completed_amount_cents?: number
    }
  | { kind: 'clarification' | 'help' | 'forbidden' | 'order_unavailable' | 'rate_limited' }
export type Status = { stage: 'routing' | 'routed' | 'querying' | 'deciding' | 'degraded'; tool?: string; agent?: Agent; mode?: Mode }
export type StreamEvent =
  | { type: 'meta'; data: { request_id: string } }
  | { type: 'status'; data: Status }
  | { type: 'delta'; data: { text: string } }
  | { type: 'result'; data: Result }
  | { type: 'error'; data: { message: string } }
  | { type: 'done'; data: { ok: boolean } }

export async function getHealth(): Promise<Health> {
  const response = await fetch('/api/health', { signal: AbortSignal.timeout(3000) })
  if (!response.ok) throw new Error('API 未连接')
  return response.json()
}

export async function login(role: Role): Promise<Session> {
  const response = await fetch('/api/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: role, password: 'duoqueue-demo' }),
    signal: AbortSignal.timeout(5000),
  })
  if (!response.ok) throw new Error('演示登录失败，请检查 API 后重试。')
  return response.json()
}

export async function streamChat(
  message: string, token: string, signal: AbortSignal, onEvent: (event: StreamEvent) => void,
) {
  const response = await fetch('/api/chat/stream', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
      Authorization: 'Bearer ' + token,
    },
    body: JSON.stringify({ message }),
    signal,
  })
  if (response.status === 401) throw new Error('登录已过期，请重新选择演示身份。')
  if (!response.ok || !response.body) throw new Error('连接失败，请稍后重试。')
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  const boundary = /\r?\n\r?\n/
  let buffer = ''

  try {
    for (;;) {
      const { value, done } = await reader.read()
      if (done) throw new Error('连接提前结束，请重试。')
      buffer += value
      let match = boundary.exec(buffer)
      while (match) {
        const frame = buffer.slice(0, match.index)
        buffer = buffer.slice(match.index + match[0].length)
        const lines = frame.split(/\r?\n/)
        const type = lines.find(line => line.startsWith('event:'))?.slice(6).trim()
        const data = lines.filter(line => line.startsWith('data:'))
          .map(line => line.slice(5).replace(/^ /, '')).join('\n')
        if (type && data) {
          onEvent({ type, data: JSON.parse(data) } as StreamEvent)
          if (type === 'done') return
        }
        match = boundary.exec(buffer)
      }
    }
  } finally {
    await reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}
