# MaaFgo Agent

供 AI Agent 使用的 FGO 周回技能。支持电脑上的安卓模拟器，以及电脑通过 ADB 连接的安卓手机。实际战斗由 [MaaFgo 桌面版](https://github.com/xlxyvergil/MaaFgo) 执行，**不是独立游戏客户端，也不是手机 APK**。

可以只用其中一项功能。例如，拿一张攻略截图生成作业、估算一次宝具伤害，或者检查一项已经停止的周回。无需先导入完整账号，也不要求手机 Root。

## 从哪里开始

| 想做什么 | 入口 | 需要什么 |
| --- | --- | --- |
| 确认电脑能否连接目标设备 | [环境与设备](references/device-setup.md) · [本机控制](references/maafgo-control.md) | 实际控制需兼容的 MaaFgo 和已授权的 ADB 连接 |
| 把文字、截图里的打法整理成作业 | [编队原则](references/team-building.md) · [作业格式](references/battle-script.md) | 关卡、关键站位与操作顺序；可先离线校验 |
| 估算宝具伤害或模拟整套打法 | [伤害计算](references/damage.md) | 单发估算用本地脚本；完整模拟另用 Chaldea / Laplace |
| 确定礼装、后排和满绊换人顺序 | [账号数据](references/box-management.md) · [羁绊优化](references/bond-optimization.md) | 自选候选名单或脱敏 Box；[FGOBondApp 适配器](integrations/fgobondapp/README.md) 可选 |
| 查看进度、确认停因、按预算续跑 | [任务管理](references/operations.md) · [异常复核](references/recovery.md) | 本机状态与日志；自动唤醒取决于 Agent 宿主 |
| 发微信或 App 提醒 | [Server 酱](integrations/serverchan/README.md) | 可选，默认关闭。需自行配置收件渠道和密钥 |

## 安装

使用可读取本地文件的 Agent。附带 Python 脚本需要 **Python 3.10 或更新版本**，只用标准库。只做离线计算，不用安装 MaaFgo 或连接设备。

**Codex**：在有仓库读取权限的环境中，任选一种方式安装，避免重复加载。

- 在目标工作区的 `.agents/skills/` 目录下运行下列命令。已存在同名技能时先核对版本，别直接覆盖。
- 或下载仓库 ZIP，解压后把包含 `SKILL.md` 的那一层目录改名为 `maafgo-agent`，放入宿主支持的技能目录。

```sh
git clone https://github.com/SkadiRepository/MaaFgo-Agent.git maafgo-agent
```

确认文件路径为 `maafgo-agent/SKILL.md`。重新打开会话。其他 Agent 可以从 [SKILL.md](SKILL.md) 直接读取操作说明。

**第一次连接**：安装 [MaaFgo 桌面版](https://github.com/xlxyvergil/MaaFgo/releases)，选定实例和设备后，可先这样问：

> 用 $maafgo-agent 检查本机 MaaFgo 和目标设备。只检查，不启动任务。

实际使用以本机版本为准。脚本只连接显式指定的本机回环接口；没有兼容接口时，可由具备桌面操作能力的 Agent 查看界面，或改为人工操作。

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

```mermaid
flowchart TB
    U["用户指令"] --> A["AI Agent 决策层"]
    A --> E["环境管理"]
    A --> P["任务规划"]
    A --> D["异常决策"]
    P -.-> X["账号数据 · Chaldea 等"]
    P -.-> Y["羁绊优化 · FGOBondApp 可选"]
    P -.-> Z["伤害计算 · 本地公式 / Laplace"]
    X -.-> P
    Y -.-> P
    Z -.-> P
    E --> M["本机 MaaFgo 控制层"]
    P --> M
    D -->|经授权处理| M
    M --> V["安卓模拟器"]
    M --> H["安卓手机"]
    M --> L["本机日志与事件监听"]
    L -.-> W["唤醒 Agent · 需宿主支持"]
    W -->|复核并按授权介入| A
    L -.-> N["Server 酱 · 微信或 App 提醒"]
    N --> O["通知用户"]
    L -.-> T["运行记录与复盘"]
```

虚线表示可选路径。监听器跟踪的是**本机 MaaFgo 的实例和任务**，不是某款手机。可以只发提醒，也可以先由 Agent 复核，必要时再通知用户。通知本身不能操作游戏，也不等于恢复授权。

## 运行与数据边界

- 生成方案、开始战斗、自动恢复、换队和资源支出分别确认。先检查站位和预算，再用计划内的一局验证。用户手动停止后不自动重启。
- 个人 Box、截图、日志、通知配置和密钥保存在仓库外。只提供本次所需数据；不把原始登录响应交给 Agent。使用第三方服务前先确认发送的内容。
- 伤害估算依赖已核实的数值，不会自动还原所有关卡机制。羁绊优化只比较输入范围内的候选，不保证覆盖账号外或未知配置。
- 在仓库根目录运行 `python -B -X utf8 -m unittest discover -s tests` 进行离线测试。发布前见 [审查清单](docs/REVIEW.md)。

## 项目与上游

独立社区项目，与游戏运营方及所列项目没有官方隶属关系。仓库不附带游戏素材、上游客户端或 FGOBondApp 数据库。外部工具、数据来源及许可说明见 [NOTICE](NOTICE)。
