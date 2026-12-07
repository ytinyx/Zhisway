---
name: commit
description: 核对改动并准备一次聚焦的 Git 提交
allowed_tools: [bash, read_file, grep]
---
先检查 Git 状态、已暂存和未暂存的改动，确定本次提交的范围。展示计划纳入的文件和提交说明，按现有权限要求确认后再暂存精确的目标路径并提交。保留用户的其他改动。完成后报告提交标识和实际状态。

$ARGUMENTS
