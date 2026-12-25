# FGOBondApp 只读适配器

把 [NOBU1999/FGOBondApp](https://github.com/NOBU1999/FGOBondApp) 本地 checkout 里的
`data/pillar_frozen.db`（终章柱子战冻结快照）转换为供后续优化脚本使用的精简 JSON。

- 上游许可证：**AGPL-3.0-only**（见上游 `LICENSE` / `package.json`）。
- 核对版本：`package.json` **0.4.5**（本地核对 commit `511a2fc`，2026-12-23）。
- 快照口径：上游仓库中的 [冻结脚本](https://github.com/NOBU1999/FGOBondApp/blob/511a2fceffdb963a75ce8ddc2ff7053ed38f017d/scripts/make_pillar_snapshot.cjs)（不在本包内） 生成，按简中服口径冻结
  （从者收录编号 ≤459、礼装 ≤2509；本地快照为 448 名从者、2509 张礼装，其中牵绊礼装 34 张）。
- 本适配器是独立实现，只在运行时**只读**打开该库，不拷贝、不重分发上游代码或数据库；
  数据库及其内容的权利归上游及原权利方所有。上游更新后若表结构变化，需要重新核对本适配器。

## 用法

```text
python integrations/fgobondapp/adapter.py --repo <FGOBondApp 根目录> --owned <持有清单.json> --out <不存在的文件>
```

- `--repo`：FGOBondApp 仓库根目录，读取 `<repo>/data/pillar_frozen.db`（SQLite 只读 URI + `query_only`）。
- `--owned`：UTF-8 JSON 持有清单（允许 BOM），结构见下。
- `--out`：输出文件，**必须不存在**；先写同目录临时文件再原子落位，失败会清理临时文件。
- 成功退出码 0；任何校验失败退出码 2，向 stderr 输出中文原因，不产生输出文件。
- 仅用 Python 3.10+ 标准库，跨平台，不联网、不写上游目录。

## 输入：已核实持有清单

```json
{
  "schema": "maafgo-agent/fgobondapp-owned/v1",
  "note": "可选说明文本",
  "servants": [
    {"id": 100100, "form": "fourth", "room": 250000, "grand": true}
  ],
  "ces": [
    {"id": 9407850}
  ]
}
```

顶层只允许 `schema` / `note` / `servants` / `ces`，且 `servants`、`ces` 必须同时存在（可为空数组）。
不确定或未核实的数据请直接不要列入；适配器不会替调用方猜测，也**不会静默跳过**不合格条目，而是整单报错。

### `servants[]`（每项只允许 `id` / `form` / `room` / `grand`）

| 字段 | 必填 | 含义 |
|---|---|---|
| `id` | 是 | 从者 `svtId`（正整数或纯数字字符串），必须存在于 `pillar_servants`。每个 id 最多一次。 |
| `form` | 是 | 当前实际战斗形态：`initial` / `first` / `second` / `third` / `fourth`，或已实装灵衣 `costume_<costumeId>`。必须在该从者的阶段/灵衣特性表里有数据。 |
| `room` | 是 | **已核实的可用牵绊余量**：从当前牵绊进度到**当前开放牵绊硬上限**（如 Lv10 或已开放的 Lv15）还能获得的**总牵绊点数**，不是到下一级的点数。必须已知、非负整数。 |
| `grand` | 否 | 是否冠位（终章柱子战名单口径），布尔值，默认 `false`。 |

### `ces[]`（每项只允许 `id`）

- 只列**自有且已满破**的牵绊礼装，写入 `equipId`；每张最多一次。
- 上游快照的礼装效果已是满破口径（`[最大解放]`），因此输出直接使用库内数值。
- 非牵绊礼装、活动限定礼装、不支持的加成类型、坏触发条件、以及特性条件不匹配任何已列从者当前形态的礼装都会被明确拒绝。
- 下游 `scripts/bond_optimizer.py`（及 `schemas/box.schema.json`）最多接受 **16 张**候选礼装；`ces` 超过 16 项时适配器会整单报错（退出码 2，不产生输出文件），**不会自动截断，也不会扩大下游组合规模**。请从输入持有清单自行筛选：先移除当前队伍用不上、已被占用或对本队不生效的礼装，只保留最多 16 张后重试。

## 输出

严格为如下结构（UTF-8、无 BOM、`ensure_ascii=False`、`allow_nan=False`），按数字 id 升序：

```json
{
  "servants": [
    {
      "id": "100100",
      "name": "...",
      "cost": 16,
      "traits": ["traitA"],
      "room": 250000,
      "grand": true,
      "form": "fourth"
    }
  ],
  "ces": [
    {
      "id": "9407850",
      "name": "...",
      "cost": 12,
      "pct": 20,
      "when": [["traitA", "traitB"], ["traitC"]]
    }
  ]
}
```

- `id`：字符串（从者 `svtId` / 礼装 `equipId`）。
- `name` / `cost`：直接取冻结快照的 `pillar_servants` / `pillar_crafts` 值（例如玛修在快照中 Cost 为 0，按原值输出）。
- `traits`：`pillar_stage_traits`（或 `pillar_costume_traits`）中该形态的特性，剔除 `unknown`、去重排序，并按上游 `loadTraitTables` 口径补上自身特性 `svt:<从者id>`；不含灵衣混拼，`form` 原样回传。
- `room`：原样回传已核实的整数余量。
- `pct`：百分数（`bonus_value × 100`），整数时输出整数，`2.5%` 这类输出小数 `2.5`；只表示**自家位**效果。必须在 0 到 10000 之间且最多两位小数，否则报错（与下游 `pct` 规则一致）。
- `when`：特性礼装的触发条件，**外层 OR、内层 AND**（与上游 `trigger_traits` 一致）；通用礼装为 `[]`。

## 已核验的上游规则

1. 只读取终章柱子战冻结表 `pillar_servants` / `pillar_stage_traits` / `pillar_costume_traits` / `pillar_crafts`，缺表即报错，不回退主表。
2. 礼装只接受 `is_bond_ce = 1`、`is_event_limited = 0`、`bonus_type ∈ {trait, universal}`、`bonus_value > 0`。
3. `trait` 型：触发组必须非空、组内特性名非空且不是 `unknown`；匹配规则为“任一 OR 组内全部特性都在从者形态特性集合中”。
4. `universal` 型：触发组必须为空；`support_bonus`（如午茶 5%/15%）是助战位专属，不影响自家位 `pct`，适配器只输出自有礼装的自有效果。
5. 入库校验：每个 id 在各自列表最多出现一次；重复、未知 id、未知字段、类型错误一律报错。
6. `room` 依赖调用方核实的持有数据：上游快照不含牵绊等级阈值表，适配器**不**从等级/当前点数推算，缺省或未知即拒绝。
7. 下游约束：候选礼装最多 16 张，`pct` 必须为 0 到 10000 且最多两位小数；不满足时适配器直接拒绝，避免输出下游无法使用的 JSON。

## 局限

- 只做数据规范化，不计算队伍加成、先后排、Cost 上限、冠位第二礼装槽、满绊 25%/个人/光环/活动/玛修主线加成或最优分配。
- 不支持助战礼装、自定义礼装、非满破礼装、其他活动加成、固定值加成（`flat`）与 `support_only` 类型。
- 活动限定礼装一律拒绝：快照中的活动限定效果无法在通用场景核验，不会静默纳入。
- 快照是人为冻结的简中服口径；与当前日服/国服实际进度可能不同（例如后续新从者、新礼装、特性修订），需以上游更新后的快照和本 README 的版本说明为准。
- 灵衣形态特性直接取 `pillar_costume_traits` 对应行；若上游将来改变灵衣与本体特性的合并口径，本适配器需同步调整。
- 输出不包含账号标识或设备信息，但含私有持有情况，禁止随包分享；输入清单内容由调用方自行负责核实。

## 自测

```text
py -3 -B -m unittest discover -s tests -p test_adapter.py
```

测试仅使用临时目录中的合成 SQLite 快照和合成持有清单，不访问网络、不操作真实账号或服务。
