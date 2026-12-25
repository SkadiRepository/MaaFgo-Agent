# MaaFgo 原生编队战斗脚本工具

`scripts/battle_builder.py` 是离线工具：读取或生成 MaaFgo 原生编队方案（Chaldea `BattleShareData` 风格，加上 MaaFgo 编辑器扩展），只做结构化生成、修改、校验和摘要。它不启动模拟器/游戏、不连接任何服务，也不计算伤害或保证通关。

- 运行环境：Python 3.10+，仅用标准库，UTF-8 JSON（允许带 BOM 读取，写出统一为无 BOM、`\n` 换行）。
- **只写新文件**：`--output` 指向已存在的文件、符号链接（含悬空符号链接），或路径中任一父级含悬空符号链接时直接拒绝，原文件不会被修改或覆盖。需要保留旧版时，先自行另存到项目外。
- 仓库里的 `examples/battle.json`、`examples/battle-edit.json` 全部是虚构占位数据（`svtId`、礼装 ID 均为虚构），不是真实游戏记录或用户作业；请勿把真实账号、编队或作业数据写进公开示例。
- 校验规则按当前 MaaFgo 原生 Battle 方案格式独立实现；字段 ID 是否在图鉴/账号中存在、技能是否真的需要我方目标、当回合发牌与冷却等，仍需由游戏或编辑器确认。

## 快速命令

在项目根目录执行（按需替换文件名，输出路径必须不存在）：

```powershell
py -3 -B scripts/battle_builder.py validate examples/battle.json
py -3 -B scripts/battle_builder.py validate examples/battle.json --fixed-only --json
py -3 -B scripts/battle_builder.py summary examples/battle.json
py -3 -B scripts/battle_builder.py build spec.json --output new-plan.json
py -3 -B scripts/battle_builder.py build spec.json --template native-base.json --output new-plan.json --fixed-only
py -3 -B scripts/battle_builder.py edit examples/battle.json examples/battle-edit.json --output edited-plan.json
```

退出码：`0` 校验通过并已写出（如适用）；`1` 校验有错误（`build`/`edit` 此时不会写出文件）；`2` 参数、读写或 patch 结构错误，或输出文件已存在。

校验报告最多列出 `MAX_ISSUES`（200）条问题；超出部分计入 `omitted`，`error_count`/`warning_count` 独立统计且不受截断影响，`valid` 依据完整错误计数。`build`/`edit` 的 `--json` 只向 stdout 输出单条 JSON（写出成功时含 `written` 路径字段），中文进度提示仅在非 `--json` 模式输出。

## 原生 JSON 结构

顶层：

- `team`：编队；`onFieldSvts` 与 `backupSvts` 各为 3 槽数组（前排 1–3 号位，候补 4–6 号位），空位写 `null` 或 `{}`（自由位）。
- `team.mysticCode`：`null` 或 `{"mysticCodeId": 整数, "level": 0–10}`。使用御主技能时必须设置 `mysticCodeId`。
- `team.name`：可选字符串。
- `actions`：动作数组；省略等同于空数组（无固定回合，走默认自动战斗）。
- `delegate`：可选，主要用于 `replaceMemberIndexes`（换人双方）及特殊技能选择队列。
- 其他可选透传字段：`maaAdvancedStrategy`、`maaBondRotation`、`options`、`quest`、`isCritTeam`、`minBuild`、`appBuild`；BBC 导入的 `_source: "bbc"`、`_bbcWaveTurns` 等会被保留。本工具只对其中少量类型做检查，不执行它们。

从者槽位对象常用字段：

| 字段 | 含义 |
| --- | --- |
| `svtId` | 从者 ID，正整数；空位不要写 0，直接写 `null` 或 `{}` |
| `supportType` | `none`（自有，默认）/`friend`（好友）/`npc`；历史 `fixed` 兼容但提示。全队最多一个助战 |
| `lv` / `tdLv` | 等级 1–120 / 宝具等级 1–5，未指定则省略 |
| `skillLvs` / `appendLvs` | 主动技能 3 项 0–10 / 追加技能 5 项（兼容 3 项）0–10 |
| `equip1` / `equip2` / `equip3` | 礼装 `{"id": 正整数, "lv": 0–100?, "limitBreak": 布尔}`；冠位从者可用 `equip3`（追加礼装），`equip2` 为羁绊礼装槽 |
| `grandSvt` | 冠位从者布尔标记；`classBoardData.grandBondEquipSkillChange` 设置羁绊礼装效果 |
| `starMapLevel` / `grandStarMapLevel` | 仅助战筛选，整数 0–9999；冠位星图要求 `grandSvt: true` |
| `actor`（动作/出卡内） | 可选实例绑定 `{"initialSlot": 0–5, "svtId": 正整数}`，指向初始槽位，换人/退场后仍跟随原从者 |

动作类型（`actions` 中按顺序执行，遇到 `attack` 结算为 1 个回合；末尾悬空技能会补一个默认出卡回合并提示）：

- `{"type": "skill", "svt": 0–2, "skill": 0–2, "options": {...}}`：从者技能，`svt` 是**当前**前排 0–2。`svt` 为 `null` 或省略表示御主技能，`skill` 是 0–2。
- `options.playerTarget`：我方目标，0–2（当前前排）；`options.enemyTarget`：敌方目标 0–8。敌方编号沿用 Chaldea：每排从右向左 0–2、3–5（MaaFgo 还会换算为自带槽位），6–8 为奥尔加玛丽角 L / 角 R / 本体。`random`、`threshold` 只透传。
- `{"type": "attack", "attacks": [...], "options": {"enemyTarget": n}?}`：出卡组，最多 3 张。`attacks: []` 是明确空回合（只按默认策略出普通卡）；省略 `actions` 才是“没有固定回合”。
  - 宝具：`{"isTD": true, "svt": 0–2, "card": -1}`；同一回合同一槽位最多一次。`svt/card` 省略的旧写法会提示。
  - 普通面卡：`{"isTD": false, "svt": 0–2, "card": 0–4, "cardType": 1|2|3}`。`card` 是该从者 5 张牌组的索引，**不是屏幕位置**；`cardType`：`1`=Arts、`2`=Buster、`3`=Quick（也接受 `"arts"/"buster"/"quick"`）。同一从者同一 `card` 不能重复。
  - Maa 扩展：`{"isTD": true, "anyServant": true}`（任意可用从者宝具）；`{"isTD": false, "anyServant": true, "cardType": 2}`（任意从者指定颜色面卡）；`{"isAuto": true}`（该位置交给默认选卡补齐，不能混入其它卡片字段）。`anyServant` 卡不能再带 `svt`/`actor`/`card`/`critical`，且 `isTD` 必须显式给布尔值。
  - `critical` 仅模拟记录，实战不保证暴击。
- `{"type": "retire", "svt": 0–2, "actor": {...}}`：声明当前前排自然退场；要求存在已指定从者、未退场的候补递补，且退场者与递补者不同名。退场者移出前排且不能再用。
- 换人：必须使用换人服（`mysticCodeId` 属于 `scripts/battle_builder.py` 顶部的 `ORDER_CHANGE_IDS = {20, 210, 440}`）的御主技能 3，即 `{"type":"skill","svt":null,"skill":2}`，并在 `delegate.replaceMemberIndexes` 按出现顺序给出 `[前排0–2, 候补0–2]`（历史兼容候补 3–5 绝对索引）。缺换人配置或有多余换人配置都会报错。BBC 方案通常正是这种写法。
- **换人礼装集合维护**：`ORDER_CHANGE_IDS` 是校验器识别换人服并消耗 `replaceMemberIndexes` 的唯一集合，当前为 `{20, 210, 440}`。游戏新增、移除或调整换人服 ID 时，修改 `scripts/battle_builder.py` 顶部该常量，并同步更新本节与下文攻略转录中的说明即可，无需改动动作格式；未列入集合的礼装释放技能 3 不会消耗换人配置，残留 `replaceMemberIndexes` 会报 `unused_swap`。
- 额外回合：主回合 `attack` 动作可带 `"maaExtraTurns": [{"actions": [...], "delegate": {...}?}]`。每个额外回合必须有非空 `actions`，且最后一个动作必须是唯一的 `attack`；不能再嵌套。额外回合在本轮未推进时依次执行，共享前面的阵容变化，但主回合不假设它们一定发生。

`delegate` 其它字段：`tdTypeChanges` 队列值 1–3（或色名）、`skillActSelectSelections` 队列值 0–2 会检查范围；其余模拟类字段非空会报“不支持”。`_source: "bbc"` 的方案可直接校验并保留 BBC 字段；纯空回合等 BBC 无法等价表达的语义不要硬塞进 BBC，改用原生方案。

## 固定核心校验（`--fixed-only`）

默认严格模式把 `null` / `{}` 视作空位，会检查空位被技能/出卡/目标引用、未指定从者的助战、全队无前排、无助战、前 3 回合无宝具提示等问题。

`--fixed-only` 只检查固定核心，不绑定自由位：

- 允许 `{}` / `null` 自由位，不要求所填助战明确从者，不报无助战/无前排/未指定助战属性等提醒。
- 允许技能、出卡、我方目标指向自由位（按位置执行）；动作编号、顺序、换人配对、宝具/面卡字段、重复卡、退场逻辑、`actor` 与已固定身份的对应关系仍照常检查。
- 固定位自身的类型、等级范围、重复自有从者、最多一个助战等仍然检查。
- 自由位上的 `retire` 只给出提示，不推演自由位阵容。

## `build`：结构化生成编队

`spec.json` 是精简输入，不是完整原生文件：

```json
{
  "name": "我的编队",
  "mysticCodeId": 210,
  "mysticCodeLevel": 10,
  "front": [
    {"svtId": 900101, "supportType": "none", "lv": 90, "tdLv": 2, "skillLvs": [10, 10, 10]},
    {},
    {"svtId": 900201, "supportType": "friend", "starMapLevel": 0}
  ],
  "backup": [null, null, null],
  "actions": [
    {"type": "skill", "svt": 0, "skill": 0},
    {"type": "skill", "svt": null, "skill": 2},
    {"type": "attack", "attacks": [{"isTD": true, "svt": 2, "card": -1}]}
  ],
  "delegate": {"replaceMemberIndexes": [[0, 0]]}
}
```

- 支持字段：`name`、`mysticCodeId`（`null` 清空御主礼装）、`mysticCodeLevel`、`front`、`backup`、`actions`、`delegate`、`maaAdvancedStrategy`、`maaBondRotation`、`options`、`quest`、`isCritTeam`、`_source`。未知字段报错，避免拼写错误静默生效。
- `front`/`backup` 必须正好 3 项，每项是对象、`{}` 或 `null`；`mysticCodeId` 必须在 `mysticCodeLevel` 之前给出（或写在同一 spec）。
- 不给 `--template` 时从内置最小模板（空三槽 + 空动作 + `mysticCode: null`）生成。
- 给 `--template 原生JSON` 时，先深拷贝该原生文件，再用 spec 中**出现**的字段覆盖对应部分，模板里的其它字段（例如 `maaAdvancedStrategy`、`_source`、`_bbcWaveTurns`）保留。可用编辑器保存一个只含编队/策略的空模板到任意本地文件作为基准，以跟随安装版本。

## `edit`：结构化修改（patch）

patch 文件格式为 `{"ops": [...], "note": "可选说明"}`。所有操作作用于深拷贝，输入文件不会改变；任何一步失败则整个 patch 不生效，也不会写出文件。

| `op` | 参数 | 说明 |
| --- | --- | --- |
| `set_name` | `value` 字符串 | 修改队名 |
| `set_mystic_code` | `id` 非负整数或 `null`；可选 `level` 0–10 | 设置/清空御主礼装 |
| `set_slot` | `slot` 1–6；`member` 对象、`{}` 或 `null` | 1–3 前排，4–6 候补；整位替换 |
| `set_actions` | `actions` 数组 | 替换全部动作 |
| `append_actions` | `actions` 数组 | 追加到动作末尾 |
| `insert_actions` | `index` 0–len；`actions` 数组 | 在指定位置插入 |
| `replace_action` | `index`；`action` 对象 | 替换单个动作 |
| `remove_actions` | `index`；可选 `count`（默认 1） | 删除连续动作 |
| `move_action` | `from`、`to` 合法索引 | 调整动作顺序（同数组内移动） |
| `set_delegate` | `delegate` 对象或 `null` | 设置/删除 `delegate` |
| `set_top` | `key` 属于 `maaAdvancedStrategy`/`maaBondRotation`/`options`/`quest`/`isCritTeam`/`_source`/`minBuild`/`appBuild`；`value` | 设置顶层透传字段 |
| `delete_top` | `key`（同上范围） | 删除顶层字段 |

示例见 `examples/battle-edit.json`：

```powershell
py -3 -B scripts/battle_builder.py edit examples/battle.json examples/battle-edit.json --output edited-plan.json
```

## 把攻略转录成动作

1. **先固定编队**：按攻略写 1–6 号位（`front` 对应 1–3，`backup` 对应 4–6）。确定的从者写 `svtId`/助战/礼装/练度；攻略只要求“任意从者/补位”的槽位保持 `{}` 或 `null`，配合 `--fixed-only` 校验，不要编造 ID。
2. **拆分回合**：攻略的每一回合通常是一串技能后接出卡。按实际点击顺序写 `actions`；技能在前、出卡在后，用 `attack` 收尾。需要明确空过（只出普通卡）的回合写 `{"type":"attack","attacks":[]}`；完全不给回合逻辑则省略或清空 `actions`。
3. **技能编号**：攻略“1/2/3 技能”对应 `skill: 0/1/2`；当前前排 1/2/3 号位对应 `svt: 0/1/2`。单体我方目标写 `options.playerTarget`（0–2）；敌方目标写 `options.enemyTarget`（0–8，注意每排从右向左编号，和屏幕阅读顺序可能相反，转录后务必在游戏首局确认）。御主技能用 `"svt": null`。
4. **换人**：若攻略使用换人服 3 技能，写御主技能 `skill: 2` 并把换出前排/换入候补按出现顺序写入 `delegate.replaceMemberIndexes`。请核对 `mysticCodeId` 是否属于换人服集合 `ORDER_CHANGE_IDS`（当前 20/210/440，维护方式见上文换人礼装集合维护一节）。换人后的 `svt` 编号指向换人后的当前前排；跨换人的后续动作如需防止站错人，加 `actor` 绑定初始槽位与 `svtId`。
5. **宝具与普通卡**：宝具写 `isTD: true, card: -1`，普通卡写 `isTD: false` + 牌组索引 `card`（0–4）+ 实际颜色 `cardType`（1/2/3）。攻略只说“红卡/蓝卡/绿卡”但没有具体从者时，用 `anyServant: true` + `cardType`；只说“留给默认补卡”用 `isAuto: true`。同一回合最多 3 张，混排顺序就是 `attacks` 顺序。
6. **额外回合/补刀**：主回合 `attack` 上加 `maaExtraTurns`，每个额外回合单独一组 `actions`，以唯一 `attack` 结尾；不要把嵌套写进去。只有需要“本轮未换面时再打一套”时才用。
7. **退场**：只有攻略明确说明“某从者会自然退场，之后由候补递补”才写 `retire`，并给出 `actor`。宝具导致的退场标记放在下一回合开头。
8. **校验**：先 `validate --fixed-only` 或严格 `validate`，修到无错误；再看提醒（如第 2/3 回合未安排宝具、末尾技能悬空、未指定助战筛选）。`build`/`edit` 会自动校验，有错误不落盘。

## 原生 GUI 导入与首局核验

1. 用 `build`/`edit` 把方案写到新的本地 JSON 文件（不要直接写进编辑器正在使用的正式文件）。
2. 打开 MaaFgo 的编队与战斗编辑器，使用“打开/导入”选择新文件，确认进入独立草稿；在“编队配置”核对 1–6 号位从者、助战类型、礼装/追加礼装、御主礼装及等级、技能/宝具/星图要求是否与攻略一致。编辑器若提示未知从者/礼装 ID，说明所用的是虚构或过期 ID，改为本机图鉴可识别的 ID。
3. 在“回合逻辑”逐回合核对技能施术者、我方/敌方目标、换人双方、宝具与面卡顺序、额外回合和退场标记；在“检查与保存”处理红色错误与需要留意的提醒，再另存到 `config/Battle` 下自己的文件名。
4. **仅在[需要试跑](operations.md)时核验首局**（不要让工具或本脚本自动启动游戏）：进入关卡确认实际编队与助战、御主礼装和从者形态/等级正确；手动观察第 1 回合：技能释放顺序与目标、换人是否在预期时机发生、宝具与普通卡顺序是否一致、敌方目标是否点对、额外回合是否等待换面/换轮。注意未指定卡由原生策略补齐，实际发牌随机、技能冷却/封印、NP 获取都会影响结果；若不一致，回到动作层修正 `svt`/`playerTarget`/`enemyTarget`/卡片索引与颜色，而不是反复重跑。
5. 保留旧方案文件以便回滚：本工具从不覆盖输出；GUI 保存同名文件时由编辑器自身流程处理备份与哈希检查，请按编辑器提示操作。

## 边界与未覆盖项

- 不访问网络、模拟器、游戏或真实账号；测试只用合成虚构数据与 unittest。
- 不校验 `svtId`、礼装 ID、御主礼装 ID、技能图标等是否存在于当前图鉴/账号，也不校验技能是否真的可选、是否要求我方目标、技能强化形态菜单、牌组颜色与 `card` 的对应关系（这些需要目录/运行时状态）；写错 ID 可能通过结构校验但无法在游戏执行。
- 不模拟 NP、冷却、封印、改色、暴击星、伤害、敌方行动或掉落；`critical`、`random`、`threshold`、`options` 等只是保留字段。
- 不深度解释或修改 `maaAdvancedStrategy`、`maaBondRotation`、`quest`、Bond 轮换等策略字段，只做基本类型检查并原样保留。
- `actor` 只按 `initialSlot`/`svtId` 做结构一致性检查，不做图鉴同名归并；不同名的马修形态等如需精确匹配请在游戏核验。
- 额外回合中的状态推演只用于校验该分支自身；主线不假设额外回合一定发生，若有换人/退场请按编辑器预览核对后续主回合站位。
- 出现未识别字段会给出提醒并原样保留，以便兼容较新版本；若字段将来改变语义，请先用编辑器打开核对，不要盲目信任校验通过。
- 工具不负责公开分享前的脱敏；分享前请自查方案与截图，不要把账号信息、真实好友助战、真实作业数据或私人偏好放进示例或公开仓库。
