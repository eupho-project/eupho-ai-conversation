# Eupho AI 对话处理器

把**一轮** AI Conversation Format v1 对话原件转换成普通记录。模块 `eupho.ai_conversation.messages` 只提供 Processor，不提供聊天应用、采集器、消息接口或单独的前端。已有记录应用可直接显示 Core 渲染的正文，例如：

```text
用户（1/1）：根据这份数据[文件]和说明绘图。[音频][视频 · 不可用]
助手（1/1）：[图片]这是示意图。
```

## 输入与隔离

- 精确匹配 `ai_conversation` / `acf.turn.v1` / `application/json`，最大 **4 MiB**（含）。输入为一份 UTF-8 JSON，不接受 ZIP、相对文件路径、原始会话日志、单独的附件或未声明格式的 JSON。
- [processor.py](processor.py) 的 `records(raw: bytes) -> list[dict]` 可独立测试。它调用 `acf.loads(raw, profile="eupho")`，失败或超限抛出 `Rejected`（`ValueError` 子类）。[acf.py](acf.py)、[turn.schema.json](turn.schema.json) 和 [合成样例](examples/turn.json) 是 [Eupho Formats 固定修订](https://github.com/eupho-project/eupho-formats/tree/62b4542c866ee1d9889b1f0acf6e97bfbc4c8838) 的离线副本；[来源清单](formats.lock.json)锁定路径、提交及 SHA-256。运行时不依赖其他仓库。详见 [ACF v1 映射](https://github.com/eupho-project/eupho-formats/blob/62b4542c866ee1d9889b1f0acf6e97bfbc4c8838/docs/ai-conversation/eupho-mapping.md)。
- Tenon 入口还核对 Core 原件时间：起点等于 `turn.started_at`，排他终点等于 `turn.ended_at + 1 ms`。逐消息使用 `created_at`，包括跨午夜和同一刻的多条消息；`ended_at` 为 `null`，不推断工作时长。
- 不联网处理原件、不调用模型、不读附件、不跟随路径或链接、不缓存其他轮次。资产和正文一律是不可信数据，引用**不是授权**，不验证附件是否真实存在；取附件仍须由有权的应用在同一实例、同一账号内另行办理。`unavailable` 保留原因，不把策略排除的元数据补回来。
- Core 不向处理器交付账号或 `source_id`。记录的原件、来源、生产者、批次和归属由 Core 绑定，处理器不伪造也不跨原件关联。跨轮聚合须使用授权范围内的来源命名空间，不能只按 `message_id` 或会话名合并。

## 结构化记录与还原

每条消息至少一条 `type=ai_message, evidence=observed, format=acf.message.v1` 候选，仅提交 `data`，不同时提交 `content`。格式声明只使用 Core 支持的对象、数组、标量及简单约束，模板只引用必填顶层标量：`{speaker}（{segment_index}/{segment_count}）：{body}`。定义与模板一经登记不可覆盖，破坏性变化需换格式名。

1. `platform`、`conversation`、`turn` 保留原件快照。`message_id`、`role` 和可选的 `parent_id`、`replaces_id`、`interrupted`、`model` 在各段重复；时间见记录 `started_at`。`message_index` 按原列表从 1 开始，不按时间重排。
2. 在同一来源、原件与处理批次内，按 `message_index`、`segment_index`（均从 1 开始）排列。先核对 `segment_count` 和段号连续性；缺段不能当完整消息。`body` 是普通查看器的显示投影，不是还原数据源。
3. 依序读取 `parts`，`index` 是原消息内从 1 开始的块序号。同一序号的 `text` 原样拼接，保留空白、换行、控制字符和 Unicode；`data` 块先拼接同序号的 `data_json` 字符串，再解 JSON，避免任意嵌套穿透 Core 的 16 层限制；保留解析后的 JSON 值，不保证原件的 JSON 词法或排版。媒体块包含 `type`、`asset_id` 和对应 `asset` 快照，重复引用仍保留原顺序。

分段同时计量 UTF-8 和 JSON 转义成本，正文预留为 60 KiB，块与显示投影预算 192 KiB。批次生成完毕才开始发送；对紧凑 UTF-8 JSON 逐条复核 `data ≤ 256 KiB`、候选 ≤ 512 KiB、模板正文 ≤ 64 KiB；整批 ≤ 4096 条、候选 ≤ 8 MiB、正文 ≤ 16 MiB。正文与结构化字段重复计量，**原件小于 4 MiB 也可能超过输出限额**，这时整体打回，绝不截断。

## Tenon 包与运行条件

清单见 [package.toml](package.toml)。基线为 [Eupho Server ba2eef7](https://github.com/eupho-project/eupho-server/tree/ba2eef7ccc580b173d828a141e44458f64294866)：[Processor 2.0](https://github.com/eupho-project/eupho-server/blob/ba2eef7ccc580b173d828a141e44458f64294866/docs/protocol/processor.md)、[Task Context 最低 4.0，基线绑定 4.1](https://github.com/eupho-project/eupho-server/blob/ba2eef7ccc580b173d828a141e44458f64294866/docs/protocol/task-context.md)。使用同修订锁定的 [Tenon SDK b2a6767](https://github.com/eupho-project/tenon-host/tree/b2a6767ccabf648ef1b9d20d6e86dabde135858a/sdk/python)，非本机旧版 Tenon。参考 [包模板 dev](https://github.com/eupho-project/eupho-package-template/tree/66a94302d7951329c96502116b35cbe3f66f01cb) 和 [位置处理器 main](https://github.com/eupho-project/eupho-location/tree/cee6ddde9c1810ab68d5b482c1ea19566fed4e3d)（查阅时后者无 `dev`）。

- Linux、Bash、`flock`、`/proc`、Git、Python 3.14.8、`uv`（验证版本 0.13.6，须在 `/usr/local/bin`、`/usr/bin` 或 `/bin` 中，不再打包一套 uv 二进制）。依赖固定于 [pyproject.toml](pyproject.toml) 和 [uv.lock](uv.lock)。
- 管理员须先为模块准备独占的绝对路径 `TENON_MODULE_CACHE`，在只读包根执行 `./launch --prewarm` 准备依赖，首次无缓存时需有权读取 GitHub 和 PyPI 或相应镜像。正常由宿主调用 `./launch`，仅离线同步锁定环境，缺少依赖直接失败。预热进程不读取协议 stdin、不向 stdout 输出，也不继承 Pipe 交付套接字。
- 需 Tenon 两向服务许可、当前 Core 反向绑定、Core 准入和用户明确原件范围授权。仅首次收件时具备资格才自动派单；不靠重传恢复用户已删改的记录。
- [main.py](main.py) 单槽接手，确认 `start` 回执送出后才工作。非空受支持原件用 `receive` Pipe 单次 `open`，每次读限 5 秒，核对大小和 EOF，按实收字节计算 SHA-256；串行等待每条 `emit` 的明确回执，最后 `complete`。不支持的输入、格式/时间错误、超限分别用静态原因 `invalid-input`、`input-too-large` 或 `output-too-large` 打回；读取或提交失败使用 `fail`，终态回执不明不补发。换绑或停止时关闭端点、不转交旧句柄。没有部分成功或跨任务补算。

## 合成验证

在隔离环境准备好锁定依赖后，以下测试全程不需用户实例、账号、真实会话、数据库或网络。测试不安装 Tenon 包。

```sh
uv sync --locked --no-dev --no-install-project  # 仅首次准备依赖，可能联网
uv run --offline --no-sync python -B -m unittest discover -v
```

默认套件含纯映射、限额、失败注入及真实 Python SDK 子进程测试：[test_wire.py](tests/test_wire.py) 通过本地 stdio、Unix socketpair 和 SCM_RIGHTS 模拟宿主与 Core，走握手、Pipe 交付、原件读取、回调和关闭。未连接实际服务。

另可用固定修订的 Core 源码和其独立依赖环境（另含 `jsonschema==4.25.1`）验证真实描述解析、暂存及二次渲染，不启动数据库或模块服务。此项是可选开发检查，生产包不依赖 Core 私有实现：

```sh
PYTHONPATH="$CORE_SOURCE" "$CORE_PYTHON" -B -m tests.check_core -v
```

检查覆盖范围见 [check_core.py](tests/check_core.py)。本地通过不等同于 Tenon 安装、真实授权、数据库事务发布或现有客户端显示验收。

## 同步上游格式

默认测试会自动核对副本摘要。在已取回固定修订的环境，运行 `FORMATS_REPO=/path/to/eupho-formats python3 -B -m unittest tests.test_formats -v`，同时与指定提交中的 Git 对象逐字节比较。更新时在一个 PR 中一起更新清单修订、三份副本和各自的摘要，运行两边的合成测试；不要只改本地校验器或从浮动分支取文件。新格式先审查兼容性再修改处理器声明。

## 许可证

本项目采用 [Apache License 2.0](LICENSE)。第三方依赖适用各自的许可。
