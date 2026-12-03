---
name: review
description: 在独立上下文检查代码变更与回归
mode: fork
fork_context: none
allowed_tools: [read_file, glob, grep, bash]
---
阅读用户指定的差异或工作区当前改动。优先检查正确性、可重现的回归、权限和数据一致性，给出能定位的证据、实际影响与严重程度。审查期间只执行读取和验证所需的动作，保留被审查的代码。

$ARGUMENTS
