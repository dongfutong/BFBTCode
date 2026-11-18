# 配置 MCP 服务器

MCP（Model Context Protocol）用来把外部工具服务器接到当前会话。配置并连接成功后，模型才能调用这些工具。

官网同主题：<https://www.dtrony.com/docs/mcp>

## 配置位置

| 范围 | 位置 |
| --- | --- |
| 用户级（推荐） | `~/.bfbt/settings.json` 的 `mcpServers` |
| 兼容 | `~/.claude.json` 的 `mcpServers`（只读兼容，同名以 BFBT 为准） |
| 项目共享 | `<项目>/.mcp.json` |
| Desktop 旧文件 | Windows `%APPDATA%\BFBT\bfbt_desktop_config.json`；macOS `~/Library/Application Support/BFBT/bfbt_desktop_config.json` |

## 添加步骤（Desktop）

1. 打开右侧「MCP」面板。
2. 点「+ 添加」，填写名称（字母、数字、连字符、下划线）。
3. 粘贴配置 JSON，例如远程：`{"type":"http","url":"https://example.com/mcp"}`。
4. 点「检查并连接」。
5. 对话中输入 `/mcp` 可再次查看状态。

本地进程示例（写入 `settings.json` / `.mcp.json`）：

```json
{
  "mcpServers": {
    "docs": {
      "command": "npx",
      "args": ["-y", "@example/mcp-server"],
      "env": {}
    }
  }
}
```

密钥用环境变量（如 `${API_KEY}`），不要提交到会公开的 `.mcp.json`。

## 连不上时

- JSON 是否合法、名称是否冲突。
- 项目级服务器是否尚未批准。
- `command` 指向的程序本机是否可用。
- 添加后是否已「检查并连接」或新开会话。

## 相关文档

- [安装技能](../skills/README.md)
- [Desktop 设置](../settings/README.md)
- [常见问题](../troubleshooting.md)
- 文档导航：[docs/README.md](../README.md)
