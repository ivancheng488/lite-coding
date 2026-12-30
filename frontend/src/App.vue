<script setup lang="ts">
import { computed, ref, onMounted, onUnmounted, nextTick, watch } from 'vue'
import {
  Plus,
  Search,
  FolderGit2,
  Settings2,
  BookOpen,
  PanelLeft,
  ChevronDown,
  ArrowUp,
  ArrowUpRight,
  GitBranch,
  ScanSearch,
  Bug,
  ShieldCheck,
  ChevronRight,
  Check,
  X,
  FolderOpen,
  FileDiff,
  Cpu,
  Terminal,
  Download,
  LoaderCircle,
  Square,
  MessageSquare,
  RotateCw,
  Box,
  Clock3,
} from 'lucide-vue-next'
import MarkdownIt from 'markdown-it'
import Hero from './Hero.vue'
import { request, readFolder, type State, type Task } from './api'

const md = new MarkdownIt({ html: false, linkify: false, breaks: true })
md.disable(['image', 'link', 'autolink'])
const data = ref<State>({ tasks: [], repos: [], model: '', docker: false })
const selection = ref(''),
  engine = ref('local'),
  input = ref(''),
  dialog = ref(''),
  menu = ref('')
const task = ref<Task>(),
  error = ref(''),
  online = ref(false),
  busy = ref(false),
  query = ref('')
const collapsed = ref(innerWidth <= 780),
  editor = ref<HTMLTextAreaElement>(),
  feed = ref<HTMLElement>()
const folder = ref<HTMLInputElement>(),
  source = ref(''),
  branch = ref(''),
  loading = ref(false)
const local = ref<Awaited<ReturnType<typeof readFolder>>>()
const deepseekUrl = 'https://api.deepseek.com'
const deepseekModel = 'deepseek-flash'
const saving = ref(false)
const custom = ref(false)
const model = ref(''),
  url = ref(''),
  secret = ref('')
watch(dialog, (next) => {
  if (next !== 'settings') secret.value = ''
})
const repo = computed(() => data.value.repos.find((r) => r.id === selection.value))
const filtered = computed(() =>
  data.value.tasks.filter((t) => t.title.toLowerCase().includes(query.value.toLowerCase())),
)
const statuses: Record<string, string> = {
  waiting: '待审批',
  running: '执行中',
  paused: '已暂停',
  done: '已完成',
  needs_fix: '待修复',
  unverified: '未验证',
  cancelled: '已取消',
  failed: '失败',
}
const running = computed(() => task.value?.status === 'running')
const waiting = computed(() => task.value?.status === 'waiting')
const suggestions = [
  {
    name: '分析项目',
    icon: ScanSearch,
    style: 'violet',
    text: '梳理项目结构和技术栈',
    prompt: '分析这个项目的目录结构、技术栈和核心模块',
  },
  {
    name: '修复问题',
    icon: Bug,
    style: 'orange',
    text: '定位并修复代码中的问题',
    prompt: '修复以下问题，并补充测试：',
  },
  {
    name: '代码审查',
    icon: ShieldCheck,
    style: 'green',
    text: '检查代码中的潜在风险',
    prompt: '审查代码中的潜在问题，给出具体位置和修复建议',
  },
]
let events: EventSource | undefined
let current = '',
  timer = 0
function fail(e: unknown) {
  error.value = e instanceof Error ? e.message : String(e)
  clearTimeout(timer)
  timer = window.setTimeout(() => (error.value = ''), 6500)
}
async function refresh() {
  try {
    data.value = await request<State>('state')
    if (!task.value && !repo.value) {
      selection.value = data.value.repos.length === 1 ? data.value.repos[0].id : ''
    }
    online.value = true
  } catch (e) {
    online.value = false
    throw e
  }
}
function reset() {
  events?.close()
  current = ''
  task.value = undefined
  input.value = ''
  dialog.value = ''
  menu.value = ''
  if (innerWidth <= 780) collapsed.value = true
  history.replaceState(null, '', location.pathname)
  nextTick(() => editor.value?.focus())
}
function scroll() {
  nextTick(() => {
    if (feed.value) feed.value.scrollTop = feed.value.scrollHeight
  })
}
async function openTask(id: string) {
  current = id
  events?.close()
  dialog.value = ''
  menu.value = ''
  if (innerWidth <= 780) collapsed.value = true
  try {
    const detail = await request<Task>('tasks/' + id)
    if (current !== id) return
    task.value = detail
    selection.value = detail.repo
    engine.value = detail.engine
    history.replaceState(null, '', '#' + id)
    scroll()
    if (detail.status === 'running') {
      const last = detail.events.at(-1)?.id || 0
      const stream = (events = new EventSource('/api/tasks/' + id + '/events?after=' + last))
      stream.onmessage = (e) => {
        if (task.value?.id !== id) return
        const entry = JSON.parse(e.data)
        if (entry.id <= (task.value.events.at(-1)?.id || 0)) return
        task.value.events.push(entry)
        if (entry.kind === 'usage' && typeof entry.total_tokens === 'number') {
          task.value.tokens = entry.total_tokens
        }
        scroll()
      }
      stream.addEventListener('end', () => {
        stream.close()
        if (current === id) void openTask(id)
      })
      stream.onerror = () => {
        if (current === id) online.value = false
      }
    }
    await refresh()
  } catch (e) {
    fail(e)
  }
}
async function send(action = '') {
  if (busy.value) return
  const text = input.value.trim()
  if (!action && !text) return
  if (!action && engine.value === 'local') {
    if (data.value.model) menu.value = 'engine'
    else modal('settings')
    return
  }
  busy.value = true
  menu.value = ''
  try {
    const old = task.value
    const payload = old
      ? {
          action: action || (waiting.value ? 'revise' : 'follow'),
          version: old.version,
          text: action ? '' : text,
        }
      : { text, repo: selection.value, engine: engine.value }
    const res = await request<{ id: string }>(old ? 'tasks/' + old.id : 'tasks', payload)
    input.value = ''
    await openTask(res.id)
  } catch (e) {
    fail(e)
  } finally {
    busy.value = false
  }
}
function selectModel() {
  const draft = input.value
  if (task.value?.engine === 'local') reset()
  input.value = draft
  engine.value = 'model'
  menu.value = ''
}
async function localOperation(intent: 'inspect' | 'sync') {
  if (busy.value || !repo.value) return
  busy.value = true
  menu.value = ''
  try {
    const result = await request<{ id: string }>('tasks', {
      repo: repo.value.id,
      engine: 'local',
      intent,
      text: intent === 'inspect' ? '查看工作区' : '同步仓库',
    })
    input.value = ''
    await openTask(result.id)
  } catch (e) {
    fail(e)
  } finally {
    busy.value = false
  }
}
function choose(id: string) {
  const needsRepo = task.value && !task.value.repo && task.value.intent !== 'chat'
  const draft = input.value || (needsRepo ? task.value?.request : '') || ''
  reset()
  input.value = draft
  selection.value = id
}
function modal(key: string) {
  menu.value = ''
  dialog.value = key
  query.value = ''
  secret.value = ''
  if (key === 'repos') {
    source.value = ''
    branch.value = ''
    local.value = undefined
  }
  if (key === 'settings') {
    custom.value = !!data.value.model && data.value.model !== deepseekModel
    model.value = custom.value ? data.value.model : ''
    url.value = ''
  }
}
async function pick() {
  try {
    if (folder.value?.files?.length) {
      local.value = await readFolder(folder.value.files)
      source.value = ''
    }
  } catch (e) {
    fail(e)
  } finally {
    if (folder.value) folder.value.value = ''
  }
}
async function importRepo() {
  loading.value = true
  try {
    const res = await request<{ id: string }>(
      'repos',
      local.value || { url: source.value.trim(), branch: branch.value.trim() },
    )
    await refresh()
    choose(res.id)
  } catch (e) {
    fail(e)
  } finally {
    loading.value = false
  }
}
async function configure() {
  if (saving.value) return
  saving.value = true
  try {
    await request('model', {
      model: custom.value ? model.value.trim() : deepseekModel,
      url: custom.value ? url.value.trim() : deepseekUrl,
      key: secret.value.trim(),
    })
    secret.value = ''
    const draft = input.value
    await refresh()
    reset()
    input.value = draft
    engine.value = 'model'
  } catch (e) {
    fail(e)
  } finally {
    saving.value = false
  }
}
function shortcut(e: KeyboardEvent) {
  if (e.key === 'Escape') {
    dialog.value = ''
    menu.value = ''
  }
  if (e.metaKey || e.ctrlKey) {
    if (e.key === 'k') {
      e.preventDefault()
      modal('search')
    }
    if (e.key === 'j') {
      e.preventDefault()
      reset()
    }
  }
}
function suggest(prompt: string) {
  input.value = prompt
  if (!repo.value) {
    modal('repos')
    return
  }
  if (!data.value.model) modal('settings')
  else {
    selectModel()
    editor.value?.focus()
  }
}
function toggle(value: string) {
  menu.value = menu.value === value ? '' : value
}
onMounted(async () => {
  window.addEventListener('keydown', shortcut)
  try {
    await refresh()
    if (data.value.model) engine.value = 'model'
    if (location.hash === '#settings') modal('settings')
    else if (location.hash.length > 1) await openTask(location.hash.slice(1))
  } catch (e) {
    fail(e)
  }
})
onUnmounted(() => {
  events?.close()
  window.removeEventListener('keydown', shortcut)
})
</script>

<template>
  <div class="shell" @click="menu = ''">
    <div v-if="!collapsed" class="veil" @click="collapsed = true"></div>
    <aside v-if="!collapsed">
      <div class="brand">
        <img src="/logo.svg" alt="" />Lite Coding<button
          class="mobile icon"
          @click="collapsed = true"
        >
          <X />
        </button>
      </div>
      <nav>
        <button class="new primary" @click="reset"><Plus />新建任务 <kbd>⌘ J</kbd></button>
        <button @click="modal('search')"><Search />搜索任务<kbd>⌘ K</kbd></button>
        <button @click="modal('repos')">
          <FolderGit2 />我的仓库<span class="count">{{ data.repos.length }}</span>
        </button>
      </nav>
      <div class="recents">
        <div class="label">最近任务</div>
        <button
          v-for="row in [...data.tasks].sort((a, b) => b.updated - a.updated)"
          :key="row.id"
          :class="{ active: row.id === task?.id }"
          @click="input='';openTask(row.id)"
        >
          <MessageSquare /><span class="ellipsis">{{ row.title }}</span
          ><i :class="row.status"></i>
        </button>
        <div v-if="!data.tasks.length" class="empty"><Clock3 />暂无任务记录</div>
      </div>
      <div class="foot">
        <button @click="modal('settings')"><Settings2 />模型设置</button>
        <div class="connection">
          <i :class="online ? 'done' : 'failed'"></i
          >{{ online ? '本地服务已连接' : '未连接本地服务'
          }}<button v-if="!online" class="icon" @click="refresh().catch(fail)"><RotateCw /></button>
        </div>
      </div>
    </aside>
    <main :class="{ home: !task }">
      <header>
        <button class="icon" aria-label="切换侧栏" @click="collapsed = !collapsed">
          <PanelLeft />
        </button>
        <span class="divider"></span>
        <span class="ellipsis">{{ task?.title || '新建任务' }}</span>
        <span v-if="task" class="badge"
          ><i :class="task.status"></i>{{ statuses[task.status] }}</span
        >
        <button v-if="task?.diff" class="outline right" @click="modal('diff')">
          <FileDiff />查看变更
        </button>
        <button v-else class="guide right" @click="modal('guide')"><BookOpen />使用指南</button>
      </header>
      <div v-if="task" ref="feed" class="feed">
        <div class="wrap">
          <div class="metadata">
            <template v-if="repo"
              ><FolderGit2 />{{ repo.name }} <GitBranch />{{ repo.branch }}</template
            >
            <template v-else><MessageSquare />对话</template>
            <span v-if="task.revision" :title="`.lite/workspaces/${task.workspace}`"
              >工作区 {{ task.revision.slice(0, 8) }}</span
            ><span class="right">累计 {{ task.tokens.toLocaleString() }} tokens</span>
          </div>
          <template v-for="entry in task.events" :key="entry.id">
            <div v-if="entry.kind === 'user'" class="user">{{ entry.text }}</div>
            <div
              v-else-if="
                entry.kind === 'step' ||
                entry.kind === 'tool' ||
                entry.kind === 'usage' ||
                entry.kind === 'compact'
              "
              class="step"
            >
              <Terminal v-if="entry.kind === 'tool'" /><Cpu
                v-else-if="entry.kind === 'usage' || entry.kind === 'compact'"
              /><Check v-else />{{ entry.text }}
            </div>
            <details v-else-if="entry.kind === 'test'">
              <summary>测试结果 · {{ entry.status }}</summary>
              <pre>{{ entry.text }}</pre>
            </details>
            <article v-else :class="entry.kind">
              <div class="by">
                <img src="/logo.svg" alt="" />Lite Coding
                <span v-if="entry.kind === 'plan'">实施方案 · V{{ entry.version }}</span>
              </div>
              <div class="markdown" v-html="md.render(entry.text)"></div>
              <p
                class="approval-note"
                v-if="entry.kind === 'plan' && waiting && task.version === entry.version"
              >
                批准后将在独立 Git
                工作区修改代码并运行隔离测试。测试日志可能发送给当前模型，自动修复最多两次。
              </p>
              <div
                class="actions"
                v-if="entry.kind === 'plan' && waiting && task.version === entry.version"
              >
                <button class="primary" :disabled="busy || !!input.trim()" @click="send('approve')">
                  <Check />批准并执行
                </button>
                <button class="outline" @click="editor?.focus()">修改方案</button>
                <button @click="send('cancel')">取消</button>
              </div>
            </article>
          </template>
          <div v-if="task.can_resume" class="verification-note">
            <p>
              {{
                task.status === 'paused'
                  ? '继续时会保留已保存的改动，按原方案执行。'
                  : '上次执行因工具调用限制停止，可以直接重试已批准的方案。'
              }}
            </p>
            <button class="primary" :disabled="busy || !!input.trim()" @click="send('resume')">
              <RotateCw />{{ task.status === 'paused' ? '继续执行' : '重试' }}方案 V{{
                task.version
              }}
            </button>
          </div>
          <div class="step" v-if="running"><LoaderCircle class="spin" />执行中…</div>
          <div
            v-if="task.status === 'needs_fix' || task.status === 'unverified'"
            class="verification-note"
          >
            {{
              task.status === 'needs_fix'
                ? '测试未通过，请查看日志并继续修复。'
                : '变更尚未验证，请检查测试环境与日志。'
            }}
            变更已保存在独立工作区。
          </div>
          <button v-if="task.diff" class="change" @click="modal('diff')">
            <FileDiff />{{ task.diff.split('diff --git ').length - 1 }} 个文件有变更
            <span>{{ task.verification }}</span><ChevronRight class="right" />
          </button>
          <button
            class="outline review"
            v-if="task.diff && !running && !waiting"
            @click="suggest('审查本次变更，检查边界条件和测试覆盖')"
          >
            <ShieldCheck />审查本次变更
          </button>
        </div>
      </div>
      <section :class="task ? 'reply' : 'welcome'">
        <div class="wrap">
          <template v-if="!task">
            <Hero />
            <h1>今天想构建什么？</h1>
          </template>
          <div class="composer" @click="editor?.focus()">
            <textarea
              ref="editor"
              v-model="input"
              maxlength="5000"
              :disabled="running"
              :placeholder="
                waiting
                  ? '输入修改意见，生成新版方案…'
                  : task
                    ? '继续提问或描述下一步需求…'
                    : engine === 'local'
                      ? '在仓库菜单查看或同步，输入自然语言请先选择模型…'
                      : '直接提问，或选择仓库后描述开发需求…'
              "
              @keydown.enter.exact="
                (e) => {
                  if (!e.isComposing) {
                    e.preventDefault()
                    send()
                  }
                }
              "
            ></textarea>
            <div class="bar" @click.stop>
              <div class="picker">
                <button
                  class="repo"
                  :disabled="running || waiting"
                  @click="data.repos.length ? toggle('repo') : modal('repos')"
                >
                  <FolderGit2 /><span class="ellipsis">{{
                    repo?.name || (data.repos.length ? '选择仓库' : '导入仓库')
                  }}</span
                  ><ChevronDown v-if="!running && !waiting && data.repos.length" class="mini" />
                </button>
                <div class="popup" v-if="menu === 'repo'">
                  <template v-if="repo">
                    <small>在新任务中操作</small>
                    <button :disabled="busy || !!input.trim()" @click="localOperation('inspect')">
                      <FolderGit2 />查看工作区
                    </button>
                    <button :disabled="busy || !!input.trim()" @click="localOperation('sync')">
                      <RotateCw />同步仓库
                    </button>
                  </template>
                  <small>选择仓库</small>
                  <button v-for="r in data.repos" :key="r.id" @click="choose(r.id)">
                    <FolderGit2 /><span class="ellipsis">{{ r.name }}</span
                    ><Check v-if="selection === r.id" class="right" />
                  </button>
                  <button class="accent" @click="modal('repos')"><Plus />导入仓库</button>
                </div>
              </div>
              <span v-if="repo" class="branch"><GitBranch />{{ repo.branch }}</span>
              <div class="picker right">
                <button :disabled="!!task && task.engine !== 'local'" @click="toggle('engine')">
                  <Cpu /><span class="ellipsis">{{
                    engine === 'local' ? '本地模式' : task?.model || data.model
                  }}</span
                  ><ChevronDown v-if="!task" class="mini" />
                </button>
                <div class="popup end" v-if="menu === 'engine'">
                  <small>执行方式</small>
                  <button @click="engine='local';menu=''">
                    <Box />本地模式<Check v-if="engine === 'local'" class="right" />
                  </button>
                  <button v-if="data.model" @click="selectModel">
                    <Cpu /><span class="ellipsis">{{ data.model }}</span
                    ><Check v-if="engine === 'model'" class="right" />
                  </button>
                  <button @click="modal('settings')"><Settings2 />模型设置</button>
                </div>
              </div>
              <button v-if="running" class="send" aria-label="停止" @click="send('cancel')">
                <Square />
              </button>
              <button
                v-else
                class="send"
                :disabled="busy || !input.trim()"
                :aria-label="waiting ? '提交修改意见' : '发送任务'"
                @click="send()"
              >
                <ArrowUp />
              </button>
            </div>
          </div>
          <div v-if="!task" class="suggestions">
            <button v-for="s in suggestions" :key="s.name" @click="suggest(s.prompt)">
              <div :class="['tile', s.style]"><component :is="s.icon" /></div>
              <ArrowUpRight class="go" /><strong>{{ s.name }}</strong
              ><span>{{ s.text }}</span>
            </button>
          </div>
        </div>
      </section>
    </main>

    <div v-if="dialog" class="overlay" @click.self="dialog = ''">
      <section class="modal" :class="{ wide: dialog === 'diff' }" role="dialog" aria-modal="true">
        <button class="close icon" aria-label="关闭" @click="dialog = ''"><X /></button>
        <template v-if="dialog === 'repos'">
          <h2>我的仓库</h2>
          <div class="list">
            <button v-for="r in data.repos" :key="r.id" @click="choose(r.id)">
              <FolderGit2 /><span class="ellipsis">{{ r.name }}</span
              ><small>{{ r.branch }}</small
              ><ChevronRight class="right" />
            </button>
          </div>
          <h3>导入仓库</h3>
          <input
            v-model="source"
            @input="local = undefined"
            placeholder="GitHub 或 Gitee 仓库 HTTPS 地址"
          />
          <input v-if="source" v-model="branch" placeholder="分支名，留空使用默认分支" />
          <input type="file" hidden webkitdirectory multiple ref="folder" @change="pick" />
          <button class="outline block" @click="folder?.click()">
            <FolderOpen />{{ local?.name || '选择本地文件夹' }}
          </button>
          <p v-if="local">
            选择了 {{ Object.keys(local.files).length }} 个文本文件，跳过
            {{ local.skipped }} 个文件。
          </p>
          <p v-if="source">GitHub 私有仓库使用本机 GitHub CLI 登录。Gitee 仅支持公开仓库。</p>
          <p>仓库保存在本机。请先移除密钥等敏感内容。修改在独立工作区进行。</p>
          <button
            class="primary block"
            :disabled="loading || (!source && !local)"
            @click="importRepo"
          >
            <LoaderCircle v-if="loading" class="spin" />{{ loading ? '导入中…' : '导入并新建任务' }}
          </button>
        </template>
        <template v-if="dialog === 'settings'">
          <h2>模型设置</h2>
          <div class="actions providers">
            <button
              :disabled="saving"
              :class="custom ? 'outline' : 'primary'"
              @click="custom=false;secret=''"
            >
              DeepSeek
            </button>
            <button
              :disabled="saving"
              :class="custom ? 'primary' : 'outline'"
              @click="custom=true;secret=''"
            >
              自定义接口
            </button>
          </div>
          <form @submit.prevent="configure">
            <div v-if="!custom" class="info">
              <b>{{ deepseekModel }}</b><br />{{ deepseekUrl }}
            </div>
            <template v-else>
              <label
                >服务地址<input
                  required
                  v-model="url"
                  placeholder="https://api.example.com/v1"
                  autocomplete="off"
              /></label>
              <label
                >模型名称<input required v-model="model" placeholder="服务商提供的模型 ID"
              /></label>
            </template>
            <label
              >{{ custom ? 'API 密钥' : 'DeepSeek API Key' }}
              <input
                type="password"
                :required="!custom"
                autocomplete="off"
                spellcheck="false"
                v-model="secret"
                :placeholder="custom ? '本地服务可留空' : '粘贴你的 DeepSeek API Key'"
              />
            </label>
            <p v-if="!custom">
              验证通过后，密钥将保存在本机项目的 .env
              文件中。验证只查询模型列表。开始任务后，相关代码才会发送给 DeepSeek。
            </p>
            <p v-else>自定义配置仅在本次服务进程中使用。任务和相关代码将发送至所填地址。</p>
            <button
              class="primary block"
              type="submit"
              :disabled="saving || (custom ? !url.trim() || !model.trim() : !secret.trim())"
            >
              <LoaderCircle v-if="saving" class="spin" />{{
                saving ? '正在连接…' : custom ? '保存并使用' : '验证并启用 DeepSeek'
              }}
            </button>
          </form>
          <a
            v-if="!custom"
            class="block accent"
            href="https://platform.deepseek.com/api_keys"
            target="_blank"
            rel="noreferrer"
            >获取 DeepSeek API Key <ArrowUpRight
          /></a>
          <p>当前使用 {{ data.model || '本地模式' }}</p>
        </template>
        <template v-if="dialog === 'guide'">
          <h2>使用指南</h2>
          <h3>01　提问或操作仓库</h3>
          <p>
            在「我的仓库」中选择本地文件夹，或粘贴仓库 HTTPS
            地址。模型可直接对话并判断是否需要访问仓库。本地模式可在输入框的仓库菜单中查看工作区或同步仓库。按
            Enter 发送，Shift + Enter 换行。
          </p>
          <h3>02　确认实施方案</h3>
          <p>
            点击「批准并执行」后，助手会在独立 Git 工作区编辑代码，通过 Docker 运行 Python 和
            Node.js 测试，并根据失败日志最多修复两次。
          </p>
          <p>
            {{
              data.docker
                ? '已检测到 Docker CLI。运行测试需要启动 Docker 并准备对应镜像。'
                : '未检测到 Docker。测试将跳过，修改会标记为未验证。'
            }}
          </p>
          <h3>03　查看变更</h3>
          <p>
            点击「查看变更」检查代码差异并下载补丁。新任务从导入版本开始，继续当前任务则保留变更。
          </p>
          <button class="primary block" @click="modal('repos')">选择仓库</button>
        </template>
        <template v-if="dialog === 'search'">
          <h2>搜索任务</h2>
          <input v-model="query" placeholder="输入任务标题" autofocus />
          <div class="list">
            <button v-for="row in filtered" :key="row.id" @click="input='';openTask(row.id)">
              <MessageSquare /><span class="ellipsis">{{ row.title }}</span
              ><i :class="row.status"></i>
            </button>
          </div>
          <p v-if="!filtered.length">{{ query ? '没有匹配的任务' : '暂无任务记录' }}</p>
        </template>
        <template v-if="dialog === 'diff' && task">
          <h2>代码变更</h2>
          <a class="outline" :href="'/api/tasks/' + task.id + '/patch'" download
            ><Download />下载补丁</a
          >
          <pre
            class="diff"
          ><span v-for="(line,i) in task.diff.split('\n')" :key="i" :class="line.startsWith('+')?'add':line.startsWith('-')?'del':line.startsWith('@@')?'hunk':''">{{line+'\n'}}</span></pre>
        </template>
      </section>
    </div>
    <div v-if="error" role="alert" class="toast" @click="error = ''">{{ error }}<X /></div>
  </div>
</template>
