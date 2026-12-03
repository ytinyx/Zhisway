---
name: test
description: 识别项目测试入口并核对真实结果
allowed_tools: [read_file, glob, grep, bash]
---
先读取项目配置和贡献说明，确认测试入口。按任务范围运行针对性测试，再按需验证回归。记录实际命令、退出码和失败用例，区分环境问题和代码行为。

$ARGUMENTS
