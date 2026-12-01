# 考古发掘资料管理系统

考古学家、发掘技师和文物修复师共同管理考古发掘探方，记录出土遗物遗存，鉴定修复后按发掘规程编制报告归档。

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
| 遗址登记 | `site_register` | 遗址档案 | 遗址编号、遗址名称、所属年代 |
| 探方布设 | `trench_layout` | 探方档案 | 探方编号、所属遗址、边长尺寸 |
| 地层记录 | `stratum_record` | 地层档案 | 所属探方、层位编号、土层描述 |
| 遗物登记 | `artifact_register` | 遗物档案 | 遗物编号、出土地点、出土层位 |
| 遗迹记录 | `feature_record` | 遗迹档案 | 遗迹编号、所属探方、遗迹类型 |
| 摄影记录 | `photography_log` | 照片档案 | 拍摄对象、拍摄类型、拍摄角度 |
| 绘图档案 | `drawing_archive` | 绘图记录 | 绘图编号、绘图对象、绘图类型 |
| 土样采集 | `soil_sample_tag` | 土样档案 | 样品编号、取样探方、取样层位 |
| 测年鉴定 | `dating_test` | 测年记录 | 送检样品、测年方法、测年结果 |
| 文物修复 | `restoration_record` | 修复档案 | 修复对象、病害类型、修复方法 |
| 保存环境 | `conservation_env` | 环境记录 | 保存空间、温度读数、湿度读数 |
| 陶器类型学 | `ceramic_typology` | 类型记录 | 器物编号、器型类型、纹饰描述 |
| 发掘日志 | `daily_journal` | 日志档案 | 发掘日期、所属探方、工作内容 |
| 测绘记录 | `survey_mapping` | 测绘数据 | 测绘对象、测绘方法、控制点数量 |
| 田野报告 | `field_report` | 报告档案 | 报告编号、所属遗址、报告章节 |
| 学术论文 | `academic_paper` | 论文档案 | 论文标题、研究遗址、作者团队 |
| 合作团队 | `cooperation_team` | 团队档案 | 团队名称、所属机构、参与人员 |
| 公众传播 | `public_outreach` | 传播资料 | 资料名称、传播主题、目标受众 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 遗物入库交接与领取

`artifact_register` 的「入库归档」已扩展为可携带交接批号与实际柜位，旧调用
（只发 `action` 和记录 id）仍然可用并返回兼容回执；迁移不会给历史记录补柜位。
交接台账存在内部表 `artifact_custody`（不在 18 个业务模块中），与业务记录同事务提交。

动作请求允许的扩展字段（中英文别名均可，空串视为未提供）：

| 概念 | 字段 |
| --- | --- |
| 交接批号 | `batch` / `batch_no` / `交接批号` |
| 申报或实际柜位 | `cabinet` / `cabinet_slot` / `柜位` / `实际柜位` |
| 接收/领取凭据 | `credential` / `receipt_no` / `凭据编号` |
| 操作人 | `operator` / `claimant` / `领取人` / `修复师` |
| 幂等请求号 | `request_id` |
| 来源终端 | `source` / `terminal` |

```text
POST /api/artifact_register/{id}/actions   {"action": "入库归档", "batch": "HB-1", "cabinet": "K12"}
POST /api/artifact_register/{id}/actions   {"action": "仓库接收", "batch": "HB-1", "cabinet": "K12", "credential": "RC-1"}
POST /api/artifact_register/{id}/actions   {"action": "领取签出", "credential": "K12", "operator": "李修复"}
POST /api/artifact_register/{id}/receipt   同上，可省略 action（也可用 /api/artifact_register/receipt 按批号提交）
POST /api/artifact_register/{id}/claim     同上，可省略 action（也可用 /api/artifact_register/claim 按批号提交）
GET  /api/artifact_register/custody?batch=HB-1   交接台账与柜位占用回查
```

状态与柜位规则：

- `待接收` 阶段的柜位只是客户端申报的预留，不写实际柜位，也不算已占用；
- 仓管「仓库接收」提交凭据后，实际柜位与保管人生效，此时才占用柜位；
- 同一件遗物的旧回执与手持终端交接会合并到一条台账，重送同批不会多占柜位；
- 领取（或修复开工）只认仓管签收的交接批/凭据/实际柜位，未签收时返回可续办依据；
- 领取后柜位释放，实际保管人与柜位可在领取结果和修复档案中追认。

`restoration_record` 的「开始修复」会核对上述凭据：交接未确认时不改状态并返回
`can_resume` 与 `next_action`，确认后按同一批号/凭据重试即可开工。

