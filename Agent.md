# TK-ERP Agent 协作入口

## 协作方式

Codex 负责：

- 分析 bug 和新需求
- 定位根因与影响范围
- 生成解决方案
- 给 Claude 布置清晰、可执行、可验收的任务

Claude 负责：

- 按 `Agent.md` 指向的任务文件执行
- 修改代码、运行测试、验证结果
- 完成后在任务文件中标记 `Status: DONE`
- 写明修改摘要、验证命令和验证结果

重要规则：

- Codex 默认不直接修改业务源码，除非用户明确授权。
- Claude 执行任务时应优先阅读本文件，再只打开当前任务文件。
- 不要默认读取归档历史；只有需要追溯旧决策时再看 `docs/agent/archive/`。
- 不要猜测用户意图，不确定的地方向用户提问。

## Claude 读取顺序

1. 读本文件的“当前活跃任务”。
2. 打开对应的 `docs/agent/tasks/*.md`。
3. 完成任务后，把任务文件顶部 `Status: TODO` 改为 `Status: DONE`。
4. 在任务文件底部填写“Claude 完成记录”。
5. 如任务完成且用户确认，可移动到 `docs/agent/archive/YYYY-MM/`。

## 当前活跃任务

| ID | 状态 | 负责人 | 任务文件 |
|---|---|---|---|

## 状态约定

- `TODO`：等待 Claude 执行。
- `IN_PROGRESS`：Claude 正在执行。
- `BLOCKED`：Claude 被阻塞，需要用户或 Codex 补充信息。
- `DONE`：Claude 已完成，并写明验证结果。

## 文件大小规则

- `Agent.md` 只保留协作规则和活跃任务索引，目标控制在 150 行以内。
- 每个需求或 bug 单独一个任务文件。
- 活跃任务最多保留 5 个。
- 已完成或过期任务移动到 `docs/agent/archive/YYYY-MM/`。
- 旧长文档已归档到 `docs/agent/archive/2026-06/Agent-history-20260610.md`。

## 新任务模板

新任务请放到：

```text
docs/agent/tasks/TASK-YYYYMMDD-short-name.md
```

任务文件模板：

```md
# TASK-YYYYMMDD-short-name

Status: TODO
Owner: Claude
Created by: Codex
Created at: YYYY-MM-DD

## 背景

说明问题或需求。

## 根因或目标

明确根因、目标和边界。

## 修改范围

- `path/to/file.py`

## 建议方案

给出具体改法。

## 测试建议

列出必须覆盖的测试。

## 验收标准

1. ...

## Claude 完成记录

Status:
Summary:
Verification:
Notes:
```
