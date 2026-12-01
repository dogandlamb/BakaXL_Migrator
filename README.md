# BakaXL 实例迁移工具

[![Build & Release](https://github.com/dogandlamb/BakaXL_Migrator/actions/workflows/build.yml/badge.svg)](https://github.com/dogandlamb/BakaXL_Migrator/actions/workflows/build.yml)

BakaXL v4 的一键实例打包 / 迁移工具。把散落在各个文件夹里的实例文件（模组、地图、资源包、配置、核心 jar）精准提取成一个 zip，朋友导入后即可直接在 BakaXL 中启动游戏。

## 它解决什么问题

BakaXL v4 没有"导出整个实例"的功能，联机时让每个朋友自己重装模组极其麻烦。本工具：

- **精准提取**：只打包目标实例的文件，不会夹带其他实例的内容
- **自带核心**：连 MC / Forge / Fabric 的 jar、natives 一起收进包里，朋友不用重复下载
- **导入即玩**：导入后直接出现在 BakaXL 实例列表里

## 使用方法

1. 下载 [Releases](https://github.com/dogandlamb/BakaXL_Migrator/releases) 中的 `BakaXLMigrator.exe`，双击运行
2. **导出**：选中实例 → 「📦 导出选中实例」→ 选择保存位置，得到 `.zip`
3. **导入**：把 zip 发给朋友 → 他打开同一工具 → 「📥 导入 zip 包」→ 选择 zip → 起个名字
4. 打开 BakaXL，实例就在列表里了

同名实例冲突时会询问：覆盖 / 重命名 / 取消。

## 从源码构建

需要 Windows + Python 3.12。

```powershell
python -m pip install -r requirements-dev.txt
python build.py
```

产物：`dist/BakaXLMigrator.exe`（单文件，约 11 MB，无额外运行时依赖）。

## 项目结构

| 文件 | 说明 |
|---|---|
| `bakaxl_tool.py` | 核心逻辑：实例发现、依赖链解析、导出、导入 |
| `gui.py` | Tkinter 界面 |
| `build.py` | PyInstaller 打包脚本 |
| `icon.ico` / `logo.png` | 程序图标与界面 logo |

## CI/CD

`.github/workflows/build.yml`：

- push 到 `main` / 发起 PR → 语法检查 + 构建 + 冒烟测试（主要验证启动 exe 时不会闪退），产物上传为 Artifact
- push `v*` tag → 额外把 exe 自动发布到 GitHub Releases

## 更新日志

```
(●ˇ∀ˇ●)，你竟然点开了！
我也不知道这个工具会发展成什么 (ˉ▽ˉ；)...
所以在这里写下作者的一些话吧（主要是更新日志啦O(∩_∩)O）

2026.11.26前
- PCL倒闭了。┭┮﹏┭┮ ， 只能转战BakaXL

2026.11.26
- 这个工具的雏形
- BakaXL实例打包工具
- 可以导出实例、导入实例，解决BakaXL没办法简单打包版本实例的缺陷
- 这样，打包好，发给朋友，朋友导入，就可以直接在BakaXL游玩了！

2026.11.27
- 添加日志功能
- 1号实验体（V1.0.0）测试正常，允许出院

2026.11.28
┭┮﹏┭┮，似乎导入后无法启动游戏，已解决此问题

2026.11.30  V1.1.0
增强鲁棒性，你以为只能导入forge？？？

2026.11.30  V1.1.1
最强的版本隔离，隔离导入

2026.12.01  V1.1.2
1.12实例竟然不在列表显示
```

## License

[MIT](LICENSE) © dogandlamb
