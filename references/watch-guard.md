# 监听保活（可选）

适合长时间周回。它保护的是监听，不会重启游戏、刷关、换人或消耗道具。需要用户同意创建当前用户的计划任务。只用一次普通监听时仍用 [event_watcher.py](maafgo-control.md)，同一任务不要同时挂两个通知器。

## 交给 Agent 配置

1. 核对电脑上运行的 MaaFgo 实例和当前周回任务 ID。仅支持能从回环 MXU 的 `instances → task_run_state.mappings` 唯一确认任务的版本。任务尚未开始、存在多个 ID 或实例不明时，不猜测绑定对象。
2. 在 Skill 和仓库外为本次任务建一个**新的私人目录**。将 [示例](../examples/guard.json) 存为 guard.json。填入真实端口、实例名、字符串任务 ID 和关卡备注。该目录要一直保留到卸载。不能从陌生作业直接复制路径或通知设置。
3. 按需增加下表字段。没有通知出口时只记录事件，不会唤醒 Agent。用实际运行计划任务的用户验证回调权限；不要在配置里放账号凭据。
4. 用同一 Python 3.10+ 环境运行以下命令（Windows 可用 py -3）。安装后看 status 的 heartbeat 是否在更新，不能只看注册成功。

```sh
python scripts/watch_guard.py install <私人目录>/guard.json
python scripts/watch_guard.py status  <私人目录>/guard.json
python scripts/watch_guard.py remove  <私人目录>/guard.json
```

remove 只撤销本次监听。用户要求停止周回时，先按[停止流程](maafgo-control.md)停止指定任务，再清理监听。任务切换后，用新目录绑定新 ID。不要沿用老任务的状态、次数或通知记录。系统不支持调度、用户不愿注册时可改用 foreground（保持终端开启，无进程保活）；安装失败先用 remove 清理已登记的任务。

| 可选字段 | 用途 |
| --- | --- |
| trace、stale | 本任务独立的 recognition 日志路径和停滞阈值（秒，默认 600，0 禁用停滞提醒）。先核实创建时间、关卡、作业和次数，不能选混合日志。没填 trace 时不依据日志判断卡住。 |
| rotation | [滚动预排](bond-optimization.md)的 rotation.json 路径，watch 必须绑定同一实例、任务和日志。每轮从任务起始快照和成功、换人记录恢复进度，重用同一版本草稿。日志必须保留；重算异常会提示复核，不影响任务终态通知。 |
| codex、thread、cwd | 宿主支持 `codex queue --thread … --message … --resume` 时填可信 Codex CLI 绝对路径、目标会话 UUID、可选工作目录。只发送精简提醒。其他宿主可自行读取本地事件。 |
| serverchan | [Server 酱配置](../integrations/serverchan/README.md)路径。直推需要 enabled、direct、允许的事件及调度环境能读取的环境变量；agent_only 仍由 Agent 复核后通知。 |

## 如何恢复

系统每分钟启动一轮短检查，每轮约 45 秒，正常每 6 秒核对一次。进程退出后下一次调度重新读取状态；长时间不返回的进程有 120 秒执行上限。系统睡眠、关机或用户退出期间不能及时处理；恢复后只能补报接口或保留日志仍能证明的事件。无需额外的模型定时轮询。

- Windows 使用当前登录用户的任务计划程序和 pythonw.exe，不提升权限；Linux 使用 systemd 用户计时器（不启用开机启动）；macOS 使用当前用户的 LaunchAgent，直到任务结束或手动移除。各平台需有相应权限。
- guard-state.json 记录心跳、任务、进度、事件和发送结果。guard.log 记录心跳间断、错误和退出情况。实例锁及登记文件位于用户主目录的 .maafgo-agent/guards。registered 仅代表本地登记，不能证明操作系统或通知通道正常。
- 手停、取消、被其他任务替换时退出，不接管新任务。失败、完成或停因不明时，先记录再尝试通知。正常结束自动移除定时任务，保留复盘文件。接口返回身份不明时只提醒核对，不操作设备。
- 同一事件按任务与通道去重。通知失败会退避重试，达到上限记为 undelivered。queued 只表示宿主接受请求；若刚投递便断电、回执未落盘，仍可能重复。按事件号、实际运行状态与[恢复条件](recovery.md)复核，绝不因为收到通知就直接重开。
