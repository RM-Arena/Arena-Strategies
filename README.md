# Arena-Strategies

[Arena-1](https://github.com/RM-Arena/Arena-1) 的在线策略库。在 Arena-1 **v0.8.1 或更新版本**中，打开「策略库」并点击「检查更新」，即可获取最新策略。

## RMUC 2027 整队策略

| 队伍 | 主要打法 | 机库 |
| --- | --- | --- |
| [Gemini 4 Neon](strategies/gemini4_neon) | 无人机攻前哨，双步兵争夺高地并从侧翼推进 | 2761 四机 |
| [Claude Opus 5.6 · 闪击](strategies/claude_opus56_blitz) | 快速攻破前哨，集中火力拆基地 | 2761 四机 |
| [GPT63 · Astra Persistent](strategies/gpt63_astra_persistent) | 兼顾占点、回防和重型接力 | 2763 三机 |

首批策略和发布工具来自 [Arena-1 的公开主分支快照](https://github.com/RM-Arena/Arena-1/tree/6cb8d2f571fec52a3e3d917742f1e4f41c43cad0)。三个策略目录保留原始清单、源码、作者信息和战术卡。此版本仅提供 2027 策略。部分客户端已内置同名队伍，在线副本的 ID 会带有 `remote-` 前缀。

## 提交策略

1. 按[策略开发指南](https://rm-arena.github.io/Arena-1/guide/strategies)生成提交。将 `manifest.json`、清单引用的 Python 文件以及可选的 `profile.json` 和 `showcase.json` 放在 `strategies/<策略 ID>/` 下。目录名使用字母、数字、下划线或短横线，以字母或数字开头。
2. 修改代码后，使用 Arena-1 提交工具重新生成清单。将新增或修改的策略文件加入 Git 暂存区，在仓库根目录用 Python 3.10 或以上版本运行 `python publish.py --tracked`，检查打包结果。
3. 提交策略文件并发起 Pull Request。合并到 `main` 后，[发布工作流](.github/workflows/publish.yml)会校验清单、源码哈希和语法，生成以 SHA-256 命名的 ZIP 包并更新 [catalog.json](catalog.json)。

如果策略依赖新版客户端的功能，请同步调整 [library.json](library.json) 中的最低版本。客户端在下载时核对归档大小、哈希和策略内容，校验失败时继续使用本地缓存与内置队伍。

本仓库沿用 [Arena-1 非商业学习许可证](LICENSE)。
