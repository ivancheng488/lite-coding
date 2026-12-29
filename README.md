# Lite Coding

本地单用户 Web 编程助手。Vue 3 + TypeScript 前端通过 FastAPI 创建任务，Python 工具循环在仓库快照上工作。SQLite 保存会话、方案版本、变更和事件。

## 开始

需要 Python 3.9–3.12、Node.js 20、npm 和 Git。在项目根目录运行以下命令。首次启动会建立虚拟环境、下载依赖并构建界面。

```sh
./start.sh
```

打开 [本地工作台](http://127.0.0.1:8765)。在 tiny-cart 仓库选择「本地模式」，点击「修复问题」并发送。检查方案，点击「批准并执行」，展开测试结果，在「查看变更」中下载补丁。也可以在原任务里继续审查。

本地模式使用固定规则，支持文本文件概览和内置购物车示例。修改意见会记录在示例方案中，示例修复动作固定。自定义需求要切换到模型模式。

## 配置模型

打开[模型设置](http://127.0.0.1:8765/#settings)，选择 DeepSeek，粘贴[从官方平台获取的 API Key](https://platform.deepseek.com/api_keys)，点击「验证并启用 DeepSeek」。服务会先查询官方模型列表，验证成功后在本机项目根目录的 `.env` 中保存 `DEEPSEEK_API_KEY`、`LITE_BASE_URL` 和 `LITE_MODEL`。文件为明文，权限 0600，已通过 .gitignore 排除。不要上传或分享。默认使用 [deepseek-flash](https://api-docs.deepseek.com/zh-cn/)，地址为 `https://api.deepseek.com`。未设置密钥时可使用本地示例。

也可手动配置 `.env` 后重启。环境变量优先。其他服务可从「自定义接口」配置，需支持 Chat Completions、工具调用和 usage，使用独立的 `LITE_API_KEY`。自定义配置默认只在本次服务进程中使用。模型模式会将任务、相关文件路径和源码发往所选服务，请在导入前移除凭据和敏感数据。数据库 `.lite/tasks.db` 含明文快照、任务和工具记录，请勿共享或提交。

每个任务默认累计 60,000 tokens。可用 `LITE_TOKEN_BUDGET` 调整。按响应中的 usage 计量，超限时终止当前轮并放弃本轮修改，最后一次请求仍可能产生超出预算的费用。分析任务会在本地提取目录统计、依赖声明、README 节选和源码符号。模型最多补充查找两轮，重复查询会被跳过。每轮补充读取的内容合计不超过 5400 字节，按剩余预算提前转入总结。其他模型任务每次运行最多 12 轮，工具输出限制为 6000 字符。预算按整个任务累计，已用完时可以带着原问题另建任务，新任务使用原始快照。

## 工作区和执行边界

- 在「我的仓库」中导入本地文件夹，或指定 GitHub / Gitee 公开 HTTPS 仓库与分支。仅处理 UTF-8 文本，应用不限制文件数量、仓库总大小或单个文件大小。过滤部分凭据文件、二进制和依赖目录。远程拉取在本地临时目录完成。导入时会在内存中构建完整快照，大型仓库会占用更多内存和磁盘空间。
- 每个新任务从导入快照开始。输入「同步仓库」可在没有变更的远程任务中获取新快照。「查看工作区」直接列出文件。其他请求按关键词路由为分析、问答、规划、编码或审查。
- 规划可以读取、列举和搜索文件。批准当前版本才开放精确替换和新建文件。审批是任务级授权，仍需审阅最终差异。审查使用独立上下文和只读工具，结构化问题必须引用有效代码行，已有变更时仅接受新增或修改行。
- 不提供任意 Shell，不向原目录写入，不会自动推送或创建 PR。下载补丁后在对应的原始版本目录中先用 `git apply --check /path/to/lite.patch` 检查，确认后可用 `git apply /path/to/lite.patch` 应用。
- 只有逐字匹配内置修复样例的本地示例会直接运行 Python 测试。外部项目测试需要正在运行的 Docker 及已下载的 `python:3.12-slim` 镜像（可用 `docker pull python:3.12-slim` 准备）。只运行 Python unittest discover，不安装项目依赖，使用只读挂载、禁网、非特权用户和资源限制。未检测到测试或环境不可用时请查看测试日志。仅对自己信任的仓库运行。
- 本地服务仅绑定回环地址。没有登录和多用户隔离，请勿暴露到公网。使用单进程，重启会将执行中的任务标为中断，待审批任务和已完成任务可重新打开。

## 开发与验证

```sh
.venv/bin/python -m pytest -q
npm run build --prefix frontend
```

运行服务后可用 `npm run dev --prefix frontend` 启动热更新，Vite 将 /api 代理到本机 8765。接口列表见 [FastAPI 文档](http://127.0.0.1:8765/docs)。

| 文件 | 职责 |
| --- | --- |
| backend/main.py | HTTP 路由、请求校验和应用初始化 |
| backend/agent/runtime.py | 任务调度、版本审批、取消、验证和快照保存 |
| backend/agent/loop.py | 调用模型、执行工具、回传结果并判断何时结束 |
| backend/agent/context.py、overview.py | 对话历史、仓库索引、读取去重和内容裁剪 |
| backend/agent/budget.py | 任务累计用量、每轮输出上限和分析总结预留 |
| backend/agent/prompt.py、intent.py | 系统提示词和任务意图识别 |
| backend/agent/events.py、offline.py | SSE 事件回放与离线示例 |
| backend/models/base.py | 模型接口与兼容 Chat Completions 的客户端 |
| backend/models/config.py、deepseek.py | 配置读取、DeepSeek 密钥验证与保存 |
| backend/tools/registry.py | 按任务类型和审批状态注册工具并校验调用权限 |
| backend/tools/filesystem.py、search.py、review.py | 文件读写、代码检索和审查问题记录 |
| backend/store.py | SQLite 快照和可按事件序号回放的记录 |
| backend/workspace.py | 导入、路径检查和 Git 补丁 |
| backend/verify.py | 隔离运行单元测试 |
| frontend/src | 工作台、任务流、仓库和模型设置 |

SSE 推送运行阶段、工具记录、用量与完成的回答。模型使用非流式请求，暂不逐字输出。测试通过模拟 HTTP 模型响应验证工具协议，无需付费密钥。
