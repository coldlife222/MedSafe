# MedSafe 处方智能审查台 V1.0

离线、患者个体化的**处方多维度智能审查**软件（Python，零联网依赖）。

## 环境说明

- 主程序仅依赖 Python 标准库，可直接源码运行。
- 桌面界面需要当前 Python 环境带有 `tkinter`；若缺失，程序会提示改用 Web 模式，不会闪退。
- 当前管理版 Python 3.13.12 未集成 tkinter，因此**推荐直接使用 Web 模式**：`python main.py --web`。
- 重新打包 `MedSafe.exe` 需要完整 Python（含 tkinter）+ PyInstaller；如不需要 exe，可忽略打包配置。
- 单文件 exe 可直接发给别人：首次运行会把内置知识库释放到 exe 同目录的 `data/`
  （只补缺失文件，不覆盖已有的 `user_kb.json`），并把知识库镜像进同目录 `medsafe.db`，
  因此首次启动略慢（约 3–5 秒）；请放在**可写目录**（不要放 `Program Files`），
  目录不可写时会退回只读模式，审查与检索可用、写接口不可用。

## 功能
对录入的处方结合患者个体化参数，自动完成五个维度审查：
1. 药物相互作用（禁忌/严重/中等/轻度）
2. 剂量超限（单次/日剂量超出成人上限）
3. 禁忌·过敏·妊娠·肝肾功能·合并症
4. 重复用药（同药重复 / 同类冗余）
5. 给药时机冲突（空腹 vs 随餐错峰）

输出分级警示、机制说明、处置建议与可打印的个体化用药时间安排报告。

### 患者用药总结表（合并同类注意事项）
在五维审查之上，`core/summary.py` 会把重复的注意事项**合并同类项**，生成一张
可直接发给患者的总结表：

- 同一种提示只出现一次：甲硝唑与头孢克肟都要求「禁酒」，表中只有一行，涉及药品并列显示；
- 来源双通道：药品说明书的禁忌/注意事项/不良反应条文 + 五维审查产生的个体化发现；
- 同一类提示严重度取最高、涉及药品取并集，并记录由几条原始提示合并而来；
- **可追溯**：Web 界面点击任意一行即可展开，查看该条提示由哪些原始条文合并而成
  （涉及药品 / 来源维度 / 原始条文），接口 `summary_notes[].items` 同步提供该明细；
- 与患者人群无关的提示自动过滤（如非妊娠患者不展示妊娠警示）；
- 规则未覆盖的临床处置意见统一改写为「请与医师或药师确认：…」，避免患者误解。

输出位置：Web「审查结果」页顶部卡片、桌面版「审查结果」页总结卡（可点击展开合并明细）、
可打印 HTML 报告第三节、`POST /api/review` 的 `summary_notes` 字段，以及 JSON/Markdown 导出。

## 运行
- 环境：Python 3.8+（仅标准库，无需联网、无需 pip install）
- Web 界面（推荐，浏览器访问）：`python main.py --web [端口]`（默认 8000），启动后访问 http://localhost:8000
- 桌面界面（需 tkinter）：`python main.py`
- 一键启动 Web：`start_web.bat`（自动检测可用 Python：系统 `python` → `py` 启动器 → 内置解释器，不依赖 exe）。
  本机系统 Python 已失效（`py` 指向已删除的 `D:\AppDownloads\python.exe`）时会自动回退到内置解释器；
  若仍无法启动，可直接双击 `dist\MedSafe.exe`（免 Python、独立运行）。
- 自检（不打开界面，仅输出环境与知识库状态）：`python main.py --selftest`

## Web 模式说明
`web/serve.py` 用标准库 `http.server` 起一个本地服务，把五维引擎 + 知识库(JSON) + 数据库(SQLite) 全部接到浏览器：
- `GET  /` 前端页面（5 个板块：患者档案 / 处方录入 / 审查结果 / 报告导出 / 知识库检索）
- `POST /api/review` 提交患者+处方，返回五维审查结果（JSON）
- `POST /api/report` 返回可打印 HTML 报告
- `GET  /api/kb?mode=name|category|severity&q=` 知识库检索
- `GET  /api/stats` 知识库与数据库计数
前端 `web/index.html` 通过 `fetch` 调用上述接口，所有板块均使用真实数据与逻辑。

## RESTful API（`/api/v1`）
`web/api.py` 提供药品与相互作用的完整管理能力，遵循 RESTful 规范、JSON 交换、
统一错误信封，**接口文档见 [API.md](API.md)**（运行中可访问 `GET /api/v1/routes` 获取实时清单）。

- 元信息：`GET /api/v1/health`（版本与计数）、`GET /api/v1/routes`（实时路由清单）、
  `GET /api/v1/meta`（作用类型 / 严重度 / 实体类型枚举）
- 药品 CRUD：`GET|POST /api/v1/drugs`、`GET|PUT|DELETE /api/v1/drugs/{id}`
- 相互作用 CRUD 与过滤：`/api/v1/interactions`（支持按类型 / 严重度 / 作用类型 / 药品过滤）
- 多药物组合查询：`GET|POST /api/v1/interactions/query?drugs=a,b,c`（未识别药名进 `unresolved`，不整体失败）
- 分类筛选：`GET /api/v1/categories`
- 审查结果导出：`POST /api/v1/review/export?format=json|csv|markdown`
- 批量导入导出：`GET /api/v1/export`（json / ndjson）、`POST /api/v1/import`（默认 dry_run）
- 统计与管理：`GET /api/v1/stats`、`POST /api/v1/admin/reload|resync`

数据写入遵循「JSON 为主本 + SQLite 镜像 + 内存快照热重载」：写入后新药品立刻参与审查。
服务仅绑定本机回环地址，并对非本机 `Host`/`Origin` 返回 403（本机接口无鉴权，
需防跨站调用）；不下发 CORS 通配头。

## 目录
- `data/`：本地知识库（`drugs.json` 基础药品、`interactions.json` 基础规则、
  `extra_*.json` 采集扩充层、`user_kb.json` 本机经 API 维护的覆盖层与删除墓碑）
- `core/`：数据模型、知识库加载、审查引擎、五维检查、字段校验（`schema.py`）、患者总结表（`summary.py`）、报告渲染、日志/配置/诊断等支撑模块
- `store.py`：知识库写穿编排（JSON 原子写 + SQLite 镜像 + 热重载 + 单写者锁）
- `ui/app.py`：单窗口可滚动桌面界面（患者档案 / 处方录入 / 审查结果 / 报告导出 / 知识库检索 五个板块，统一滚动）
- `web/`：零依赖 Web 服务（`serve.py` 服务与旧接口、`api.py` REST 层、`index.html` 前端）
- `tests/`：195 项功能测试 + 3 项性能基准，共 198 项（标准库 `unittest`，10 个测试模块，基准默认跳过）
- 源码共 4888 行（23 个文件，不含 web/ 与 tests/）；含 web/ 共 5834 行（25 个文件）；
  含 tests/ 共 8399 行（37 个 .py 文件）

## 知识库规模
- 药品 96 种；相互作用规则合并后 284 条，经「取更严」去重后实际参与审查 273 条
- 相互作用按作用类型分类：代谢影响 39、毒性叠加 25、协同 17、重复用药 11、
  排泄影响 8、吸收影响 7、拮抗 6（另有 160 条基础规则未标注作用类型）

## 测试
```bash
cd medsafe
python -m unittest discover -s tests -t . -v      # 195 项功能测试（另 3 项基准默认跳过）
$env:MEDSAFE_RUN_BENCH="1"; python -m unittest tests.test_bench -v   # 性能基准
```
实测（单次样本，随机器负载波动）：读接口 1250 QPS（p95 38ms）、处方审查 1748 QPS（p95 7ms）、
单条写入 106 QPS（p95 48ms），均满足「响应 <300ms、并发 >100 QPS」。批量导入约 2.8ms/条。

## 软著材料
软著申请材料（源程序代码、软件设计说明书、用户操作手册、开发人员证明、
登记申请信息采集表样例、申请指南）**已不再随本仓库维护**。

2026 年 11 月起，`ruanzhu/` 材料目录、生成脚本 `gen_ruanzhu.py` 及其隔离依赖目录 `.pylibs/`
已全部移除，仓库只保留可运行软件本体（源码、知识库、`MedSafe.exe`、`medsafe.db`）。
若日后需要重新提交软著，需自行重建生成脚本，并重新安装 `python-docx`、`Pillow` 到隔离目录。

> 免责声明：本软件仅供用药安全辅助参考，不能替代执业医师/药师的专业判断。
