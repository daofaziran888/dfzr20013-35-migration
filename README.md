# 婚庆策划执行平台

策划师、新人、供应商三方协作完成婚礼方案的提案设计、预算审核、流程编排和现场执行调度，确保每个环节按时落地。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 婚礼方案 | `proposal` | 方案书 | 婚礼主题、场地类型、宾客规模 |
| 场地面审 | `venue` | 场地记录 | 场地名称、可用档期、容纳人数 |
| 供应商报价 | `vendor_quote` | 报价单 | 供应商名称、服务品类、单价明细 |
| 流程彩排 | `runway` | 彩排记录 | 彩排日期、参与人员、环节时长 |
| 费用管控 | `cost_control` | 支出记录 | 费用项目、预算额度、实际支出 |
| 宾客名册 | `guest_list` | 宾客信息 | 宾客姓名、关系分类、席位安排 |
| 仪式流程 | `ceremony_flow` | 流程环节 | 环节名称、预定时间、负责人选 |
| 餐饮桌次 | `catering` | 宴席方案 | 菜单套餐、桌数安排、忌口清单 |
| 布置工程 | `decoration` | 布置方案 | 设计效果、材料清单、搭建日期 |
| 礼服试穿 | `dress_fitting` | 试穿记录 | 礼服款式、尺码修改、试穿日期 |
| 妆发造型 | `makeup` | 造型方案 | 化妆师、发型设计、试妆日期 |
| 摄影录像 | `photo_video` | 拍摄计划 | 摄影师、拍摄清单、取景地点 |
| 演出节目 | `entertainment` | 节目单 | 节目类型、表演时长、演员名单 |
| 婚车调度 | `transport` | 车辆安排 | 车辆型号、司机安排、接送路线 |
| 应急预案 | `emergency` | 应急方案 | 风险场景、备选方案、联系人 |
| 排期统筹 | `rehearsal_schedule` | 时间节点 | 任务名称、开始时间、截止时间 |
| 合同管理 | `contract` | 服务合同 | 签约方、服务内容、合同金额 |
| 善后收尾 | `post_wedding` | 收尾记录 | 归还事项、结算金额、完成日期 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 存量合同整数分迁移与精度核销

本次升级把「合同管理」存量金额（数字或文本）迁移到**整数分协议** `integer-fen/v1`：
规范金额一律是整数分 `amount_fen` + ISO 币种，原始金额文本与签署凭证原样保留、可随时查档；
费用管控新增**应付精度凭单**（`payable_voucher` 模块）核验金额与币种，
把旧付款明细关联到凭单后，只在**同一合同、同一币种**内核销合法余额。

场景基线数据（`backend/app/legacy_data.py`，启动时原样归档，不写入即改写）：

| 对象 | 旧写法 | 迁移结论 |
| --- | --- | --- |
| 旧合同 K1 | `1500.50 元` + 签署凭证 `SIGN-K1-20260518-01` | 唯一解析为 150050 分 CNY，凭单 `PAY-K1-CNY-150050` 核验通过 |
| 旧合同 K2 | `1.500`（小数点/千分位歧义） | 判定 `ambiguous`，候选 150 分（小数）/150000 分（千分位），**不生成正式应付**，留经办人补证 |
| 旧收件批 `BATCH-OLD-2026-11` | `COST-OLD-K1-01`（1000.50 元，旧凭据 `OLD-CRED-K1-100050`，已付待核销）；`COST-OLD-K2-01`（1.500，尚未支付） | 从费用页恢复为「待确认」，原登记编号不变 |
| 银行流水 P07 | `500 元人民币`，在两个导入批次中重复出现 | 按流水号幂等去重，canonical 仅一笔 50000 分；K1 合法付款 = 100050 + 50000 = 150050，尾款当场全额核销；重复导入不重复扣款 |

关键不变量由代码强制：

- 歧义金额绝不自动落正式应付；补证（`/api/contract/by-code/K2/supplement`）后才生成凭单，
  且原始 `合同金额` 文本与补证记录同时保留；补证后重跑迁移不会覆盖补证结论。
- 付款台账按 `(合同编号, 币种)` 隔离；用 K2 的付款核销 K1 凭单返回 `CROSS_CONTRACT_OFFSET`，
  禁止跨合同互相垫账。
- 流水导入按 `流水号` 幂等，核销按 `(凭单号, 付款键)` 幂等，重跑/重复导入结果不变。
- 上线留存：`archive_snapshots` 表保存旧库导出包（`legacy-source-bundle-v1`）与
  迁移前模块快照（`legacy-pre-upgrade-baseline`），首次归档还会复制 sqlite 文件到
  `backend/runtime/archive/`；`GET /api/migration/archive/{id}` 可原样查看。

### 专用接口（`app/routers/migration.py`，注册在通用资源路由之前）

| 方法与路径 | 作用 |
| --- | --- |
| `POST /api/migration/archive` | 留存旧库内容与迁移前快照 |
| `GET  /api/migration/archive`、`GET /api/migration/archive/{id}` | 归档清单 / 原样归档内容 |
| `GET  /api/migration/status` | 归档、余额、最近审计事件 |
| `POST /api/migration/run` | 一键编排：归档→合同迁移→恢复收件批→P07 幂等导入→建凭单→核验→K1 核销/K2 阻断结论 |
| `POST /api/cost_control/restore-batch` | 从费用页恢复待确认旧收件批（幂等） |
| `POST /api/bank_flow/import` | 银行流水幂等导入，body `{flows:[{flow_no, amount, currency, contract_code, ...}]}` |
| `POST /api/contract/by-code/{code}/supplement` | 经办人补证歧义金额，可附带 `expense_supplements` 按原登记编号补证旧费用 |
| `POST /api/payable_voucher/verify` | 凭单核验金额精确到分、币种一致、旧明细同币种 |
| `POST /api/payable_voucher/{voucher_no}/writeoff` | 核销凭单合法余额（幂等） |
| `POST /api/reconciliation/writeoff/{contract_code}` | 按合同核销（含合同隔离与阻断结论） |
| `GET  /api/reconciliation/balances` | 合同/凭单/流水余额核对 |
| `GET  /api/reconciliation/events` | 迁移核销审计事件 |

新增两个通用资源模块（同样支持列表/详情/登记/动作与导出）：`bank_flow`（银行流水）、
`payable_voucher`（应付精度凭单）。前端在「存量迁移核对」页（`/migration`，导航可达）
以及「费用管控」「合同管理」页顶部内嵌的迁移控制台可完成全流程操作。

### 场景自检脚本

```bash
cd backend
.venv/bin/python scripts/verify_scenario.py   # 服务层 59 项不变量断言（临时库，自动清理）
# 先启动后端：./run.sh（或 .venv/bin/uvicorn app.main:app --port 8000）
.venv/bin/python scripts/verify_http.py       # HTTP 端到端 22 项断言
```

两个脚本均只使用标准库与项目已有依赖，退出码非 0 表示有不变量被破坏。
