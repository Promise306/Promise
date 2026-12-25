<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { getHealth, login, streamChat } from './api'
import type { Agent, Health, Mode, Result, Role, Session, Status } from './api'

type Exchange = {
  id: number
  question: string
  text: string
  status: Status[]
  result?: Result
  error?: string
  stopped?: boolean
}

const agents = [
  { id: 'recommendation', name: '陪玩推荐', description: '搜索与陪玩资料', symbol: '✦', color: 'lime' },
  { id: 'order', name: '订单查询', description: '订单与个人消费', symbol: '▤', color: 'peach' },
  { id: 'analytics', name: '运营分析', description: '汇总订单业务指标', symbol: '▥', color: 'violet' },
] as const
const prompts = {
  player: [
    { title: '找个无畏契约搭子', message: '推荐 50 元以内的无畏契约陪玩', symbol: '✦', color: 'lime' },
    { title: '查我的陪玩订单', message: '查一下我的订单 DQ-1001', symbol: '▤', color: 'peach' },
    { title: '找人一起打 Apex', message: '推荐 40 元以内的 Apex 陪玩', symbol: '⌖', color: 'violet' },
  ],
  admin: [
    { title: '查看近一周数据', message: '近 7 天订单量和已完成订单金额', symbol: '▥', color: 'violet' },
    { title: '按游戏看订单量', message: '近 30 天无畏契约的订单量', symbol: '✦', color: 'lime' },
    { title: '查看近月完成金额', message: '近 30 天已完成订单金额', symbol: '▤', color: 'peach' },
  ],
}
const orderStates: Record<string, string> = {
  confirmed: '已确认', completed: '已完成', cancelled: '已取消',
}
const modeLabels: Record<Mode, string> = {
  deepseek: 'DeepSeek V4 Flash', rules: '本地规则', fallback: '已降级至规则',
}
const role = ref<Role>('player')
const health = ref<Health>()
const session = ref<Session>()
const question = ref('')
const exchanges = ref<Exchange[]>([])
const pending = ref(false)
const signingIn = ref(false)
const loginError = ref('')
const scrollArea = ref<HTMLElement>()
const composer = ref<HTMLTextAreaElement>()
let controller: AbortController | undefined
let sessionVersion = 0
let nextId = 0

const activeAgent = computed(() => exchanges.value.at(-1)?.status.find(
  status => status.stage === 'routed',
)?.agent)
const suggestions = computed(() => prompts[role.value])

function agentName(agent?: Agent) {
  if (agent === 'clarify') return '需求澄清'
  return agents.find(item => item.id === agent)?.name ?? '使用引导'
}

function statusText(status: Status) {
  switch (status.stage) {
    case 'routing': return '分析意图'
    case 'routed': return '已路由 · ' + agentName(status.agent)
    case 'deciding': return 'Agent 决策'
    case 'degraded': return '模型回退'
    case 'querying': return '调用 · ' + (status.tool ?? '查询数据')
  }
}

async function scrollToLatest() {
  await nextTick()
  if (scrollArea.value) scrollArea.value.scrollTop = scrollArea.value.scrollHeight
}

function clearConversation() {
  controller?.abort()
  controller = undefined
  pending.value = false
  exchanges.value = []
  question.value = ''
}

async function switchRole(nextRole: Role) {
  if (nextRole === role.value && session.value) return
  const version = ++sessionVersion
  clearConversation()
  role.value = nextRole
  session.value = undefined
  signingIn.value = true
  loginError.value = ''
  void getHealth().then(value => { health.value = value }).catch(() => { health.value = undefined })
  try {
    const value = await login(nextRole)
    if (version === sessionVersion) session.value = value
  } catch {
    if (version === sessionVersion) loginError.value = '无法登录演示环境，请确认 FastAPI 已启动。'
  } finally {
    if (version === sessionVersion) signingIn.value = false
  }
}

async function submit(text = question.value) {
  const message = text.trim()
  if (pending.value || !session.value || !message) return
  const current = new AbortController()
  controller = current
  exchanges.value.push({ id: ++nextId, question: message, text: '', status: [] })
  const entry = exchanges.value[exchanges.value.length - 1]
  pending.value = true
  question.value = ''
  void scrollToLatest()
  try {
    await streamChat(message, session.value.access_token, current.signal, event => {
      if (event.type === 'status') entry.status.push(event.data)
      if (event.type === 'delta') entry.text += event.data.text
      if (event.type === 'result') entry.result = event.data
      if (event.type === 'error') entry.error = event.data.message
      void scrollToLatest()
    })
  } catch (error) {
    if (current.signal.aborted) {
      entry.stopped = true
    } else {
      entry.error = error instanceof Error ? error.message : '连接失败，请稍后重试。'
      if (entry.error.includes('登录已过期')) session.value = undefined
    }
  } finally {
    if (controller === current) {
      controller = undefined
      pending.value = false
    }
    void scrollToLatest()
  }
}

function onComposerKeydown(event: KeyboardEvent) {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  void submit()
}

const money = new Intl.NumberFormat('zh-CN', {
  style: 'currency', currency: 'CNY', minimumFractionDigits: 0,
})
onMounted(() => void switchRole('player'))
onUnmounted(() => controller?.abort())
</script>

<template>
  <div class="site-shell">
    <header class="topbar">
      <div class="brand">
        <span class="brand-mark" aria-hidden="true"><i></i><i></i></span>
        <div class="brand-name">DuoQueue<span>.</span><small>开黑助手</small></div>
      </div>
      <div class="connection">
        <span class="connection-dot" :class="{ online: health }"></span>
        <span>{{ health ? '服务在线' : signingIn ? '正在连接' : '服务未连接' }}</span>
      </div>
    </header>

    <main class="workspace">
      <aside class="sidebar" aria-label="演示设置">
        <section class="side-section">
          <h2>演示身份</h2>
          <div class="roles">
            <button class="role" :class="{ selected: role === 'player' }"
              :aria-pressed="role === 'player'" @click="switchRole('player')">
              <span class="role-symbol" aria-hidden="true">P</span>
              <span><strong>玩家</strong><small>推荐 · 本人订单</small></span>
              <i class="selection-dot" aria-hidden="true"></i>
            </button>
            <button class="role" :class="{ selected: role === 'admin' }"
              :aria-pressed="role === 'admin'" @click="switchRole('admin')">
              <span class="role-symbol admin" aria-hidden="true">A</span>
              <span><strong>运营管理员</strong><small>查看聚合统计</small></span>
              <i class="selection-dot" aria-hidden="true"></i>
            </button>
          </div>
        </section>

        <section class="side-section agents">
          <h2>工作流</h2>
          <div v-for="agent in agents" :key="agent.id" class="agent"
            :class="[{ 'active-agent': activeAgent === agent.id }, agent.color]">
            <span class="agent-symbol" aria-hidden="true">{{ agent.symbol }}</span>
            <span><strong>{{ agent.name }}</strong><small>{{ agent.description }}</small></span>
          </div>
        </section>

        <div class="environment">
          <div><span>模型模式</span><strong>{{ health ? modeLabels[health.mode] : '—' }}</strong></div>
          <div><span>数据库</span><strong>{{ health?.database === 'mysql' ? 'MySQL' : health ? 'SQLite' : '—' }}</strong></div>
        </div>
      </aside>

      <section class="chat" aria-label="陪玩助手对话">
        <header class="chat-header">
          <div><span class="chat-indicator"></span><h2>助手会话</h2></div>
          <button class="reset" type="button" @click="clearConversation(); composer?.focus()">
            <span aria-hidden="true">＋</span> 新会话
          </button>
        </header>

        <div ref="scrollArea" class="chat-scroll">
          <div v-if="!exchanges.length" class="welcome">
            <div class="hero">
              <div class="radar" aria-hidden="true"><b></b><i></i><em></em><span></span></div>
              <div class="hero-copy">
                <h1>{{ role === 'player' ? '今晚，找个搭子。' : '看一眼订单数据。' }}</h1>
                <p>{{ role === 'player' ? '告诉我你想玩的游戏和预算，或者直接查订单。' : '用一句话查询订单量和已完成订单金额。' }}</p>
              </div>
            </div>
            <h3>试试这些问题</h3>
            <div class="suggestions">
              <button v-for="item in suggestions" :key="item.title" :class="item.color"
                :disabled="!session || pending" @click="submit(item.message)">
                <span class="suggestion-symbol" aria-hidden="true">{{ item.symbol }}</span>
                <strong>{{ item.title }}</strong>
                <span class="suggestion-arrow" aria-hidden="true">↗</span>
              </button>
            </div>
          </div>

          <div v-else class="transcript" role="log" aria-label="聊天记录" aria-live="polite">
            <article v-for="(entry, index) in exchanges" :key="entry.id" class="exchange">
              <p class="question">{{ entry.question }}</p>
              <div class="answer">
                <span class="chat-avatar" aria-hidden="true">✦</span>
                <div class="answer-content">
                  <strong class="answer-name">DuoQueue</strong>
                  <div v-if="entry.status.length" class="trace" aria-label="执行进度">
                    <template v-for="(status, step) in entry.status" :key="step">
                      <span>{{ statusText(status) }}</span>
                      <span v-if="status.mode" :class="{ degraded: status.mode === 'fallback' }">{{ modeLabels[status.mode] }}</span>
                    </template>
                  </div>
                  <p v-if="entry.text" class="reply">{{ entry.text }}</p>
                  <p v-if="entry.error || entry.stopped" class="reply error">{{ entry.error ?? '已停止生成。' }}</p>
                  <p v-if="pending && index === exchanges.length - 1 && !entry.text && !entry.error" class="waiting">处理中…</p>

                  <div v-if="entry.result?.kind === 'recommendation' && entry.result.items.length" class="result-list">
                    <div v-for="item in entry.result.items" :key="item.alias" class="result-card companion">
                      <span class="companion-avatar" aria-hidden="true">{{ item.alias[0] }}</span>
                      <div><strong>{{ item.alias }}</strong><p>{{ item.rank }} · {{ item.style }}</p></div>
                      <div class="price"><strong>{{ money.format(item.price_yuan) }}<small> / 小时</small></strong>
                        <small>★ {{ (item.rating_x100 / 100).toFixed(2) }}</small></div>
                    </div>
                  </div>
                  <div v-if="entry.result?.kind === 'profile'" class="result-card">
                    <div class="order-heading"><strong>{{ entry.result.profile.alias }}</strong>
                      <span>{{ money.format(entry.result.profile.price_yuan) }} / 小时</span></div>
                    <p>{{ entry.result.profile.game }} · {{ entry.result.profile.rank }} · ★ {{ (entry.result.profile.rating_x100 / 100).toFixed(2) }}</p>
                    <p>{{ entry.result.profile.style }}</p>
                  </div>
                  <div v-if="entry.result?.kind === 'spending'" class="result-card stats-card">
                    <small>本人消费 · {{ entry.result.days ? '近 ' + entry.result.days + ' 天' : '全部历史' }}</small>
                    <div class="metrics">
                      <div><small>已完成订单</small><strong>{{ entry.result.completed_count }} 笔</strong></div>
                      <div><small>消费合计</small><strong>{{ money.format(entry.result.total_cents / 100) }}</strong></div>
                    </div>
                  </div>
                  <div v-if="entry.result?.kind === 'order'" class="result-card order-card">
                    <div class="order-heading"><strong>{{ entry.result.order.code }}</strong>
                      <span>{{ orderStates[entry.result.order.state] }}</span></div>
                    <p>{{ entry.result.order.game }} · {{ entry.result.order.alias }}</p>
                    <div class="order-heading"><small>{{ entry.result.order.created_on }}</small>
                      <strong>{{ money.format(entry.result.order.total_cents / 100) }}</strong></div>
                  </div>
                  <div v-if="entry.result?.kind === 'analytics'" class="result-card stats-card">
                    <small>{{ entry.result.start }} 至 {{ entry.result.end }}（UTC）</small>
                    <div class="metrics">
                      <div v-if="entry.result.order_count !== undefined"><small>订单量</small><strong>{{ entry.result.order_count }}</strong></div>
                      <div v-if="entry.result.completed_amount_cents !== undefined"><small>已完成订单金额</small>
                        <strong>{{ money.format(entry.result.completed_amount_cents / 100) }}</strong></div>
                    </div>
                  </div>
                </div>
              </div>
            </article>
          </div>
        </div>

        <div class="composer-area">
          <div v-if="loginError || (!session && !signingIn)" class="login-error" role="status">
            {{ loginError || '请重新登录演示身份。' }}
            <button type="button" @click="switchRole(role)">重试登录</button>
          </div>
          <form class="composer" @submit.prevent="submit()">
            <textarea ref="composer" v-model="question" rows="2" maxlength="1000"
              aria-label="输入问题" placeholder="可问「小满的段位」或「我的历史消费」" :disabled="!session"
              @keydown="onComposerKeydown"></textarea>
            <button v-if="pending" class="send stop" type="button" @click="controller?.abort()">
              <span aria-hidden="true">■</span> 停止
            </button>
            <button v-else class="send" type="submit" :disabled="!session || !question.trim()">
              发送 <span aria-hidden="true">↑</span>
            </button>
          </form>
          <p class="keys">Enter 发送<span> · </span>Shift + Enter 换行</p>
        </div>
      </section>
    </main>
  </div>
</template>
