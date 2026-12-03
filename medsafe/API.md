# MedSafe RESTful API 文档（`/api/v1`）

MedSafe 处方智能审查台在本地 Web 模式下提供一套 RESTful 接口，用于药品与药物相互作用的
管理、查询、批量导入导出。全部实现基于 Python 标准库，无第三方 Web 框架。

- 前缀：`/api/v1`
- 数据格式：请求与响应均为 `application/json; charset=utf-8`
- 默认地址：`http://127.0.0.1:8000`
- 启动：`python main.py --web [端口]` 或 `python web/serve.py [端口]`

> 接口清单可直接从 `GET /api/v1/routes` 获取（由代码中的路由表生成，不会与实现漂移）。

---

## 一、安全模型

本服务是**本机单用户离线工具**的配套接口，不做账号鉴权，但设有来源守卫：

| 检查 | 行为 |
| --- | --- |
| `Host` 头不属于 `127.0.0.1` / `localhost` / `[::1]` | `403 origin not allowed` |
| `Origin` 头存在且主机不属于上述白名单 | `403 origin not allowed` |
| 响应头 | **不下发** `Access-Control-Allow-Origin`，防止跨站读取响应 |

未携带 `Origin` 的客户端（如 `curl`、自动化脚本）正常放行。
服务默认只绑定 `127.0.0.1`；若绑定到其他地址会打印风险警告。

**为什么不加 CORS 通配**：写接口无需预检即可被任意网页以简单请求调用，
若再允许跨站读取响应，任何用户访问的页面都能枚举并删除本地药品库。

---

## 二、统一信封与状态码

成功：

```json
{"ok": true, "...": "其余字段随接口而定"}
```

失败：

```json
{
  "ok": false,
  "error": "validation failed",
  "details": [
    {"field": "max_daily_mg", "code": "type", "message": "必须为数字"}
  ]
}
```

| 状态码 | 含义 |
| --- | --- |
| 200 | 成功（含 DELETE，正文回传被删除内容与 `cascaded_interactions`） |
| 201 | 创建成功，带 `Location` 头 |
| 400 | JSON 非法 / 字段校验失败 / 参数越界 / 主键不可变 |
| 403 | 来源不被允许 |
| 404 | 路由或资源不存在 |
| 405 | 路径存在但方法不支持，带 `Allow` 头 |
| 409 | 主键重复，或删除被引用的药品且未指定级联 |
| 413 | 请求体超过 2MB |
| 415 | `Content-Type` 存在且不是 `application/json` |
| 500 | 未预期异常 |
| 503 | 数据目录不可写，写接口已禁用 |

所有 `/api/v1` 响应均带 `X-KB-Revision` 头，表示知识库当前版本号（每次成功写入递增）。
客户端可用它判断是否需要刷新缓存。

---

## 三、数据模型

### 3.1 药品（drug）

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | **是** | 主键，`^[a-z0-9][a-z0-9_\-]{0,63}$` |
| `name` | string | **是** | 通用名，≤200 字符 |
| `aliases` | string[] | 否 | 别名，≤50 项、每项 ≤100 字符 |
| `brand_names` | string[] | 否 | 商品名 |
| `english` | string | 否 | 英文名 |
| `category` | string | 否 | 药理分类；缺失会使「重复用药」维度的同类冗余检测失效（返回 warning） |
| `class_detail` | string | 否 | 作用机制说明 |
| `indications` | string | 否 | 适应症 |
| `common_dosage` | string | 否 | 用法用量 |
| `route` | string | 否 | 给药途径 |
| `pregnancy_category` | string | 否 | 妊娠分级，推荐 A/B/C/D/X |
| `max_single_mg` | number ≥0 | 否 | 单次上限（mg） |
| `max_daily_mg` | number ≥0 | 否 | 日剂量上限（mg） |
| `pediatric` | string | 否 | 儿童用药提示 |
| `renal_adjust` | boolean | 否 | 是否需肾功能调整 |
| `hepatic_adjust` | boolean | 否 | 是否需肝功能调整 |
| `food_relation` | string | 否 | 食物关系，推荐 `any`/`after_food`/`before_food`/`with_food`/`empty`/`bedtime`/`fixed`/`sublingual` |
| `interval_hours` | number ≥0 | 否 | 给药间隔（小时） |
| `contraindications` | string | 否 | 禁忌症描述 |
| `contraindicated_conditions` | string[] | 否 | 禁忌标签，与患者合并症匹配 |
| `adverse_reactions` | string | 否 | 不良反应 |
| `precautions` | string | 否 | 注意事项 |
| `notes` | string | 否 | 备注 |
| `source` | string | 否 | 数据来源；缺失时按 `curated` 记录（返回 warning） |
| `updated` | string | 否 | `YYYY-MM-DD`，缺失时填当天 |

**严格校验的两类字段**（有实际危害，务必注意）：

- `aliases` / `brand_names` / `contraindicated_conditions` 必须是**数组**。传字符串会被拒绝——
  否则 `for alias in "阿司匹林"` 会逐字符迭代，把药名索引污染成单字 token。
- `renal_adjust` / `hepatic_adjust` 只接受 `true`/`false`/`0`/`1`。传字符串 `"false"` 会被拒绝——
  否则 `bool("false") is True` 会把「不需要调整」静默写成「需要调整」，造成语义反转。

值为 `null` 的可选字段按「未提供」处理（既有数据中 `allergy_class` 等常为 `null`）。

不允许的字段：未知字段、`collected_at` / `updated_at` / `content_hash`（由持久化层管理）。

### 3.2 相互作用（interaction）

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `type` | string | **是** | `drug-drug` / `drug-food` / `drug-disease`，接受下划线写法并归一为连字符 |
| `a` | string | **是** | 药物侧，必须是知识库中已存在的药品 id |
| `b` | string | **是** | `drug-drug` 时为另一药品 id；食物/疾病时为 1–50 字符标签（如 `乳制品/含钙食物`） |
| `severity` | string | **是** | `contra`(禁忌) / `severe`(严重) / `moderate`(中等) / `mild`(轻度) / `info`(提示) |
| `mechanism_class` | string | 否 | **作用类型**，见下表；留空表示未分类（不自动推断） |
| `mechanism` | string | **是** | 作用机制说明 |
| `recommendation` | string | **是** | 临床建议 |
| `source` | string | 否 | 数据来源 |
| `updated` | string | 否 | `YYYY-MM-DD` |

**作用类型 `mechanism_class` 枚举**

| 取值 | 中文 | 含义 |
| --- | --- | --- |
| `synergy` | 协同作用 | 药效学增强，作用叠加 |
| `antagonism` | 拮抗作用 | 药效学减弱或相互抵消 |
| `metabolism` | 代谢影响 | CYP 酶抑制/诱导等药代动力学相互作用 |
| `absorption` | 吸收影响 | 螯合、胃肠 pH、转运体影响吸收 |
| `excretion` | 排泄影响 | 肾小管分泌、电解质介导的排泄改变 |
| `toxicity_additive` | 毒性叠加 | 同类毒性相加（出血、肾毒性、肝毒性等） |
| `duplication` | 重复用药 | 同类药物冗余联用 |

> `mechanism_class` 不会由系统按机制文本自动推断——把机器猜测写成权威临床分类是不可接受的。

**相互作用主键**：`{type}__{a}__{b}`，其中 `drug-drug` 为无向对，`a`/`b` 按字母序排列。
例如 `drug-drug__aspirin__warfarin`。食物/疾病类含中文段，作为 URL 路径**必须做百分号编码**：

```bash
curl "http://127.0.0.1:8000/api/v1/interactions/drug-food__levothyroxine__%E5%A4%A7%E8%B1%86%E5%88%B6%E5%93%81"
```

---

## 四、接口清单

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/v1/health` | 健康检查：版本、revision、KB/DB 计数、运行时长 |
| GET | `/api/v1/routes` | 列出全部路由（防文档漂移） |
| GET | `/api/v1/meta` | 枚举字典（作用类型 / 严重度 / 实体类型） |
| GET | `/api/v1/drugs` | 药品列表（关键字 / 分类 / 分页） |
| POST | `/api/v1/drugs` | 创建药品 |
| GET | `/api/v1/drugs/{drug_id}` | 药品详情（可含关联相互作用） |
| PUT | `/api/v1/drugs/{drug_id}` | 更新药品（未提供字段沿用当前值） |
| DELETE | `/api/v1/drugs/{drug_id}` | 删除药品（可选级联） |
| GET | `/api/v1/interactions` | 相互作用列表（多条件过滤） |
| POST | `/api/v1/interactions` | 创建相互作用 |
| GET | `/api/v1/interactions/query` | **多药物组合查询**（GET） |
| POST | `/api/v1/interactions/query` | 多药物组合查询（POST，适合长列表） |
| GET | `/api/v1/interactions/{interaction_id}` | 相互作用详情 |
| PUT | `/api/v1/interactions/{interaction_id}` | 更新相互作用 |
| DELETE | `/api/v1/interactions/{interaction_id}` | 删除相互作用 |
| GET | `/api/v1/categories` | 药理分类筛选与计数 |
| POST | `/api/v1/review/export` | 按 json / csv / markdown 导出审查结果 |
| GET | `/api/v1/export` | 批量导出知识库（json / ndjson） |
| POST | `/api/v1/import` | 批量导入（默认 dry_run） |
| GET | `/api/v1/stats` | 知识库与数据库统计 |
| POST | `/api/v1/admin/reload` | 强制从磁盘重载知识库 |
| POST | `/api/v1/admin/resync` | 以 JSON 为准全量镜像到 SQLite |

---

## 五、接口详情

### 5.1 药品 CRUD

**列表** `GET /api/v1/drugs?q=&category=&limit=50&offset=0&sort=name`

`limit` 取值 1–200，`offset` ≥0，越界返回 400。
`q` 会匹配通用名、英文名、别名、商品名与药理分类。

```json
{
  "ok": true,
  "revision": 3,
  "total": 96,
  "limit": 50,
  "offset": 0,
  "items": [ {"id": "aspirin", "name": "阿司匹林", "...": "..."} ]
}
```

**创建** `POST /api/v1/drugs`

```bash
curl -X POST http://127.0.0.1:8000/api/v1/drugs \
  -H "Content-Type: application/json" \
  -d '{"id":"test_drug","name":"测试药","category":"测试类","aliases":["测试别名"],
       "source":"测试","renal_adjust":false}'
```

成功返回 `201` 与 `Location: /api/v1/drugs/test_drug`：

```json
{"ok": true, "action": "created", "drug": {"...": "..."},
 "warnings": ["缺少 source，将按「curated」记录来源"],
 "db": {"drugs": [{"id": "test_drug", "action": "inserted"}], "interactions": []},
 "revision": 4}
```

`id` 已存在 → `409`。

**详情** `GET /api/v1/drugs/{drug_id}?embed=interactions|none`
返回药品记录与所有引用它的相互作用（两侧命中，且含药物-食物/疾病规则）。

**更新** `PUT /api/v1/drugs/{drug_id}`
语义为「替换，未提供的字段沿用当前值」——全量替换会把 `indications`、`contraindications`
等已核准字段清空，对医疗知识库而言是危险的数据丢失。响应含 `changed` 字段列出实际变化项。
路径 id 与请求体 `id` 不一致 → `400`（主键不可变，改名请 DELETE 后重新 POST）。

**删除** `DELETE /api/v1/drugs/{drug_id}?cascade=0|1`
默认若仍有相互作用引用该药则返回 `409` 并列出引用 id：

```json
{"ok": false, "error": "药品仍被相互作用引用",
 "details": [{"field": "drug_id", "code": "referenced",
   "interactions": ["drug-drug__fluoxetine__warfarin"],
   "hint": "如需同时删除上述 1 条规则，请加 ?cascade=1"}]}
```

加 `cascade=1` 则同时删除这些规则，并在 `cascaded_interactions` 中回传。
**默认阻断而非静默级联**：删掉一个仍被引用的药会让审查结果静默变化。

### 5.2 相互作用管理与过滤

`GET /api/v1/interactions?type=&severity=&mechanism_class=&drug_id=&limit=&offset=`

- `mechanism_class=unclassified` 可筛出未填作用类型的规则；
- `drug_id` 命中药物侧（药物-药物看两侧，食物/疾病看药物侧）。

`POST` / `PUT` / `DELETE` 语义与药品一致。**`type`/`a`/`b` 决定主键，不可修改**，
尝试修改返回 `400`；更改请 DELETE 后重新 POST。

### 5.3 多药物组合查询

`GET /api/v1/interactions/query?drugs=aspirin,warfarin,辛伐他汀&include=drug-drug&min_severity=`

| 参数 | 说明 |
| --- | --- |
| `drugs` | 逗号分隔。可混用药品 id、中文名、别名、英文名、商品名；**必须提供** |
| `include` | 逗号分隔，默认 `drug-drug`；可选 `drug-food`、`drug-disease` |
| `min_severity` | 只返回不低于该等级的规则 |

限制：一次最多 20 种药品（超出返回 400），否则两两组合数失去意义。

```bash
curl "http://127.0.0.1:8000/api/v1/interactions/query?drugs=aspirin,warfarin,辛伐他汀"
```

```json
{
  "ok": true, "revision": 3,
  "resolved": [
    {"input": "aspirin", "id": "aspirin", "name": "阿司匹林", "matched_by": "id"},
    {"input": "辛伐他汀", "id": "simvastatin", "name": "辛伐他汀", "matched_by": "name_or_alias"}
  ],
  "unresolved": [{"input": "不存在的药", "reason": "not_found"}],
  "pairs": [
    {"a": "aspirin", "a_name": "阿司匹林", "b": "warfarin", "b_name": "华法林",
     "type": "drug-drug", "severity": "severe",
     "mechanism_class": "toxicity_additive", "mechanism": "...", "recommendation": "...",
     "interaction_id": "drug-drug__aspirin__warfarin"}
  ],
  "count": 1, "max_severity": "severe", "warnings": []
}
```

关键行为：**未识别药名不会让请求失败**，而是归入 `unresolved`。
审查工具不应因为一个错别字就拒绝服务；调用方应把 `unresolved` 提示给用户复核。
`pairs` 按严重度降序排列。

### 5.4 分类筛选

`GET /api/v1/categories?with_drugs=0|1`

```json
{"ok": true, "total": 66,
 "items": [{"category": "抗菌药 / 头孢菌素类", "count": 5,
            "drugs": ["cefixime", "ceftriaxone", "..."]}]}
```

`items` 按条数降序；`drugs` 仅当 `with_drugs=1` 时返回。

### 5.5 批量导出

`GET /api/v1/export?scope=effective|user&format=json|ndjson`

- `scope=effective`（默认）：全部药品 + **经「取更严」去重后的生效规则**；
- `scope=user`：仅返回本机覆盖层（`user_kb.json`）的内容。

响应带 `Content-Disposition: attachment`。`ndjson` 每行一条，含 `kind` 字段区分类型：

```json
{"kind": "drug", "id": "aspirin", "name": "阿司匹林", "...": "..."}
{"kind": "interaction", "type": "drug-drug", "a": "aspirin", "b": "warfarin", "...": "..."}
```

### 5.6 批量导入

`POST /api/v1/import`

```json
{
  "dry_run": true,
  "mode": "merge",
  "drugs": [ {"id": "...", "name": "..."} ],
  "interactions": [ {"type": "drug-drug", "a": "...", "b": "...", "severity": "severe",
                     "mechanism": "...", "recommendation": "..."} ]
}
```

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `dry_run` | `true` | **默认只校验不落盘**，返回逐条分类结果与错误明细 |
| `mode` | `merge` | `merge`：增量合并；`replace_overlay`：先清空覆盖层再写入 |

```json
{
  "ok": true, "dry_run": true, "applied": false, "mode": "merge",
  "summary": {
    "drugs": {"create": 20, "update": 0, "unchanged": 76, "error": 1},
    "interactions": {"create": 113, "update": 0, "unchanged": 160, "error": 0}
  },
  "errors": [{"kind": "drug", "index": 5,
              "errors": [{"field": "id", "code": "format", "message": "..."}]}]
}
```

要点：

- **默认 dry_run**：批量写操作的默认行为应当是「先看结果」。
- **幂等**：`merge` 模式下内容无变化的记录不落盘。「导出 → 导入」第二次执行时
  全部为 `unchanged`，不产生任何写入。
- **单条错误不致命**：非法记录进入 `errors`，其余记录照常处理。
- **同批次自洽**：可在同一请求里既新增药品、又新增引用这些药品的相互作用。
- **整批一次提交**：真正落盘时一次锁、一次 JSON 原子替换、一次知识库重建，
  而非逐条提交——这是批量场景高吞吐的关键路径。
- 不接受 `multipart/form-data`（Python 3.13 已移除 `cgi` 模块），请发送 JSON。

### 5.7 审查结果导出

`POST /api/v1/review/export?format=json|csv|markdown`

请求体与 `POST /api/review` 相同（`patient` + `rx`），把审查结果导出为三种格式之一：

| format | Content-Type | 用途 |
| --- | --- | --- |
| `json`（默认） | `application/json` | 机器可读；含患者个体化参数、最高风险等级、汇总、逐条发现与患者总结表 `summary_notes`（含合并明细 `items`） |
| `csv` | `text/csv` | 用电子表格汇总统计；表头为 `severity,category,title,detail,recommendation,drugs` |
| `markdown` | `text/markdown` | 便于粘贴进病历或随访记录 |

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/review/export?format=csv" \
  -H "Content-Type: application/json" \
  -d '{"patient":{"name":"示例","age":"72","renal":"中度不全"},
       "rx":"阿司匹林 100 1\n华法林 5 1"}' -o review.csv
```

`csv` 与 `markdown` 响应带 `Content-Disposition: attachment`。
导出的患者段包含肝/肾功能、妊娠状态与合并症——这些正是剂量调整与禁忌判定的依据。

`format` 取值非法 → `400`。

### 5.8 统计

`GET /api/v1/stats`

```json
{
  "ok": true, "revision": 3,
  "kb": {"drugs": 96, "interactions": 273, "raw_interactions": 284,
         "by_mechanism_class": {"metabolism": 39, "synergy": 17, "antagonism": 6,
                                "absorption": 7, "excretion": 8,
                                "toxicity_additive": 25, "duplication": 11,
                                "unclassified": 160}},
  "db": {"available": true, "drugs": 96, "interactions": 273,
         "by_mechanism_class": {"...": "..."}},
  "data_dir": "...", "layers": ["extra_drugs.json", "extra_interactions.json", "user_kb.json"],
  "writable": true, "overrides": 0,
  "deleted": {"drugs": 0, "interactions": 0}
}
```

`raw_interactions` 为合并后的原始规则数；`interactions` 为「取更严」去重后实际参与审查的条数。

### 5.9 管理接口

- `POST /api/v1/admin/reload`：**强制重读全部层文件**，用于拾取外部手工修改的 JSON。
- `POST /api/v1/admin/resync`：以 JSON 主本为准全量镜像到 SQLite，并删除 JSON 中已不存在的
  数据库行（返回 `removed` 列表）。

---

## 六、数据写入与一致性

```
REST 请求
   ↓
① 校验（core/schema.py）——形状、类型、枚举、引用的药品必须存在
   ↓
② 写入覆盖层 data/user_kb.json（临时文件 + os.replace 原子替换）
   ↓
③ 热重载：整体替换内存知识库快照（新数据立刻参与审查）
   ↓
④ 镜像到 SQLite（内容哈希去重 + audit_log 审计）
```

- **JSON 是唯一主本**：`drugs.json` / `interactions.json` 为基础库，
  `extra_*.json` 为采集扩充层，`user_kb.json` 为本机经 API 维护的覆盖层。
  三者的合并顺序固定，覆盖层最后。
- **「取更严」去重不可回退**：同一药对出现多条规则时保留最严重的一条。
  基础库与扩充库存在 11 对碰撞（例如地尔硫䓬+辛伐他汀基础库为「严重」、
  扩充库为「中等」），若改成「后者覆盖」会造成审查漏报。
  经 API 修改既有规则必须走 `PUT`（显式覆盖），`POST` 对已存在的药对返回 409。
- **删除采用墓碑**：药品与相互作用的删除记录在 `deleted_drugs` / `deleted_interactions` 中，
  否则基础库中的记录会在下次加载时「复活」。被删除的覆盖层记录仍保留在文件中以便审计，
  但会被墓碑遮蔽；**用同一 id 再次 `POST` 会撤销墓碑并重建该记录**（否则该 id 将永久不可用）。
- **并发模型**：写入由单把可重入锁串行化；读取无需加锁——请求取一次知识库快照后
  整段使用，因此不存在「药名用旧版匹配、规则用新版审查」的半更新状态。
- **落盘范围**：仅 `data/user_kb.json`（主本）与 `medsafe.db`（镜像）。
  患者与处方数据在任何情况下都不落盘、不出本机。
- **可写性**：启动时检测数据目录可写性，不可写时写接口返回 `503`，
  读接口照常工作（Python onefile 打包下数据目录可能不可写）。

---

## 七、性能实测

基准脚本：`tests/test_bench.py`（默认跳过，需显式开启）

```bash
cd medsafe
$env:MEDSAFE_RUN_BENCH="1"; python -m unittest tests.test_bench -v
```

测试方法：预热 50 次请求、固定并发度、报告分位数（不用均值）、
QPS 按「固定窗口内完成请求数 ÷ 窗口秒数」计算。

实测环境：Windows 11 / Python 3.13.2 / 本机回环。下表为单次实测样本，数值随机器负载波动。

| 场景 | 并发 | QPS | p50 | p95 | p99 | max |
| --- | --- | --- | --- | --- | --- | --- |
| 读混合负载（列表 / 多药组合 / `/api/kb?mode=all` / 统计） | 8 | **1250** | 2.4ms | 37.7ms | 72.6ms | 196.7ms |
| 处方审查 `POST /api/review` | 8 | **1748** | 4.5ms | 6.8ms | 7.9ms | 18.1ms |
| 单条写入 `POST /api/v1/drugs` | 4 | **106** | 37.2ms | 47.9ms | 50.0ms | 56.7ms |

结论：读与审查路径远超「响应 <300ms、并发 >100 QPS」的要求（余量约 12–17 倍）。

**关于写吞吐的说明**：单条写入被单写者锁串行化（这是保证 JSON 主本与内存快照一致的
必要代价），吞吐上限约 110 写/秒、p95 约 47ms。批量场景请使用
`POST /api/v1/import`——一次锁、一次落盘、一次重载，实测约 **2.8ms/条**
（100 条约 0.28s，等效约 350 条/秒），比逐条 POST 快一个数量级。

已实施的两项写路径优化（均由剖析定位、实测确认）：

| 优化 | 效果 |
| --- | --- |
| 热重载只重读会变的覆盖层，基础层走缓存 | `reload()` 2.42ms → 0.79ms |
| 复用受锁保护的 SQLite 镜像连接，不再每次开库 | 省去约 1.4ms/次 |

写路径耗时构成（单条）：原子写（含 `fsync`）约 3.0ms、SQLite upsert 约 1.2ms、
热重载约 0.8ms、校验与序列化约 1.5ms。`fsync` 是抖动主要来源。

---

## 八、兼容性说明（旧接口保持不变）

以下「1.0 时代」接口仍按原样提供，行为与字段未变，前端 `web/index.html` 不受影响：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/`、`/index.html` | 前端页面 |
| GET | `/api/kb?mode=name\|category\|severity\|all&q=` | 知识库卡片检索 |
| GET | `/api/stats` | 六个计数字段（键名不变） |
| POST | `/api/review` | 五维审查 |
| POST | `/api/report` | 返回可打印 HTML 报告 |

三处**纯加法**改动（不破坏既有客户端）：

- `/api/kb` 响应新增 `revision` 字段；
- 相互作用卡片新增 `mechanism_class` 与 `mechanism_class_label` 字段；
- `POST /api/review` 响应新增 `summary_notes`（患者用药总结表：同类注意事项已合并，
  每项含 `key / group / text / severity / drugs / sources / count / items`）。

旧路径的 404 仍返回 `{"error": "not found"}`（**无** `ok` 字段），保持 1.0 兼容行为；
`/api/v1` 一律使用第二节的完整信封。

---

## 九、测试

```bash
cd medsafe
python -m unittest discover -s tests -t . -v
```

| 文件 | 用例数 | 覆盖内容 |
| --- | --- | --- |
| `test_schema.py` | 26 | 字段校验、两个数据污染陷阱、枚举、分页参数 |
| `test_data_loader.py` | 16 | 分层加载、覆盖与墓碑、**「取更严」去重回归守卫** |
| `test_db_layer.py` | 16 | 旧库缺列迁移、哈希与主键规范化、删除与审计、孤儿检测 |
| `test_store.py` | 33 | 写穿全流程、冲突语义、导入幂等、删除墓碑与重建、并发写与快照一致性 |
| `test_api_crud.py` | 26 | CRUD 生命周期、状态码语义、来源守卫 |
| `test_api_query.py` | 26 | 多药组合、分类、导入导出、统计 |
| `test_legacy_compat.py` | 16 | 旧接口回归守卫、CLI 自检入口、HTTP/1.1 连接复用 |
| `test_modules_wiring.py` | 25 | 多格式导出、审查前参数校验、严重度常量单一取值来源 |
| `test_summary.py` | 11 | 患者总结表：规则归并、严重度取最高、来源双通道、合并明细可追溯 |
| `test_bench.py` | 3 | 性能基准（默认跳过） |

共 **198 项**（195 项功能测试 + 3 项性能基准）。执行 `unittest discover` 默认跳过基准，
汇总行显示 `Ran 195 tests`（两个基准测试类在 `setUpClass` 阶段整体跳过）。

测试全部在临时工作区进行，**不会触碰真实的 `data/` 与 `medsafe.db`**。

---

## 十、文档一致性维护

本仓库不附带文档核对脚本：早期 `.shots/` 目录下的 `audit.py`、`demo_e2e.py`、
`test_frontend_refresh.py`、`seed_user_kb.py`、`etl_db.py`、`make_shots.py`
已随软著申请流程一并移除，不再可用。

改动代码或知识库后，用下面几条命令即可核对本文档的数字口径：

```bash
cd medsafe
python -m unittest discover -s tests -t .      # 测试数量与结果（应为 Ran 195 tests）
```

```bash
curl "http://127.0.0.1:8000/api/v1/stats"      # 药品 / 相互作用计数（96 / 273）
curl "http://127.0.0.1:8000/api/v1/routes"     # 实际路由清单，与第四节逐条比对
```

> 免责声明：本软件仅供用药安全辅助参考，不能替代执业医师/药师的专业判断。