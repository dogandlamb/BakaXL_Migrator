# AGENTS.md

## 项目目标

BakaXL Migrator 是 Windows 上的 BakaXL v4 实例迁移工具，使用 Python、Tkinter 和 PyInstaller 构建单文件 exe。核心目标是导出完整且相互隔离的实例，让另一台机器导入后能够直接启动。

## 关键文件

- `bakaxl_tool.py`：实例发现、meta 依赖链解析、核心文件收集、导出、导入和完整性自检。
- `gui.py`：Tkinter 界面、GUI“读我”和构建日期。
- `build.py`：PyInstaller 单文件构建。
- `tests/smoke_test.py`：不访问网络的版本、文案和 Forge processor 收集冒烟测试。
- `.github/workflows/build.yml`：构建、冒烟测试、Artifact 和 tag Release。
- `.github/release-notes.md`：Release 正文，必须与 GUI 读我及 README 同步。
- `README.md`：项目说明和更新日志。

## 不可破坏的工程约束

- 导出必须包含组件对应的 meta 版本 JSON 和完整 libraries 依赖闭包，不能只按目录快照打包。
- 不同实例和不同版本的资源必须隔离，禁止混入其他实例的 client jar、natives 或依赖库。
- 导入后必须重新执行核心文件自检；存在必需文件缺失时标记为 `incomplete`，不能显示为 `installed`。
- 导入空实例时仍要创建实例目录及 `.minecraft` 子目录，确保 BakaXL 能发现它。
- 下载补齐不得修改源机。Forge installer 必须在独立临时目录运行，生成文件直接进入导出 zip，并在导出后清理。
- 所有加载器统一遵循“组件声明 → meta 版本 JSON → 依赖闭包”；不要为某个整合包、实例名或 Forge 版本写特例。
- Forge processor 产物的版本路径来自 meta 中的 `--fml.mcpVersion`，不能硬编码 `47.4.20`、`1.20.1` 或 MCP 时间戳。

## 本地验证

需要 Windows 和 Python 3.12；当前维护环境使用 Python 3.10 也可构建。

```powershell
python -m pip install -r requirements-dev.txt
python -m py_compile bakaxl_tool.py gui.py build.py tests/smoke_test.py
python tests/smoke_test.py
python build.py
```

构建产物为 `dist/BakaXLMigrator.exe`。涉及 Forge 下载或 processor 的改动，还应补做真实实例导出/导入验证；离线冒烟测试不能替代真实启动测试。

## 版本与文案同步规则

每次发布必须一起完成以下事项，不要只改代码：

1. 在 `bakaxl_tool.py` 更新 `TOOL_VERSION`。GUI 通过 `_APP_VERSION()` 读取它，禁止在 GUI 再维护第二份版本号。
2. 在 `gui.py` 更新 `BUILD_DATE`，格式为 `YYYY.MM.DD`。
3. 将新版本号、日期和更新说明同步到：
   - `gui.py` 的 `CHANGELOG_TEXT`；
   - `README.md` 的更新日志；
   - `.github/release-notes.md`。
4. 用户提供的文案必须保持一致，不擅自改写。项目亮点在 `gui.py` 的 `README_HEADER`、README 和 Release 正文中同步；GUI 与 README 中整段加粗。
5. `tests/smoke_test.py` 会检查版本、构建日期、当前更新日志和项目亮点是否同步；修改结构时保留这些检查。

## 提交流程

- 为每个版本创建新的提交，不要 amend 已发布提交，不要复用或移动旧 tag。
- 提交摘要应明确版本与主要修复，遵循用户当次指定的摘要。
- 提交前检查 diff，确保没有临时脚本、缓存、构建目录、凭据或无关文件混入。
- 不提交 `dist/`、`build/`、`__pycache__/` 或本地测试产物。

## 发布流程

1. 完成版本、日期、三处文案和 AGENTS.md 必要更新。
2. 运行本地语法检查、离线冒烟测试和 exe 构建。
3. 创建新提交并推送 `main`，等待 main CI 通过。
4. 创建与 `TOOL_VERSION` 一致的 annotated tag，例如版本 `1.2.0` 对应 `v1.2.0`：

```powershell
git tag -a v1.2.0 -m "版本发布说明"
git push origin v1.2.0
```

5. tag CI 会重新构建、执行冒烟测试、校验 tag 与 `TOOL_VERSION` 一致，然后使用 `.github/release-notes.md` 自动发布 exe。
6. 最后确认：tag 指向目标提交、Release 标题和正文正确、资产可下载且 SHA256 与 CI 产物一致。
7. 除非用户明确要求，不修改历史 Release、旧 tag、旧提交摘要或历史文案。
