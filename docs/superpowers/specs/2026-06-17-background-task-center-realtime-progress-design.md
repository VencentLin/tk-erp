# 后台任务中心与实时进度设计

## 背景

当前项目已经把产品生成、TikTok 导出、TikTok 图片变体刷新逐步迁移到 Celery。现有进度展示分散在不同页面：

- 产品生成进度显示在产品库顶部，主要读取 `src/reports/*_jobs/*.json`。
- TikTok 导出记录页使用整页 `meta refresh`。
- TikTok 图片变体刷新进度显示在上架配置列表中，也需要刷新页面才能看到变化。

这些方式可以看到结果，但体验不够实时，也不利于后续统一排查 Celery 任务。

## 目标

新增一个独立的“后台任务”页面，放在左侧菜单“产品库”下方，用来统一查看后台任务状态。前端使用轻量轮询 JSON 接口局部更新页面，不再依赖整页刷新。

首期目标：

1. 建立通用后台任务模型，记录业务进度，而不是只依赖 Celery result 表。
2. 产品生成相关 Celery 任务接入后台任务模型。
3. 后台任务列表页和详情页支持实时刷新进度。
4. TikTok 导出任务和图片变体刷新逐步接入同一个展示体系。
5. 保留现有导出下载入口和产品库入口，避免一次性改动过大。

## 非目标

- 首期不引入 WebSocket、Django Channels 或 SSE。
- 首期不删除现有产品生成 JSON 进度文件，继续保留兼容停止、恢复、历史进度读取。
- 首期不重写 Celery 执行逻辑，只增加任务记录和进度上报层。

## 数据模型

新增模型命名为 `BackgroundTask`，首期放在 `apps.dashboard`，减少应用拆分成本。

字段：

- `task_type`：任务类型，例如 `product_generation`、`pod_generation`、`text_backfill`、`tiktok_export`、`tiktok_variant_refresh`。
- `status`：`pending`、`running`、`done`、`failed`、`stopped`。
- `title`：用户可读任务名，例如 `POD 生成 30 个产品`。
- `total`：总任务数。
- `completed`：已完成数量。
- `failed_count`：失败数量。
- `current_step`：当前步骤文案。
- `celery_task_id`：Celery task id，可为空。
- `metadata`：JSON，存放关联产品 ids、job file、导出 job id、profile id 等业务信息。
- `result_url`：完成后的查看或下载链接，可为空。
- `error_message`：失败原因。
- `created_by`：创建人，可为空。
- `created_at`、`updated_at`、`completed_at`。

派生属性：

- `percent`：按 `(completed + failed_count) / total` 计算。
- `active`：状态为 `pending` 或 `running`。
- `status_label` 和 `status_badge_class`：用于中文页面展示。

## 进度上报

新增一组小工具函数，避免各任务直接散写模型字段：

- `create_background_task(...)`
- `mark_task_running(task, current_step='')`
- `update_task_progress(task, completed=None, failed_count=None, current_step='')`
- `mark_task_done(task, result_url='')`
- `mark_task_failed(task, error_message)`
- `mark_task_stopped(task)`

产品生成批量任务：

- 创建产品生成请求时先创建 `BackgroundTask`，总数为 job 数量。
- `BackgroundTask.id` 作为 `background_task_id` 参数传入 Celery，并写入 job metadata 方便恢复和排查。
- `_run_deferred_generation_batch` 和 `_run_deferred_pod_generation_batch` 每完成一条后更新进度。
- 单个重新生成、全部生成也创建任务记录，按产品数更新。

TikTok 导出任务：

- 继续保留 `TikTokExportJob` 作为导出业务记录。
- 创建导出时同步创建 `BackgroundTask`，metadata 记录 `tiktok_export_job_id`。
- 导出完成后 `result_url` 指向下载地址。

TikTok 图片变体刷新：

- 首期继续保留现有 `TikTokImageVariantSet.metadata.progress`。
- 接入任务中心时创建 `BackgroundTask`，metadata 记录 profile id 和 variant id。
- 每完成一个字段后同步更新 `BackgroundTask`。

## 页面与接口

新增页面：

- `/tasks/`：后台任务列表页。
- `/tasks/<id>/`：后台任务详情页。

新增 JSON 接口：

- `/tasks/status/`：返回最近任务列表和统计信息。
- `/tasks/<id>/status/`：返回单个任务详情。

列表页展示：

- 顶部统计：全部、进行中、已完成、失败。
- 表格列：任务名、类型、状态、进度、当前步骤、创建人、创建时间、完成时间、操作。
- 操作：查看详情、下载结果、跳转关联业务页面。

详情页展示：

- 任务基础信息。
- 大进度条。
- 当前步骤、错误信息、关联对象。
- 对产品生成任务，展示 completed / failed / pending / running 汇总。

前端实时刷新：

- 使用 `fetch` 轮询 JSON 接口。
- 列表页每 2 秒刷新一次。
- 详情页每 1 秒刷新一次。
- 所有任务都进入终态后停止轮询。
- 页面只更新进度条、状态 badge、当前步骤和操作按钮，不整页刷新。

## 导航

左侧菜单新增：

```text
产品库
后台任务
TikTok 导出记录
```

“后台任务”放在“产品库”下面，“TikTok 导出记录”继续保留在产品库相关区域。

## 兼容策略

- 产品库顶部现有“本地生成任务进度”首期保留，避免用户失去熟悉入口。
- 后台任务中心上线后，产品库顶部可以增加“查看后台任务”按钮。
- 已存在的 `TikTokExportJob` 不迁移历史数据；新建任务开始写入 `BackgroundTask`。
- 已存在的 JSON 进度文件不做历史导入；新任务创建时写入数据库任务。

## 错误处理

- Celery task 异常时必须写入 `BackgroundTask.status='failed'` 和 `error_message`。
- 批量任务中单条失败不一定导致整批失败；当全部条目处理结束后，如果至少一条成功，任务状态为 `done`，并显示失败数量。
- 如果整批任务无法启动或 Celery 入队失败，任务保持 `failed`。
- 停止请求继续通过现有 job file 的 `stop_requested` 控制，同时把 `BackgroundTask.status` 更新为 `stopped` 或在当前条目完成后停止。

## 测试计划

需要覆盖：

1. 创建产品生成任务时会创建 `BackgroundTask` 并传给 Celery。
2. 批量生成每完成一条会更新 completed / failed_count / current_step。
3. 任务失败会写入错误信息。
4. `/tasks/status/` 返回中文状态、百分比和操作链接。
5. 列表页包含局部刷新脚本，不再依赖 meta refresh。
6. TikTok 导出创建时关联 `BackgroundTask`，完成后出现下载链接。
7. `python src/manage.py check` 通过，新增迁移可正常生成。

## 分阶段实施

第一阶段：

- 新增 `BackgroundTask` 模型、迁移、状态属性。
- 新增后台任务列表页、详情页、JSON 状态接口。
- 产品生成 Celery 任务接入任务中心。

第二阶段：

- TikTok 导出任务接入任务中心。
- 替换 TikTok 导出记录页的整页 meta refresh 为局部轮询。

第三阶段：

- TikTok 图片变体刷新接入任务中心。
- 根据使用情况决定是否隐藏或简化产品库顶部旧进度卡片。
