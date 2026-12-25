# Server 酱 · 可选的微信 / App 提醒

开启后，电脑上的监听器会通过 Server 酱把任务消息发到微信或 App。通知默认关闭。Server 酱只负责推送消息，不能通过微信控制游戏或唤醒 Agent。

## 快速开始

1. 在 [Turbo](https://sct.ftqq.com/)、[Server 酱³](https://sc3.ft07.com/) 或 [Max](https://max.ft07.com/) 设置收件渠道，确认对应版本和账号支持你想用的微信或 App 渠道。模块按 [官方 SDK](https://github.com/easychen/serverchan-sdk) 的三种 SendKey 前缀选择服务，不能通过配置改成任意网址。
2. 从 Skill 根目录运行以下命令，先在本机预览。把 [config.example.json](config.example.json) **复制到 Skill 外**的私人目录，副本取名为 serverchan.json。示例中用 ../private，按需改成自己的路径。副本里把 enabled 改为 true，label 改成可公开的关卡别名，其他项可暂不改。不要把真实姓名、UID、设备名或密钥写入配置。
3. 在运行监听器的进程环境中设置 `SERVERCHAN_SENDKEY`。可用系统的环境变量界面或密钥管理器注入，重开终端后生效。不在聊天、命令行参数、日志、仓库里填密钥。仅设置变量不会发消息。
4. 第一条命令只在本机预览。用户同意发送测试消息后，再执行带 `--send` 的第二条命令，检查手机是否收到。`sent` 表示服务端已接收请求。

~~~text
python -B -X utf8 integrations/serverchan/notify.py --test
python -B -X utf8 integrations/serverchan/notify.py --config ../private/serverchan.json --test --send
~~~

测试消息不含任务数据，不计入冷却时间。发送前需要在仓库外创建并启用自己的配置文件，示例文件只供预览。

## 选择一种通知方式

### 直接提醒（direct）

需要直接收到任务提醒时，选择 `direct`。确认任务正在运行，替换命令中的三个占位符。已有[监听器](../../scripts/event_watcher.py)时，给原命令加上 `--serverchan-config` 和已启用的配置文件路径即可，同一任务只运行一个监听器。

~~~text
python -B -X utf8 scripts/event_watcher.py --port PORT --instance INSTANCE --task-id TASK_ID --event-on terminal --interval 6 --timeout 86400 --stale 600 --serverchan-config ../private/serverchan.json
~~~

- 复用同一份本机状态和日志。terminal 跳过普通日志和中间状态。如果无法按实例区分日志或任务本来就很久不写日志，删掉 --stale 600。静默和接口错误都不是战斗失败的证据。
- 监听器只输出一条本地 JSON 后退出，原退出码不变，推送结果在 stderr。遇到任务结束、异常、静默、切换任务或监听超时均会退出；宿主应按[恢复说明](../../references/recovery.md)复核后再挂。示例 86400 秒是监听时限，不是停刷时间。确认当前活动任务 ID 且连续两次看到 connected=false 时另发断连提示，不另开轮询。
- 监听器识别出手动停止、取消、启动时已停止、任务切换、监听超时或普通日志更新时，默认不推送。如果客户端把手动停止也标为 `Failed`，直接通知无法区分这两种情况，可改用下方的复核模式。
- 不要将含原始日志的事件直接发到聊天或推送服务。监听器只把摘要交给通知模块。

### 复核后再提醒（agent_only）

只想在需要帮忙时收到消息，可设置 `"mode": "agent_only"`。监听器将事件交给已授权的 Agent 或本地程序检查。任务已恢复、已处理、已切换或手动停止时，无需提醒。确实需要用户操作时，把下例 JSON 保存在仓库外的 `../private/event.json`，调用一次通知工具。没有回调或处理程序时用 `direct`。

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
| 监听器 | failed（报错）、stopped_unknown（停因不明）、completed（明确成功）、stale（静默）、no_clear（有日志但长时间未见新结算，仅监听保活）、recognition_loop（同一识别项持续未命中，仅监听保活）、watch_error（监听异常）、disconnected（设备断连） | 开 |
| 复核者提供 | bond_blocked（满绊待处理）、inventory_full（满仓）、quest_closed（关卡关闭）、recovered（已恢复）、needs_help（其他待处理） | 开 |
| 复核者提供 | started（开始）、bond_rotated（自动换人成功） | 关 |

- 监听器的 task_finished 依据状态拆分为成功、失败或结果待确认，不把普通 idle 当成成功。仅支持上述结构化事件，不从日志猜关卡、次数或人名。direct 也可接收复核者提供的结构化事件。复核者应使用可信的本地状态，不照抄非可信文本。
- 只发固定模板、配置中的作业别名、通知时间，以及事件中已有的纯数字任务号和合法进度。不会附加实例名、截图、Box、日志、用户输入的错误详情或密钥。不同作业推荐使用不同别名。
- 同一配置、别名、实例、任务、事件默认冷却 600 秒（cooldown_seconds：1–86400）。发送前用短事务写入带过期时间和随机所有者的占位并提交，网络请求不持有 SQLite 写锁。占位阻止并发重复发送；成功后记为已发送，失败则释放占位，异常退出后占位在 timeout_seconds × (retries + 1) + 5 秒后过期可重试。旧版仅含 sent 表的数据库可直接沿用。记录保存在配置旁的同名 .notify.sqlite3，仅保存去重摘要、时间戳、占位过期时间和随机所有者，不保存密钥、消息、实例名或任务号。需要私人目录可写。发送失败不记成功。不同类型事件不互相遮挡。
- timeout_seconds 是单次网络操作超时（1–10 秒），retries 是传输失败或 5xx 时重试次数（0–2）。若服务器已接收但回复丢失，重试可能重复送达，可设为 0。失败不重启或停止 MaaFgo。
- preview 预览；disabled 未启用；ignored 被策略过滤；cooldown 已去重或占位发送中；missing_key / invalid_key 检查环境变量与大小写；invalid_input / invalid_config_or_module 检查配置、路径、模块；state_error 检查目录写权限或并发；rejected 检查收件渠道、服务限制与密钥；unavailable 检查网络。独立脚本失败退出码 2。
- 关闭：将配置副本 enabled 改回 false 或下次启动时移除 --serverchan-config。已运行的监听器在准备发送时会重读配置；修改模式或从关闭切到开启时，重新绑定正确的任务 ID。不要重启游戏任务。
