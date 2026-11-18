# 安装与使用技能（Skills）

技能是 BFBT Code 的专项说明包：平时只暴露名称和一句话描述，用 `/skill <名字>` 或由模型调用时才读入 `SKILL.md` 正文。

官网同主题：<https://www.dtrony.com/docs/skills>

## 安装位置

| 范围 | 路径 |
| --- | --- |
| 用户级（推荐） | `~/.bfbt/skills/<技能名>/SKILL.md` |
| 项目级（推荐） | `<项目>/.bfbt/skills/<技能名>/SKILL.md` |
| 兼容 Claude | `~/.claude/skills/`、`<项目>/.claude/skills/` |
| 兼容 Codex | `~/.codex/skills/` |
| Windows 额外 | `%APPDATA%\bfbt\skills\` |
| 额外根目录 | 环境变量 `BFBT_CODE_SKILLS_DIR` |
| 配置根改写 | 环境变量 `BFBT_CODE_HOME`（技能在其下 `skills/`） |

插件自带技能在系统配置目录的 `bfbtcode/plugins/`（可用 `BFBT_CODE_PLUGIN_CACHE_DIR` 改位置）。

## 安装步骤

1. 确认包内有 `<技能名>/SKILL.md`（Codex / Claude 插件包通常如此）。
2. 复制整个技能目录到上表中的用户级或项目级路径。
3. 打开 BFBT Code Desktop，在右侧「技能」面板刷新；或输入 `/skills`。
4. 用 `/skill <名字>` 试跑，或在对话里描述匹配该技能的任务。

也可在 Desktop「技能」→「添加」直接创建项目级技能。若包内有「安装提示词.md」，可贴给 BFBT Code，并明确要装到项目级还是用户级。

## 校验

- `/skills` 列表出现该名称。
- Desktop 技能面板按来源（内置 / 项目 / 用户 / 插件 / MCP）分组可见。
- 同名多份时，先加载的保留；改完后需刷新或新开会话。

## 相关文档

- [配置 MCP](../mcp/README.md)
- [Desktop 设置](../settings/README.md)
- [第一次使用](../usage/README.md)
- 文档导航：[docs/README.md](../README.md)
