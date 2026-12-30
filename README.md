# Lite Coding

本地单用户 Web 编程助手。Vue 3 + TypeScript 前端通过 FastAPI 创建任务，Python Agent 在独立的 Git Worktree 中修改代码。SQLite 保存会话、审批版本、Git 提交引用和事件。

## 开始

需要 Python 3.9–3.12、Node.js 20、npm 和 Git。在项目根目录运行以下命令。首次启动会建立虚拟环境、下载依赖并构建界面。

```sh
./start.sh
```

打开 [本地工作台](http://127.0.0.1:8765)，在「我的仓库」中导入本地文件夹或远程仓库。只有一个仓库时会自动选中它。有多个仓库时，请先选择要操作的仓库。

模型模式下可以直接聊天，无需选择仓库。每次自由输入（包括追问和修改意见）由当前模型先判断意图。识别请求只包含当前消息、模型名、是否选择仓库、是否在等审批，以及追问时的上次意图和最多 320 个字符的上次需求。不会附带文件列表、源码、差异或工具。普通聊天在这次请求里直接回答，实时天气等需要联网的信息目前无法查询。模型回答不符合约定的 JSON 格式时，系统停止处理该消息。识别用量计入任务统计。

本地模式请从输入框的仓库菜单选择「查看工作区」或「同步仓库」。这两项操作无需调用模型。配置模型后，选择「修复问题」，描述需求并发送。检查方案并点击「批准并执行」后，即可查看测试结果、审查修改并下载补丁。

## 配置模型

打开[模型设置](http://127.0.0.1:8765/#settings)，选择 DeepSeek，粘贴[从官方平台获取的 API Key](https://platform.deepseek.com/api_keys)，点击「验证并启用 DeepSeek」。服务会先查询官方模型列表，验证成功后在本机项目根目录的 `.env` 中保存 `DEEPSEEK_API_KEY`、`LITE_BASE_URL` 和 `LITE_MODEL`。文件为明文，权限 0600，已通过 .gitignore 排除。不要上传或分享。默认使用 [deepseek-flash](https://api-docs.deepseek.com/zh-cn/)，地址为 `https://api.deepseek.com`。未设置密钥时可用本地模式查看仓库概览。

也可手动配置 `.env` 后重启。环境变量优先。其他服务可从「自定义接口」配置，需支持 Chat Completions 和工具调用，使用独立的 `LITE_API_KEY`。自定义配置默认只在本次服务进程中使用。模型模式会将任务、相关文件路径和源码发往所选服务，请在导入前移除凭据和敏感数据。本地 `.lite/` 含源代码、任务、测试输出和数据库备份，均为明文，请勿共享或提交。测试日志可能作为修复反馈发往所选模型。

## 上下文压缩与用量

任务可以持续追问和修改，累计 Token 用量只用于展示。模型服务未返回用量时，界面会标明该次调用未报告用量，任务照常继续。模型服务商仍可能按实际用量收费或限制请求。

每次请求的消息和工具定义合计默认最多 24,000 个 UTF-8 JSON 字节，在项目根目录的 `.env` 中设置 `LITE_CONTEXT_BYTES` 并重启服务即可调整。单次上下文窗口不随历史用量变化。

- 每次请求都完整保留系统提示、当前需求和本轮待修订或已批准的方案。必要内容放不下时会在调用前停止，避免遗漏授权范围。
- 工具调用和结果按整轮保留。空间不足时会提取先前的操作、文件路径、查询结果和测试反馈，长输出优先保留首尾。近期调用如果连参数都放不下，就整组转为摘要。摘要不包含旧的推理字段。修改文件后会清除早期查询摘要中的过时内容。
- 追问时根据原任务事件重建历史摘要。审查任务继续使用独立上下文。大型 Git 差异增加变更清单，便于重新定位文件。摘要可能省略细节，修改前应重新读取源码。
- 压缩在本地进行，不会为摘要额外调用模型。时间线显示消息压缩前后的字节数和汇总轮次，压缩事件只记录统计值，不保存摘要正文。历史任务与测试日志仍保留在本机。
- 制定或修订方案时最多调研三轮。如果整批查询已经执行过，模型会根据已有证据直接整理方案。批准后才可修改代码。待审批期间的普通聊天保留原方案和审批版本。
- 分析任务提取目录、依赖、README 节选和源码符号，最多补查两轮，每轮最多补充 5400 字节。其他模型任务单次运行最多 12 轮，单次工具输出最多 6000 字符。

## Git 工作区

- 本地文件夹由浏览器一次性上传过滤后的 UTF-8 文本，在 `.lite/repos/<仓库 ID>` 创建独立 Git 基线。原目录、原有 Git 历史和未上传的文件不会被修改。大文件夹仍需足够的浏览器内存。
- GitHub 私有仓库使用本机 GitHub CLI 的登录。安装 gh 后执行 `gh auth login`，确保服务进程能在 PATH 或项目的 `.lite/bin/` 中找到 gh。导入和同步都使用普通 HTTPS 地址，不要在地址中填写令牌。凭据助手只用于 github.com 的克隆请求，不写入仓库配置。Gitee 仅支持公开仓库。
- 远程仓库使用 HTTPS 浅克隆。导入时分批检查文本，只将允许的普通文件检出到基线，忽略符号链接、子模块、二进制和部分凭据路径。克隆的 Git 对象库仍含原始提交中的内容。从仓库菜单选择「同步仓库」可创建新基线，保留旧任务的版本。
- 分析和规划按需读取文件。点击「批准并执行」后，从基线或上次保存的任务版本建立独立 Worktree。路径为 `.lite/workspaces/<任务 ID>-<随机标识>`。内部提交只保存到本机，不会自动向远程推送。请勿在这些托管目录手动改文件或切换分支。
- 取消、越权或运行异常会放弃未发布的修改。正常结束时保存新的独立提交，清理上一份干净的工作区。测试失败或未运行时仍保留差异，方便继续修复或人工检查。下载补丁后，在对应的原始版本目录先运行 `git apply --check /path/to/lite.patch`。
- 首次启动新版服务时，旧的有效 JSON 快照会迁入 Git，清空对应的 SQLite 文件列。迁移前自动备份数据库到 `.lite/before-worktrees-*.db`。升级后若需备份，请停止服务并保存整个 `.lite/` 目录，单独备份数据库无法恢复 Git 工作区。工作树使用本机路径，恢复时应放回原位置。

## 隔离测试和修复

只有批准编码方案后才开放 `git_status`、`git_diff`、 `run_tests` 和 `run_command`。命令参数必须完整匹配白名单，不接受任意 Shell。运行前将允许的文件复制到临时目录，不包含 Git 元数据、环境配置或原始工作区挂载。仅对可信项目启用测试。

| 命令 | 自动检测条件 | 隔离环境 |
| --- | --- | --- |
| `python -m unittest discover -v` | 存在 `test*.py` | Python 3.12 Docker 或 Python WASI |
| `npm test` | 根目录 package.json 定义了 test 脚本 | Node 22 Docker，离线运行 |
| `node --test` | 无上述 npm 脚本且存在支持的 Node 测试文件 | Node 22 Docker |

模型返回总结前若有修改，系统自动检查当前版本。相同命令的结果只复用于未改变的代码。失败或超时会把日志送回模型，最多自动请求两次修复。每次审批最多运行 6 条命令，单条最多 45 秒，保留末尾 8000 字节输出。修改任务中「已完成」表示检测到的测试已通过，「待修复」表示失败或超时，「未验证」表示缺少测试或无法运行。测试结果不能替代人工审阅。

### 准备运行时

如已安装 Docker，先准备需要的镜像。工具不会自动拉取镜像或安装仓库依赖。运行时禁用容器网络，使用非特权用户、只读挂载、256 MiB 内存、1 个 CPU 和 48 个进程上限。需要额外依赖的项目可能无法执行。

```sh
docker pull python:3.12-slim
docker pull node:22-slim
```

纯 Python 标准库项目也可选用 Wasmtime 运行 [CPython WASI 构建包](https://github.com/brettcannon/cpython-wasi-build)。在项目根目录安装到虚拟环境，安装器校验固定版本的 SHA-256。仅向 WASI 提供只读标准库和测试目录，限制线性内存为 256 MiB，不继承宿主机环境和网络能力。此环境与原生 CPython 在扩展模块、系统调用等方面存在差异。

```sh
.venv/bin/python -m pip install -r requirements-wasi.txt
.venv/bin/python -m backend.wasi_runtime
```

两种运行时都不可用时跳过验证。服务保持单进程、本地单用户运行，无登录与多用户隔离，请勿暴露到公网。重启会将中断的任务标为失败，不会自动续跑。

## 开发与验证

```sh
.venv/bin/python -m pytest -q
npm run build --prefix frontend
```

运行服务后可用 `npm run dev --prefix frontend` 启动热更新，Vite 将 /api 代理到本机 8765。接口列表见 [FastAPI 文档](http://127.0.0.1:8765/docs)。

| 文件 | 职责 |
| --- | --- |
| backend/main.py | HTTP 路由、请求校验和应用初始化 |
| backend/agent/runtime.py | 任务调度、版本审批、取消和工作区发布 |
| backend/agent/loop.py | 调用模型、执行工具、回传结果并判断何时结束 |
| backend/agent/context.py、overview.py | 任务历史、仓库索引、差异清单和读取去重 |
| backend/agent/compaction.py | 按消息组压缩工具记录、提取摘要和分配输入空间 |
| backend/agent/payload.py | 模型请求构建、单次上下文窗口和用量统计 |
| backend/agent/prompt.py、intent.py | 系统提示词、模型意图识别和输出校验 |
| backend/agent/events.py、offline.py | SSE 事件回放与本地仓库概览 |
| backend/models/base.py | 模型接口与兼容 Chat Completions 的客户端 |
| backend/models/config.py、deepseek.py | 配置读取、DeepSeek 密钥验证与保存 |
| backend/tools/registry.py | 按任务类型和审批状态注册工具并校验调用权限 |
| backend/tools/filesystem.py、search.py、review.py | 文件读写、代码检索和审查问题记录 |
| backend/store.py | 快照迁移、SQLite 任务元数据和事件 |
| backend/workspace.py、git_workspace.py | 路径检查、仓库导入、独立工作树和 Git 补丁 |
| backend/agent/checks.py | 测试结果复用、失败反馈和重试上限 |
| backend/verify.py、wasi_runner.py | Docker 与 WASI 隔离执行 |
| frontend/src | 工作台、任务流、仓库和模型设置 |

SSE 推送运行阶段、工具记录、用量与完成的回答。模型使用非流式请求，暂不逐字输出。测试通过模拟 HTTP 模型响应验证工具协议，无需付费密钥。
