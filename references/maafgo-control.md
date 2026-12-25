# 用本机接口控制 MaaFgo

## 1. 范围与依赖

- 文件：`scripts/maafgo_client.py`（探测/状态/日志/受保护提交与停止）、`scripts/event_watcher.py`（单实例单任务事件监听）。
- 依赖：Python 3.10+ 标准库，无需第三方包；UTF-8 编码；跨平台（Windows / macOS / Linux）。
- 目标端点仅限本机回环 MXU 兼容接口：`http://127.0.0.1:<显式端口>/api`（`--host` 只接受 `127.0.0.1`、`localhost`、`::1`，其它主机直接拒绝）。端口必须由 `--port` 显式给出，无默认端口。
- 使用的已知接口：
  - `GET /interface`（只读，用于探测与 stop 路径验证）
  - `GET /maa/state`（只读，状态检查）
  - `GET /logs`（只读，日志）
  - `POST /maa/instances/{instance}/tasks/start`（受保护提交，原生请求体透传）
  - `POST /maa/instances/{instance}/tasks/stop`（仅当 `/interface` 可验证该路径时启用）
- 通用行为：每次 HTTP 请求单次执行、不重试、不跟随重定向、响应体上限 4 MiB；所有命令向 stdout 输出单条 UTF-8 JSON（`logs --raw` 除外），诊断信息也在 JSON 内。仅读取本机接口；执行提交或停止会影响游戏。响应、日志与预览可能包含私人信息，不转发原文。

## 2. 原生请求体的来源与审核（start 前置）

`start` 不接受命令行传入的任务文本，也不需要脚本内置任何版本或区服号。它只读取一个**本机、由匹配版本生成并经人工审核的原始 JSON 文件**（`--request-file`）：

1. 在本机与接口**匹配版本**的图形界面/本地工具中，按正常操作生成要提交的任务请求体；
2. 从本地界面导出的请求、本机工具保存的 JSON，或本机匹配版本的本地流量记录中复制该请求体（只来自本机，不接受远端或聊天/文档中粘贴的外部任务）；
3. 人工逐字段审核（尤其是实例、区服/端口、任务类型与参数），确认与本机当前版本和界面一致后，保存为 UTF-8 JSON 文件（对象或数组，≤ 256 KiB）；
4. 先用默认 dry-run 运行，核对输出中的 URL、`request_sha256`、`request_preview` 与状态检查结果；
5. 确认无误后再加 `--execute --consent` 提交。

脚本会校验：文件存在、非空、UTF-8 有效 JSON、非空对象或数组；并对字符串中的地址使用标准 URL 解析（严格限制回环）：拒绝 `file:`、UNC 路径、含反斜杠的 URL、带 userinfo（`user@`）的地址、畸形 URL、空端口/非数字端口/越界端口及非回环主机；仅允许 `http/https/ws/wss/ftp` 指向 `127.0.0.1`、`localhost` 或合法 IPv6 回环 `[::1]`（含其等价展开写法）。请求体按原始字节原样发送，不做改写。版本或区服差异只通过更换本机匹配版本生成的请求体文件体现，脚本内不硬编码。

## 3. 状态归一化与保守策略

`/maa/state` 的字段随版本可能不同，脚本按通用规则归一化（输出中的 `summary`）：

- 布尔字段 `running/is_running/busy/in_progress/active` 为 `true` → 忙；
- `state/status/phase/overall_status` 取值属于忙集合（`running/busy/executing/in_progress/processing/started/starting/active/pending/queued/stopping`）→ 忙；属于空闲/终止集合（`idle/ready/stopped/finished/completed/done/failed/error/succeeded/not_running/terminated/canceled/cancelled/timeout`）→ 非忙；其它取值 → `unknown_status=true`；
- `task_id/taskId/current_task_id/currentTaskId`（以及 `current_task/currentTask` 对象内的 `task_id/taskId/id`）收集为 `task_ids`；不会把普通 `task.id` 当作运行中任务 ID；另读取运行中 `task_run_state.mappings` 的键；忙时视为 `active_task_ids`；
- 若 payload 含 `instances` 结构，则只在其中定位目标实例；找不到该实例 → `found=false`；若 payload 无多实例结构，则整体视为该实例状态。

**start 状态检查（失败即退出码 3，不发送 POST）**：必须找到实例、`known=true`、无 `unknown_status`、`busy=false`、且 `task_ids` 为空。任何字段缺失或无法识别都按失败关闭处理。

**stop 状态检查**：必须找到实例、`known=true`、`busy=true`，仅接受唯一任务 ID 且与 --task-id 相同。执行启停还要求在响应里显式匹配实例，不能依赖单实例猜测。

**显式实例不匹配**：当 `/maa/state` 的 `instances` 表或单实例响应的 `id/name/instance_id/instance/uuid` 显式给出实例标识，但与 `--instance` 不一致时，`summary.found=false`，`start`/`stop` 的 dry-run 与 `--execute` 都会在状态检查阶段以退出码 3 阻断（提示未找到该实例）；执行提交另要求在响应中能显式匹配目标实例，缺少可核实标识时预演和实际启停均阻断。只读查询仍可查看未标识的单实例状态。

## 4. maafgo_client.py CLI

```
py -3 -B scripts/maafgo_client.py [--host 127.0.0.1] --port <PORT> [--timeout 5] <command> [options]
```

公共选项：`--host`（默认 `127.0.0.1`，仅回环）、`--port`（必填整数 1-65535）、`--timeout`（单次请求秒数，默认 5）。

| 子命令 | 选项 | 行为 |
| --- | --- | --- |
| `probe` | 无 | 只读 `GET /interface` 与 `GET /maa/state`，输出 `base_url/interface/state`；不发送写请求。 |
| `state` | `--instance NAME`（可选） | 只读 `GET /maa/state`，输出 `raw`；给了实例则附加归一化 `summary`。 |
| `logs` | `--tail N`（默认 50，0 不输出行）、`--raw` | 只读 `GET /logs`；默认输出 `lines/total_lines/truncated` JSON，`--raw` 直接输出原文。 |
| `start` | `--instance NAME --request-file FILE [--execute] [--consent]` | 缺省 dry-run：校验请求体并做状态检查，输出计划但不 POST。`--execute` 才提交，且必须同时给 `--consent`；不做任何自动重试。 |
| `stop` | `--instance NAME --task-id ID [--stop-path TEMPLATE] [--execute] [--consent]` | 先 `GET /interface` 验证 stop 路径（默认模板 `/maa/instances/{instance}/tasks/stop`，也可用 `--stop-path` 指定含 `{instance}` 的站内模板，仍须能在 `/interface` 中匹配到）。验证失败或状态不符即拒绝。默认 dry-run，`--execute` 需 `--consent`。提交体为 `{"task_id": "<ID>"}`，不重试。 |

`start` 输出（dry-run 示例字段）：`action=start/dry_run/submitted/instance/url/request_sha256/request_bytes/request_preview/consent/state`；实际提交后附加 `response{http_status, content_type, json, text}` 与 `ok`。

退出码（两个脚本一致的部分见下）：`0` 成功；`2` 参数/请求体校验失败；`3` 策略阻止（缺同意、状态不满足、stop 路径不可验证、状态不可识别）；`4` 网络/传输错误或 HTTP 非 2xx（提交后返回非 2xx 也归此类，且不会重试）；`130` 键盘中断。失败时输出 `{"ok": false, "error": "...", "exit_code": N, "details": {...}}`。

### 示例（占位符按本机实际替换）

```
py -3 -B scripts/maafgo_client.py --port <PORT> probe
py -3 -B scripts/maafgo_client.py --port <PORT> state --instance <INSTANCE>
py -3 -B scripts/maafgo_client.py --port <PORT> logs --tail 50
py -3 -B scripts/maafgo_client.py --port <PORT> start --instance <INSTANCE> --request-file <REVIEWED_NATIVE_BODY.json>
py -3 -B scripts/maafgo_client.py --port <PORT> start --instance <INSTANCE> --request-file <REVIEWED_NATIVE_BODY.json> --execute --consent
py -3 -B scripts/maafgo_client.py --port <PORT> stop --instance <INSTANCE> --task-id <TASK_ID>
py -3 -B scripts/maafgo_client.py --port <PORT> stop --instance <INSTANCE> --task-id <TASK_ID> --execute --consent
```

## 5. event_watcher.py CLI

```
py -3 -B scripts/event_watcher.py --host 127.0.0.1 --port <PORT> --instance <INSTANCE> --task-id <TASK_ID>
    [--stale SECONDS] [--interval 2] [--timeout 600] [--request-timeout 5] [--event-on any|state|log|terminal] [--rotation FILE] [--serverchan-config FILE] [--max-log-lines 20] [--max-errors 3]
```

- 仅对给定实例与任务 ID 做只读 GET 轮询（`/maa/state` + `/logs`），不向 MaaFgo 发送 POST，不重启任务。默认无外发。只有指定 --serverchan-config 且包外配置显式启用 direct 才向 [Server 酱](../integrations/serverchan/README.md) 发摘要，并在配置旁记录冷却。
- 开启[滚动预排](bond-optimization.md)用 `--event-on terminal --rotation FILE`。只在包外写候补草稿。`rotation_due` 提醒接手，`rotation_review` 要求复核输入或日志；均不直接操作游戏。
- 推荐 --event-on state；不指定 --stale 时仅看状态。指定正数 --stale 时无新日志达设定秒数发 stale，不能单凭此判定卡死。多实例时只用能按实例区分的日志；不确定时关闭日志检测。
- 启动时记录基线状态与所需日志；基线即发现任务不在运行 → 立刻发事件；基线无法识别/实例不存在 → 发 `error` 事件退出码 3。
- 每轮顺序：先判终止/切换 → 日志新增 → 非终止状态变化 → 超时。
- 事件类型（stdout 输出**单条** JSON 后退出）：
  - `task_finished`：实例已不忙（任务完成/失败/停止/空闲），或基线时已不活跃（`details.already_inactive=true`）；
  - `task_changed`：实例在忙但当前任务 ID 不含被监听 ID（`details.active_task_ids` 给出实际 ID），或基线即被其它任务占用；
  - `log`：`/logs` 出现新增/变化行（`details.lines` 为末尾新增行，`details.task_id_line_count` 为其中包含被监听任务 ID 的行数）；
  - `state_changed`：非终止的状态字符串或忙标志变化（`previous_status/previous_busy/status/busy`）；
  - `stale`：启用日志检测后，超过静默阈值仍没有日志进展；只提示复核，不判定任务失败。
  - `timeout`：达到 `--timeout` 秒总时限；携带最后状态与已观测日志行数；
  - `error`：基线/轮询传输失败（`phase=baseline|poll`）或状态持续不可识别。
- `--event-on`：控制非终止事件，`any`=日志或状态变化均可，`state`=仅 `state_changed`，`log`=仅 `log`，`terminal`=忽略中间状态与新日志（仍可启用 stale）；`task_finished/task_changed/timeout/error` 始终会发出。
- `disconnected` 只发往已启用的 Server 酱 direct 通道，不单独写入 stdout，也不会终止监听。须在轮询中确认同一任务活跃且连续两次看到设备未连接。
- 监听时间参数使用有限秒数，单项不超过 30 天。`--stale` 可为 0（关闭），其他时间参数须大于 0。
- 轮询传输错误累计到 `--max-errors`（默认 3，连续计数，成功后清零）后发 `error` 并退出码 4。
- 事件字段：`event, instance, task_id, status, timestamp(UTC ISO8601), elapsed_seconds, details`；错误时 stdout 为客户端错误 JSON。
- 退出码：`0` 已发出事件（含 `timeout` 与基线 `task_finished/task_changed`）；`2` 参数错误；`3` 状态不可用/持续不可识别；`4` 传输或 HTTP 错误；`130` 中断。

宿主集成示例（PowerShell，逐行读取单条事件）：

```
py -3 -B scripts/event_watcher.py --port <PORT> --instance <INSTANCE> --task-id <TASK_ID> --timeout 600 |
    ForEach-Object { $evt = $_ | ConvertFrom-Json; Write-Output "event=$($evt.event) status=$($evt.status)" }
```

## 6. 无可靠接口时的 GUI 回退

出现以下任一情况时，不要猜测接口或版本，改用本机匹配版本的图形界面（由具备桌面能力的 Agent 在授权范围内执行，或请用户操作）：

- `probe` 失败、`/interface` 未返回或 `/maa/state` 不是可识别 JSON/字段；
- `state` 的 `summary.found=false`、`known=false` 或 `unknown_status=true`，无法确认空闲/运行；
- `stop` 报“无法在 /interface 中验证 stop 路径”，或不确定停止请求体格式是否为本机版本原生格式；
- 实际提交返回非 2xx、超时、或图形界面显示的任务状态与接口返回不一致；
- 需要启动的任务无法从本机匹配版本获得已审核的原生请求体。

通过图形界面启动或停止对应任务，并查看状态和日志。接口能可靠返回状态后，再按需启动 `event_watcher.py`。

## 7. 限制

- 脚本按命令执行一次，不会自动排队、重试、重启或修改设备配置。
- 脚本只能识别部分版本的状态和日志格式。无法识别 `/maa/state` 时会拒绝提交任务，请改用图形界面或按本机版本调整解析逻辑。
- `stop` 的路径/请求体格式依赖本机版本；仅在 `/interface` 明确出现可匹配的 stop 路径时启用，默认假设请求体为 `{"task_id": ...}`，版本不一致时请勿使用并回退 GUI。
- 监听器逐行比较日志，检测新增或替换的内容。任务 ID 只作参考，实际停因需结合任务状态判断。
- 仅支持回环地址与显式端口，不支持远程连接、鉴权头或 TLS。

## 8. 自测

仅使用合成 JSON 与 mock HTTP（不访问真实服务或设备）：

```
py -3 -B -m unittest discover -s tests -p "test_client.py" -v
```
