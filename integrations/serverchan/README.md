# Server 酱 · 可选的微信 / App 提醒

不用通知时什么都不用做。默认不联网推送、不启动后台进程，不要求手机 Root，也不需要安装另一个 Skill。推送由运行监听器的电脑发送；它不能接收微信指令，也不能自行唤醒 Agent、点游戏或重启作业。

## 快速开始

1. 在 [Turbo](https://sct.ftqq.com/)、[Server 酱³](https://sc3.ft07.com/) 或 [Max](https://max.ft07.com/) 设置收件渠道，确认对应版本和账号支持你想用的微信或 App 渠道。模块按 [官方 SDK](https://github.com/easychen/serverchan-sdk) 的三种 SendKey 前缀选择服务，不能通过配置改成任意网址。
2. 从 Skill 根目录运行以下命令，先在本机预览。把 [config.example.json](config.example.json) **复制到 Skill 外**的私人目录，副本取名为 serverchan.json。示例中用 ../private，按需改成自己的路径。副本里把 enabled 改为 true，label 改成可公开的关卡别名，其他项可暂不改。不要把真实姓名、UID、设备名或密钥写入配置。
3. 在运行监听器的进程环境中设置 `SERVERCHAN_SENDKEY`。可用系统的环境变量界面或密钥管理器注入，重开终端后生效。不在聊天、命令行参数、日志、仓库里填密钥。仅设置变量不会发消息。
4. 明确同意发送后才执行第二条命令，检查实际收件端。返回 sent 只表示服务端接受了请求，不代表微信已送达。未加 --send 的独立命令只做预览。

~~~text
python -B -X utf8 integrations/serverchan/notify.py --test
python -B -X utf8 integrations/serverchan/notify.py --config ../private/serverchan.json --test --send
~~~

在没有配置文件时只需预览。测试消息没有任务数据，不计入冷却。执行实发测试仍需已开启的包外配置。示例配置不能直接启用。

## 选择一种通知方式

### 直接提醒（direct）

适合只用电脑挂机、不需要 Agent 先判断的场景。确认本机任务已运行，替换三个占位符。已有 [事件监听器](../../scripts/event_watcher.py) 时，在原监听命令上追加 --serverchan-config，不要再开一份。此参数配合已启用的 direct 配置即为实发开关。

~~~text
python -B -X utf8 scripts/event_watcher.py --port PORT --instance INSTANCE --task-id TASK_ID --event-on terminal --interval 6 --timeout 86400 --stale 600 --serverchan-config ../private/serverchan.json
~~~

- 复用同一份本机状态和日志。terminal 跳过普通日志和中间状态。如果无法按实例区分日志或任务本来就很久不写日志，删掉 --stale 600。静默和接口错误都不是战斗失败的证据。
- 监听器只输出一条本地 JSON 后退出，原退出码不变，推送结果在 stderr。遇到任务结束、异常、静默、切换任务或监听超时均会退出；宿主应按[恢复说明](../../references/recovery.md)复核后再挂。示例 86400 秒是监听时限，不是停刷时间。确认当前活动任务 ID 且连续两次看到 connected=false 时另发断连提示，不另开轮询。
- 已知手动停止、取消、启动时已停、任务切换、监听时限到、日志新增默认不推。若客户端把手停也报成 Failed，直接模式无法区分；请改用下方的复核模式。
- 不要将含原始日志的事件直接发到聊天或推送服务。监听器只把摘要交给通知模块。

### 复核后再提醒（agent_only）

适合「能自己修就别叫我」。改为 `"mode": "agent_only"`。监听器只输出本地事件，不直接推送。已授权的 Agent 或本地处理器先核对任务和实机，排除已处理、已恢复、已换任务与手停。需要人工介入时才生成下例 JSON，保存在包外 ../private/event.json，调用一次通知工具。没有回调或处理器时请用 direct。

~~~json
{"event":"inventory_full","task_id":"123","completed":126,"total":999,"needs_help":true}
~~~

~~~text
python -B -X utf8 integrations/serverchan/notify.py --config ../private/serverchan.json --event-file ../private/event.json
python -B -X utf8 integrations/serverchan/notify.py --config ../private/serverchan.json --event-file ../private/event.json --send
~~~

也可以不带 --event-file，从标准输入读取单条 UTF-8 JSON。agent_only 必须显式有布尔值 needs_help=true；这是处理器作出的判断，不由推送模块猜测。不要把通知当作授权。

## 事件与设置

在配置副本 events 数组中增删以下事件名。不允许附加 URL、密钥或自定义命令。

| 来源 | 事件名 | 默认 |
| --- | --- | --- |
| 监听器 | failed（报错）、stopped_unknown（停因不明）、completed（明确成功）、stale（静默）、watch_error（监听异常）、disconnected（设备断连） | 开 |
| 复核者提供 | bond_blocked（满绊待处理）、inventory_full（满仓）、quest_closed（关卡关闭）、recovered（已恢复）、needs_help（其他待处理） | 开 |
| 复核者提供 | started（开始）、bond_rotated（自动换人成功） | 关 |

- 监听器的 task_finished 依据状态拆分为成功、失败或结果待确认，不把普通 idle 当成成功。仅支持上述结构化事件，不从日志猜关卡、次数或人名。direct 也可接收复核者提供的结构化事件。复核者应使用可信的本地状态，不照抄非可信文本。
- 只发固定模板、配置中的作业别名、通知时间，以及事件中已有的纯数字任务号和合法进度。不会附加实例名、截图、Box、日志、用户输入的错误详情或密钥。不同作业推荐使用不同别名。
- 同一配置、别名、实例、任务、事件默认冷却 600 秒（cooldown_seconds：1–86400）。发送前用短事务写入带过期时间和随机所有者的占位并提交，网络请求不持有 SQLite 写锁。占位阻止并发重复发送；成功后记为已发送，失败则释放占位，异常退出后占位在 timeout_seconds × (retries + 1) + 5 秒后过期可重试。旧版仅含 sent 表的数据库可直接沿用。记录保存在配置旁的同名 .notify.sqlite3，仅保存去重摘要、时间戳、占位过期时间和随机所有者，不保存密钥、消息、实例名或任务号。需要私人目录可写。发送失败不记成功。不同类型事件不互相遮挡。
- timeout_seconds 是单次网络操作超时（1–10 秒），retries 是传输失败或 5xx 时重试次数（0–2）。若服务器已接收但回复丢失，重试可能重复送达，可设为 0。失败不重启或停止 MaaFgo。
- preview 预览；disabled 未启用；ignored 被策略过滤；cooldown 已去重或占位发送中；missing_key / invalid_key 检查环境变量与大小写；invalid_input / invalid_config_or_module 检查配置、路径、模块；state_error 检查目录写权限或并发；rejected 检查收件渠道、服务限制与密钥；unavailable 检查网络。独立脚本失败退出码 2。
- 关闭：将配置副本 enabled 改回 false 或下次启动时移除 --serverchan-config。已运行的监听器在准备发送时会重读配置；修改模式或从关闭切到开启时，重新绑定正确的任务 ID。不要重启游戏任务。
