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

## 使用前

把 [SKILL.md](SKILL.md) 和同目录文件一起交给能读取本地文件、执行命令的 Agent。附带脚本使用 Python 3.10+ 标准库。只做离线规划不用连接设备。

- 实际周回：[MaaFgo 桌面版](https://github.com/xlxyvergil/MaaFgo/releases)，连接你选定的安卓模拟器或手机。
- 按需选用：[Chaldea / Laplace](https://cn.chaldea.center/)（账号数据与战斗模拟） · [FGOBondApp](https://github.com/NOBU1999/FGOBondApp)（羁绊数据） · [Server 酱](integrations/serverchan/README.md)（消息提醒）。

## 可以直接这样问

从下面任选一句，把关卡、预算和队伍换成自己的。只想做规划时，不需要授权实机操作。

**检查连接**
> 用 maafgo-agent 看看电脑上的 MaaFgo 连的是模拟器还是手机。列出可确认的实例和当前任务，别启动或停止周回。

**从攻略生成作业**
> 按这张截图生成战斗作业。第一位借助战，后排会换人，不要锁定后排。先列出你认出的站位和每回合的操作，不确定的地方标出来，校验完把文件给我。

**判断能不能稳定击杀**
> 攻略是 90 级三宝，我的是 100 级二宝。按我发的面板和敌方状态算最低伤害，告诉我最差还差多少。别把需要补刀算成宝具稳杀。

**规划羁绊轮换**
> 固定前排，用这份脱敏 Box 配后排和礼装。助战礼装不固定，先不算。按队伍 COST 上限，给出每局有效羁绊、谁先满和换人后的收益。只出方案。

**限定预算周回**
> 用刚确认的队伍打当前关卡，共 20 局，只用自然体力。先试一局，算在 20 局里。确认结算正常再继续；满绊、体力不足或关卡结束就停。

**处理异常**
> 核对刚才的异常是不是当前任务。已经恢复、我手动停过或任务换了就别动。否则先告诉我停在哪、成功了几局、还剩多少预算，不要直接重开。

## 常见问题

**手机一定要 Root 吗？**

不需要。先确认电脑能通过 ADB 识别并控制目标设备。能连上但点偏时，检查截图尺寸、方向和触控映射，见[环境与设备](references/device-setup.md)。

**Agent 能看到 MaaFgo 窗口，为什么不能直接启动？**

能看到窗口不代表本机控制接口可用。让 Agent 先做只读探测，核实端口、实例和状态。没有兼容接口时，可改用宿主支持的桌面操作，或手动启动。见[本机控制](references/maafgo-control.md)。

**作业校验通过了，为什么还要试一局？**

校验检查的是文件结构和动作参数，不验证实机站位、技能目标、助战条件或实际伤害。先用计划内的一局对照战斗与结算。

**羁绊优化提示礼装太多怎么办？**

每次最多输入 16 个候选礼装条目。先排除未持有、已被占用或对本队不生效的礼装。缩小候选后，结果只代表这批候选。见[羁绊优化](references/bond-optimization.md)。

**为什么收到提醒后，Agent 没有自动续跑？**

消息推送、唤醒会话和恢复授权是三件事。Server 酱只负责通知；Agent 宿主还要支持接收事件。收到事件后需核对原任务、停因和剩余预算，见[异常复核](references/recovery.md)。

**一段时间没有新日志，就是卡死了吗？**

不一定。加载、找助战或长回合都可能暂时没有日志。先核对任务 ID、状态和两次间隔截图，别重复启动。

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

本项目采用 [GNU AGPL-3.0](LICENSE) 许可。独立社区项目，与游戏运营方及所列项目没有官方隶属关系。仓库不附带游戏素材、上游客户端或 FGOBondApp 数据库。外部工具、数据来源及许可说明见 [NOTICE](NOTICE)。
