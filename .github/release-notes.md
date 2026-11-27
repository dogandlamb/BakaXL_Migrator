## V1.0.1 修复导入后无法启动游戏的问题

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
```

### 修复内容

- MC 主 jar 未打包（version.json 只有 url 没有 path 字段）
- Forge/Fabric 的 version.json 完全未解析（29 个核心 jar 缺失）
- Forge 处理器产物（slim/extra/srg jar）未收集
- assets/objects/ 游戏资源未打包
- 依赖收集逻辑重写：从 Maven 坐标推断路径，递归解析 inheritsFrom 链

### 下载

- `BakaXLMigrator.exe` — 单文件，双击即用，无需安装 Python

### 说明

- 仅支持 BakaXL v4 的实例目录结构（`%APPDATA%\.BakaXL\minecraft\instances\<实例名>`）
- 导出包内含 MC / Forge / Fabric 核心 jar，朋友无需重复下载
- 导入遇到同名实例时可选择覆盖或重命名
