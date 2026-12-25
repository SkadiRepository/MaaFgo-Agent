# MaaFgo Agent

> **本项目不是 MaaFgo 本体。** 这是一个基于 MaaFgo 的 FGO 集成自动化托管系统 Skill。
> 如果你要下载或使用 MaaFgo，请前往 [MaaFgo 原项目仓库](https://github.com/xlxyvergil/MaaFgo)。

这套 Skill 教 AI Agent 在电脑上使用 MaaFgo，支持安卓模拟器和通过 ADB 连接的安卓手机。

你可以发一张攻略截图，让 Agent 按你的练度配队、算伤害、写作业，不必先导入完整账号。如果 Agent 还能查看和操作游戏画面，也可以让它按关卡情况推进地图、切换队伍，再交给 MaaFgo 周回。遇到异常，Agent 按你事先给的规则处理。

## 从哪里开始

| 想做什么 | 入口 | 需要什么 |
| --- | --- | --- |
| 确认电脑能否连接目标设备 | [环境与设备](references/device-setup.md) · [本机控制](references/maafgo-control.md) | 实际控制需兼容的 MaaFgo 和已授权的 ADB 连接 |
| 把文字、截图里的打法整理成作业 | [编队原则](references/team-building.md) · [作业格式](references/battle-script.md) | 关卡、关键站位与操作顺序；可先离线校验 |
| 估算宝具伤害或模拟整套打法 | [伤害计算](references/damage.md) | 单发估算用本地脚本；完整模拟另用 Chaldea / Laplace |
| 确定礼装、后排和满绊换人顺序 | [账号数据](references/box-management.md) · [羁绊优化](references/bond-optimization.md) | 自选候选名单或 Box；[FGOBondApp 适配器](integrations/fgobondapp/README.md) 可选 |
| 查看进度、查找停因、继续周回 | [任务管理](references/operations.md) · [异常处理](references/recovery.md) | 本机状态与日志；自动唤醒需要运行环境支持回调 |
| 担心监听器意外退出 | [监听保活](references/watch-guard.md) | 可选。交给电脑的任务调度器，恢复后补查任务结果，不自动重开游戏 |
| 发微信或 App 提醒 | [Server 酱](integrations/serverchan/README.md) | 可选，默认关闭。需自行配置收件渠道和密钥 |

## 使用前

把 [SKILL.md](SKILL.md) 和同目录文件一起交给能读取本地文件、执行命令的 Agent。附带脚本使用 Python 3.10+ 标准库。只做离线规划不用连接设备。

- 实际操作：[MaaFgo 桌面版](https://github.com/xlxyvergil/MaaFgo/releases)，连接你选定的安卓模拟器或手机。
- 按需选用：[Chaldea / Laplace](https://cn.chaldea.center/)（账号数据与战斗模拟） · [FGOBondApp](https://github.com/NOBU1999/FGOBondApp)（羁绊数据） · [Server 酱](integrations/serverchan/README.md)（消息提醒）。

## 可以直接这样问

下面是一些示例。把关卡、次数和队伍换成自己的就可以了。

**检查连接**
> 帮我看看 MaaFgo 连的是哪台设备，现在有没有任务在跑？

**从攻略生成作业**
> 照这张攻略图做一份作业，第一位借助战。哪些从者和礼装是必需的？看不清的地方标出来，检查好把文件发给我。

**判断能不能稳定击杀**
> 攻略用的是 90 级三宝，我的是 100 级二宝。按这两张截图算一下，宝具最低伤害能打多少？还要补刀吗？

**规划羁绊轮换**
> 用我的 Box 配一下后排和礼装，前排不变。看看每人一局能拿多少羁绊，谁会先满，满了换谁。

**连续换人**
> 助战礼装随缘，谁先满就换谁。候补快用完时提前算下一批。换人后如果调整礼装能多拿羁绊，就把礼装和候补一起重排。

[滚动预排](references/bond-optimization.md)需要当前队伍和羁绊数据。MaaFgo 负责换人，切换下一批和调整礼装由 Agent 在任务停下后处理。

**指定次数和补给**
> 用刚配好的队伍刷 20 次，只用自然体力。有人满绊就停。

**处理异常**
> 刚才怎么停了？帮我查查打完了几局，还能刷几局，先别重开。

## 常见问题

**MaaFgo 已经打开了，为什么 Agent 连不上？**

先核对 MaaFgo 桌面界面（MXU）的本机接口、端口和实例名。当前版本没有兼容接口时，可以手动启动，或让支持桌面操作的 Agent 使用图形界面。能读到任务状态但看不懂战斗日志时，仍可查看任务是否在运行，先别按日志统计局数或安排换人。见[本机控制](references/maafgo-control.md)。

**周回中断后，怎么接着刷？**

告诉 Agent 继续上次的任务。它会先查停因和已完成次数，按剩余次数和补给上限继续。原打法已经跑通过，且中断与战斗无关，就不用再试一局。

**羁绊优化提示礼装太多怎么办？**

一次最多比较 16 个候选礼装条目。先去掉未持有、已占用或对本队不生效的礼装，再从剩下的候选里选出最优组合。见[羁绊优化](references/bond-optimization.md)。

**为什么收到提醒后，Agent 没有自动续跑？**

Server 酱负责给你发消息，不会唤醒 Agent。[监听保活](references/watch-guard.md)支持通过 `codex queue` 唤醒会话；其他 Agent 需要接入各自的回调。收到事件后，Agent 还要核对停止原因和你允许续刷的条件。见[异常处理](references/recovery.md)。

**一段时间没有新日志，就是卡死了吗？**

不一定。加载、找助战或长回合都可能暂时没有日志。反过来，反复报错也会产生新日志。[监听保活](references/watch-guard.md)可以分别提醒「没有新日志」和「长时间没有新的通关记录」。先看任务是否还在运行。仍不确定时，隔一会儿对比两张截图，别重复启动。

## 离线试用

进入仓库根目录，任选一行运行。Windows 可把 `python` 换成 `py -3`。示例都是演示数据，不是可直接刷本的配置。

```sh
python -B -X utf8 scripts/battle_builder.py validate examples/battle.json
python -B -X utf8 scripts/np_damage.py examples/damage.json
python -B -X utf8 scripts/box_manager.py examples/box.json
python -B -X utf8 scripts/bond_optimizer.py examples/box.json examples/plan.json
python -B -X utf8 scripts/task_manager.py examples/task.json examples/live.json
python -B -X utf8 integrations/serverchan/notify.py --test
```

- 伤害示例：目标 240,000 HP，200 档乱数中有 141 档能击杀，最低伤害还差 14,652。
- 羁绊示例：两段轮换，5 局合计 12,700。
- 任务示例：剩余 17 局，只输出判断，不会启动任务。
- 通知示例：只在本机预览，不会发送消息。

## 工作方式

![从指令到周回：任务异常时可唤醒 Agent 复核](docs/workflow.svg)

虚线框里的工具可以按需选用。Agent 根据电脑上 MaaFgo 的日志跟踪周回进度。微信提醒和异常唤醒可以分别开启。

## 周回设置和账号数据

- 按你指定的次数和补给上限运行。中断后只补剩下的次数。手动停止后不会自动重开。
- 个人 Box、截图、日志、通知配置和密钥保存在仓库外。只提供本次所需数据；不把原始登录响应交给 Agent。使用第三方服务前先确认发送的内容。
- 伤害计算要考虑关卡机制。羁绊优化只比较你提供的从者和礼装。

## 项目与上游

本项目采用 [GNU AGPL-3.0](LICENSE) 许可。独立社区项目，与游戏运营方及所列项目没有官方隶属关系。仓库不附带游戏素材、上游客户端或 FGOBondApp 数据库。外部工具、数据来源及许可说明见 [NOTICE](NOTICE)。
