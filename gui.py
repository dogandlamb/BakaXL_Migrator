"""
BakaXL v4 实例迁移工具 — Tkinter 极简界面

用法：python gui.py  或  打包后直接运行 exe
"""

import os
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from bakaxl_tool import (
    BakaXLPaths,
    Instance,
    ImportConflict,
    discover_and_list,
    export_instance,
    import_instance,
)


APP_TITLE = "BakaXL 实例迁移工具"
AUTHOR = "dogandlamb"
BUILD_DATE = "2026.12.02"

README_HEADER = """作为我第一个AI工程化开发的开源仓库，BakaXL Migrator具有以下亮点：
1.AGENTS.md。AI会交接，AI会规范，AI会飞！（灵感源自黄阅）
2.CI/CD。“我会根据冒烟测试分析出可持续交付的方案”（灵感源自龙芯杯CI/CD）
3.commit tag release。好的版本管理，是一个软件工程师必须具备的品质（灵感源自GGJ）
4.MIT。你可以随便拿我的代码去商用，去闭源，去二次开发，但你得写上“dogandlamb”的大名！（灵感源自清华龙芯杯团队JIT的仓库）
5.※和朋友联机！
未来是孤独的，未来是注定分离的，但BakaXLMigrator为了游戏文件转移而节省下来的时间，使得当下是即兴的，是尽兴的，当下是 永 恒 的！"""

CHANGELOG_TEXT = """(●ˇ∀ˇ●)，你竟然点开了！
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

2026.12.02  V1.2.0
终于解决forge问题了，有点难(╯▔皿▔)╯
"""

README_TEXT = README_HEADER + "\n\n" + CHANGELOG_TEXT


# ------------------------------------------------------------------
# 资源路径（兼容 PyInstaller _MEIPASS 和开发态）
# ------------------------------------------------------------------

def resource_path(relative: str) -> Path:
    """定位资源文件：打包态走 sys._MEIPASS，开发态走脚本目录"""
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    else:
        base = Path(__file__).resolve().parent
    p = base / relative
    if p.exists():
        return p
    # 兜底：也搜 exe 所在目录
    if getattr(sys, "frozen", False):
        p2 = Path(sys.executable).parent / relative
        if p2.exists():
            return p2
    return p  # 即使不存在也返回，让后续代码处理


class MigrateApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("780x580")
        self.root.minsize(620, 480)

        # 设置窗口图标（左上角 + 任务栏）
        ico = resource_path("icon.ico")
        if ico.exists():
            try:
                self.root.iconbitmap(str(ico))
                self._icon_path = str(ico)
            except Exception:
                self._icon_path = None
        else:
            self._icon_path = None

        self.bxl: BakaXLPaths | None = None
        self.instances: list[Instance] = []
        self._busy = False

        self._build_ui()
        self._boot()

    # ------------------------------------------------------------------ UI

    def _build_ui(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass

        # 绿色进度条样式
        try:
            style.configure("Green.Horizontal.TProgressbar",
                            troughcolor="#e6e6e6",
                            bordercolor="#b8b8b8",
                            background="#2ecc71",
                            lightcolor="#2ecc71",
                            darkcolor="#27ae60")
        except Exception:
            pass

        # ===== 垂直 PanedWindow：上区（状态+列表+按钮） / 下区（进度+日志） =====
        vpaned = ttk.Panedwindow(self.root, orient="vertical")
        vpaned.pack(fill="both", expand=True, padx=8, pady=(8, 8))

        top_area = ttk.Frame(vpaned)
        vpaned.add(top_area, weight=3)

        bottom_area = ttk.Frame(vpaned)
        vpaned.add(bottom_area, weight=1)

        # ===== 顶部：BakaXL 状态 =====
        status_frame = ttk.LabelFrame(top_area, text="BakaXL 数据目录")
        status_frame.pack(side="top", fill="x", pady=(0, 5))
        self.lbl_bxl_path = ttk.Label(status_frame, text="检测中...", foreground="#666")
        self.lbl_bxl_path.pack(anchor="w", padx=8, pady=6)

        # ===== 中间：水平 PanedWindow（左右可拖动） =====
        paned = ttk.Panedwindow(top_area, orient="horizontal")
        paned.pack(fill="both", expand=True)

        # --- 左侧：实例列表 ---
        list_frame = ttk.LabelFrame(paned, text="发现的实例")
        paned.add(list_frame, weight=3)

        # 带滚动条的 Treeview
        tree_wrap = ttk.Frame(list_frame)
        tree_wrap.pack(fill="both", expand=True, padx=5, pady=5)
        self.tree = ttk.Treeview(tree_wrap, columns=("mc", "loader"), show="tree headings")
        self.tree.heading("#0", text="实例名称")
        self.tree.heading("mc", text="MC 版本")
        self.tree.heading("loader", text="Loader")
        self.tree.column("#0", width=180)
        self.tree.column("mc", width=90, anchor="center")
        self.tree.column("loader", width=90, anchor="center")
        sb = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        # --- 右侧：操作按钮 ---
        act_frame = ttk.LabelFrame(paned, text="操作")
        paned.add(act_frame, weight=1)

        self.btn_export = ttk.Button(act_frame, text="📦 导出选中实例",
                                     command=self._on_export, width=22)
        self.btn_export.pack(padx=10, pady=(12, 6))

        self.btn_import = ttk.Button(act_frame, text="📥 导入 zip 包",
                                     command=self._on_import, width=22)
        self.btn_import.pack(padx=10, pady=6)

        self.btn_refresh = ttk.Button(act_frame, text="🔄 刷新列表",
                                      command=self._refresh, width=22)
        self.btn_refresh.pack(padx=10, pady=(18, 6))

        ttk.Separator(act_frame, orient="horizontal").pack(fill="x", padx=10, pady=10)

        # --- 版本信息区：logo 在左，信息在右 ---
        info_frame = ttk.Frame(act_frame)
        info_frame.pack(pady=(4, 10))

        self._logo_img = None
        logo_path = resource_path("logo.png")
        if logo_path.exists():
            try:
                self._logo_img = tk.PhotoImage(file=str(logo_path))
                ttk.Label(info_frame, image=self._logo_img).pack(side="left", padx=(0, 8))
            except Exception:
                self._logo_img = None

        text_box = ttk.Frame(info_frame)
        text_box.pack(side="left", anchor="w")
        ttk.Label(text_box, text=f"v{_APP_VERSION()}", foreground="#666").pack(anchor="w")
        ttk.Label(text_box, text=f"作者 {AUTHOR}", foreground="#888").pack(anchor="w", pady=(2, 0))
        ttk.Label(text_box, text=BUILD_DATE, foreground="#888").pack(anchor="w")

        # --- 读我按钮（醒目橙色） ---
        self.btn_readme = tk.Button(act_frame, text="读我！！！",
                                    command=self._show_readme,
                                    font=("Microsoft YaHei", 10, "bold"),
                                    bg="#ff7a1a", fg="white",
                                    activebackground="#e06000",
                                    activeforeground="white",
                                    relief="flat", bd=0, cursor="hand2",
                                    padx=18, pady=5)
        self.btn_readme.pack(pady=(0, 6))

        # 默认分隔位置：水平分隔条在 60% 宽处；垂直分隔条留出约 190px 给日志区
        def _init_sash():
            try:
                paned.sashpos(0, max(240, int(self.root.winfo_width() * 0.62)))
                vpaned.sashpos(0, max(200, self.root.winfo_height() - 200))
            except Exception:
                pass

        self.root.after(150, _init_sash)

        # ===== 下区：进度条 + 日志（可上拉） =====
        prog_row = ttk.Frame(bottom_area)
        prog_row.pack(fill="x", pady=(4, 0))
        self.progress = ttk.Progressbar(prog_row, mode="determinate",
                                        style="Green.Horizontal.TProgressbar")
        self.progress.pack(side="left", fill="x", expand=True)
        self.lbl_pct = ttk.Label(prog_row, text="0%", width=6, anchor="e")
        self.lbl_pct.pack(side="right", padx=(8, 0))

        log_frame = ttk.LabelFrame(bottom_area, text="日志")
        log_frame.pack(fill="both", expand=True, pady=(5, 0))
        self.log = tk.Text(log_frame, height=6, state="disabled", wrap="word",
                           font=("Consolas", 9))
        self.log.pack(fill="both", expand=True, padx=5, pady=5)
        self.log.tag_configure("err", foreground="#c00000")
        self.log.tag_configure("warn", foreground="#b06000")

    def _show_readme(self):
        win = tk.Toplevel(self.root)
        win.title("读我！！！")
        win.geometry("560x540")
        win.transient(self.root)
        if self._icon_path:
            try:
                win.iconbitmap(self._icon_path)
            except Exception:
                pass

        frame = ttk.Frame(win)
        frame.pack(fill="both", expand=True, padx=10, pady=10)

        txt = tk.Text(frame, wrap="word", font=("Microsoft YaHei", 10),
                      relief="flat", bg="#fbfbfb", padx=12, pady=10)
        sb = ttk.Scrollbar(frame, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        txt.pack(side="left", fill="both", expand=True)
        txt.tag_configure("header_bold", font=("Microsoft YaHei", 10, "bold"))
        txt.insert("1.0", README_HEADER, "header_bold")
        txt.insert("end", README_TEXT[len(README_HEADER):])
        txt.configure(state="disabled")

        win.bind("<Escape>", lambda e: win.destroy())

        win.update_idletasks()
        px, py = self.root.winfo_rootx(), self.root.winfo_rooty()
        pw, ph = self.root.winfo_width(), self.root.winfo_height()
        w, h = win.winfo_width(), win.winfo_height()
        win.geometry(f"+{px + max(0, (pw - w) // 2)}+{py + max(0, (ph - h) // 2)}")

    def _boot(self):
        self._log("=" * 50)
        self._log(f"{APP_TITLE} v{_APP_VERSION()}  © {AUTHOR} {BUILD_DATE}")
        self._log("=" * 50)
        self._refresh()

    # ------------------------------------------------------------------ helpers

    def _log(self, msg: str, tag: str | None = None):
        self.log.configure(state="normal")
        self.log.insert("end", msg + "\n", tag)
        self.log.see("end")
        self.log.configure(state="disabled")

    def _set_progress(self, cur: int, total: int, label: str = ""):
        if total <= 0:
            self.progress.configure(mode="indeterminate")
            self.progress.start(20)
            self.lbl_pct.configure(text="—")
        else:
            self.progress.configure(mode="determinate", maximum=total, value=cur)
            pct = int(cur * 100 / total) if total > 0 else 0
            self.lbl_pct.configure(text=f"{pct}%")
        if label:
            self._log(f"  [{cur}/{total}] {label}")

    def _set_busy(self, busy: bool):
        self._busy = busy
        state = "disabled" if busy else "normal"
        self.btn_export.configure(state=state)
        self.btn_import.configure(state=state)
        self.btn_refresh.configure(state=state)
        if busy:
            self.progress.configure(mode="determinate", value=0, maximum=100)
            self.lbl_pct.configure(text="0%")
        else:
            self.progress.stop()
            self.progress.configure(value=0)
            self.lbl_pct.configure(text="0%")

    def _apply_icon(self, win):
        """给任意窗口设置图标（Toplevel / messagebox 的 tk 根）"""
        if self._icon_path:
            try:
                win.iconbitmap(self._icon_path)
            except Exception:
                pass

    def _refresh(self):
        self._set_busy(True)
        self._log("扫描 BakaXL 数据目录...")

        def do_work():
            try:
                bxl, instances = discover_and_list()
                self.bxl = bxl
                self.instances = instances
                self.root.after(0, self._on_refresh_done, bxl, instances)
            except FileNotFoundError as e:
                self.root.after(0, self._on_refresh_fail, str(e))
            except Exception as e:
                self.root.after(0, self._on_refresh_fail, f"未知错误: {e}")

        threading.Thread(target=do_work, daemon=True).start()

    def _on_refresh_done(self, bxl: BakaXLPaths, instances: list[Instance]):
        self.lbl_bxl_path.configure(text=str(bxl.root), foreground="#1a7f1a")
        for item in self.tree.get_children():
            self.tree.delete(item)
        for inst in instances:
            self.tree.insert("", "end", inst.name, text=inst.name,
                             values=(inst.mc_version or "未知",
                                     inst.mod_loader or "?"))
        self._log(f"发现 {len(instances)} 个实例")
        self._set_busy(False)

    def _on_refresh_fail(self, msg: str):
        self.lbl_bxl_path.configure(text=msg, foreground="#c00")
        self._log(f"✗ {msg}")
        self._set_busy(False)

    def _selected_instance(self) -> Instance | None:
        sel = self.tree.selection()
        if not sel:
            return None
        name = sel[0]
        for inst in self.instances:
            if inst.name == name:
                return inst
        return None

    # ------------------------------------------------------------------ export

    def _on_export(self):
        if not self.bxl or self._busy:
            return
        inst = self._selected_instance()
        if not inst:
            self._msg("未选择实例", "请先在左侧列表中选择要导出的实例。", "warning")
            return

        default_name = f"{inst.name}.zip"
        save_path = filedialog.asksaveasfilename(
            title="保存导出包",
            defaultextension=".zip",
            initialfile=default_name,
            filetypes=[("ZIP 压缩包", "*.zip")],
        )
        if not save_path:
            return
        zip_path = Path(save_path)

        self._log(f"▶ 开始导出实例「{inst.name}」→ {zip_path}")
        self._set_busy(True)

        def do_work():
            try:
                res = export_instance(
                    inst, zip_path, self.bxl,
                    progress=lambda c, t, l: self.root.after(
                        0, self._set_progress, c, t, l),
                    progress_core=lambda c, t, l: self.root.after(
                        0, self._log, f"核心步骤 {c}/{t}: {l}"),
                )
                size_mb = zip_path.stat().st_size / 1024 / 1024
                self.root.after(0, self._on_export_done,
                                inst.name, zip_path, res, size_mb)
            except Exception as e:
                self.root.after(0, self._on_export_fail, str(e))

        threading.Thread(target=do_work, daemon=True).start()

    def _on_export_done(self, name, path, res, size_mb):
        self._log(f"✓ 导出完成！{path}")
        self._log(f"  实例文件 {res.instance_files} 个，核心文件 {res.core_files} 个，"
                  f"总大小 {size_mb:.1f} MB")
        if res.downloaded_files:
            self._log(f"  联网补齐本地缺失文件 {res.downloaded_files} 个（未修改源机 BakaXL）")
        for w in res.warnings:
            self._log(f"  提示: {w}", "warn")

        if res.missing:
            self._log(f"✗ 缺少 {len(res.missing)} 个核心文件（包已生成，导入后会标记为不完整）：",
                      "err")
            for m in res.missing[:30]:
                self._log(f"    - {m}", "err")
            if len(res.missing) > 30:
                self._log(f"    ... 其余 {len(res.missing) - 30} 项见 _manifest.json", "err")
            preview = "\n".join(res.missing[:8])
            more = f"\n... 共 {len(res.missing)} 项" if len(res.missing) > 8 else ""
            if self._msg(
                "导出完成（不完整）",
                f"实例「{name}」已导出至：\n{path}\n\n"
                f"⚠ 缺少 {len(res.missing)} 个核心文件，导入后可能无法启动：\n"
                f"{preview}{more}\n\n完整清单见日志和包内 _manifest.json。\n\n"
                f"是否打开所在文件夹？",
                "question",
            ):
                _open_in_explorer(path.parent)
        else:
            self._log("  ✓ 核心依赖完整（complete=true）")
            if self._msg("导出完成",
                          f"实例「{name}」已导出至：\n{path}\n\n大小 {size_mb:.1f} MB\n\n是否打开所在文件夹？",
                          "question"):
                _open_in_explorer(path.parent)
        self.progress.configure(value=0)
        self.lbl_pct.configure(text="100%")
        self._set_busy(False)

    def _on_export_fail(self, msg: str):
        self._log(f"✗ 导出失败: {msg}")
        self._msg("导出失败", msg, "error")
        self._set_busy(False)

    # ------------------------------------------------------------------ import

    def _on_import(self):
        if not self.bxl or self._busy:
            return

        open_path = filedialog.askopenfilename(
            title="选择要导入的 zip 包",
            filetypes=[("ZIP 压缩包", "*.zip"), ("所有文件", "*.*")],
        )
        if not open_path:
            return
        zip_path = Path(open_path)

        self._log(f"▶ 开始导入 {zip_path}")
        self._set_busy(True)

        def do_work():
            try:
                res = import_instance(
                    zip_path, target_name=None,
                    bxl=self.bxl,
                    conflict_action="ask",
                    progress=lambda c, t, l: self.root.after(
                        0, self._set_progress, c, t, l),
                )
                self.root.after(0, self._on_import_done, res)
            except ImportConflict as exc:
                self.root.after(0, self._handle_conflict_dialog, zip_path, exc)
            except Exception as e:
                self.root.after(0, self._on_import_fail, str(e))

        threading.Thread(target=do_work, daemon=True).start()

    def _handle_conflict_dialog(self, zip_path: Path, exc: ImportConflict):
        """自定义冲突对话框，默认焦点落在「重命名」按钮上"""
        result = {"action": None, "renamed": None}

        dlg = tk.Toplevel(self.root)
        dlg.title("实例名冲突")
        dlg.resizable(False, False)
        self._apply_icon(dlg)
        dlg.transient(self.root)
        dlg.grab_set()

        ttk.Label(dlg, text="导入时发现同名实例：", font=("", 11, "bold"),
                  padding=(16, 16, 16, 4)).pack(anchor="w")
        ttk.Label(dlg, text=f"「{exc.name}」", foreground="#c00",
                  padding=(16, 0)).pack(anchor="w")
        ttk.Label(dlg, text=f"路径：{exc.existing_dir}", foreground="#888",
                  padding=(16, 0, 16, 16), wraplength=360, justify="left").pack(anchor="w")

        btn_bar = ttk.Frame(dlg)
        btn_bar.pack(fill="x", padx=16, pady=(4, 16))

        def do_rename():
            result["action"] = "rename"
            new_name = f"{exc.name}_导入"
            # 防重名
            counter = 1
            while (self.bxl.instances / f"{new_name}_{counter}").exists():
                counter += 1
            result["renamed"] = f"{new_name}_{counter}" if counter > 1 else new_name
            dlg.destroy()

        def do_overwrite():
            result["action"] = "overwrite"
            dlg.destroy()

        def do_cancel():
            result["action"] = "cancel"
            dlg.destroy()

        # 按钮顺序：重命名(默认选) | 覆盖 | 取消
        btn_rename = ttk.Button(btn_bar, text="重命名（推荐）", command=do_rename, width=14)
        btn_rename.pack(side="right", padx=(4, 0))
        btn_overwrite = ttk.Button(btn_bar, text="覆盖旧实例", command=do_overwrite, width=14)
        btn_overwrite.pack(side="right", padx=4)
        btn_cancel = ttk.Button(btn_bar, text="取消", command=do_cancel, width=10)
        btn_cancel.pack(side="right", padx=(0, 4))

        # 默认焦点在「重命名」上，回车=重命名
        self.root.after(50, lambda: btn_rename.focus_set())
        btn_rename.bind("<Return>", lambda e: do_rename())

        # 居中
        dlg.update_idletasks()
        wx, wy = dlg.winfo_width(), dlg.winfo_height()
        rx, ry = self.root.winfo_x(), self.root.winfo_y()
        rw, rh = self.root.winfo_width(), self.root.winfo_height()
        dlg.geometry(f"+{rx + (rw - wx) // 2}+{ry + (rh - wy) // 2}")

        self.root.wait_window(dlg)

        action = result["action"]
        if action == "cancel" or action is None:
            self._log("导入已取消")
            self._set_busy(False)
            return

        def do_work():
            try:
                res = import_instance(
                    zip_path, target_name=None,
                    bxl=self.bxl,
                    conflict_action=action,
                    renamed_name=result["renamed"],
                    progress=lambda c, t, l: self.root.after(
                        0, self._set_progress, c, t, l),
                )
                self.root.after(0, self._on_import_done, res)
            except Exception as e:
                self.root.after(0, self._on_import_fail, str(e))

        threading.Thread(target=do_work, daemon=True).start()

    def _on_import_done(self, res):
        self._log(f"✓ 导入完成！实例名「{res.name}」")
        self._log(f"  实例文件 {res.instance_files} 个，核心文件 {res.core_files} 个")
        for w in res.warnings:
            self._log(f"  提示: {w}", "warn")

        if res.complete:
            self._log("  ✓ 自检通过，installState=installed")
            self._msg("导入完成",
                      f"实例「{res.name}」已成功导入到：\n"
                      f"{self.bxl.instances / res.name}\n\n"
                      f"请在 BakaXL 中打开该实例开始游戏。", "info")
        else:
            self._log(f"✗ 自检未通过：缺少 {len(res.missing)} 个核心文件，"
                      f"installState=incomplete", "err")
            for m in res.missing[:30]:
                self._log(f"    - {m}", "err")
            if len(res.missing) > 30:
                self._log(f"    ... 其余 {len(res.missing) - 30} 项略", "err")
            preview = "\n".join(res.missing[:8])
            more = f"\n... 共 {len(res.missing)} 项" if len(res.missing) > 8 else ""
            self._msg("导入完成（不完整）",
                      f"实例「{res.name}」已导入到：\n"
                      f"{self.bxl.instances / res.name}\n\n"
                      f"⚠ 自检发现缺少 {len(res.missing)} 个核心文件，游戏可能无法启动：\n"
                      f"{preview}{more}\n\n"
                      f"完整清单见日志。installState 已标记为 incomplete。",
                      "warning")

        self.progress.configure(value=0)
        self.lbl_pct.configure(text="100%")
        self._set_busy(False)
        self._refresh()

    def _on_import_fail(self, msg: str):
        self._log(f"✗ 导入失败: {msg}")
        self._msg("导入失败", msg, "error")
        self._set_busy(False)

    # ------------------------------------------------------------------ messagebox 包装（带图标）

    def _msg(self, title: str, message: str, kind: str = "info") -> bool | None:
        """带图标的 messagebox 包装。kind = info / warning / error / question（返回是/否）"""
        # tk.messagebox 的 parent 用 self.root，这样会继承窗口图标
        mb = messagebox.Message(parent=self.root, title=title, message=message)
        self._apply_icon(mb)
        if kind == "question":
            result = messagebox.askyesno(parent=self.root, title=title, message=message)
        elif kind == "warning":
            messagebox.showwarning(parent=self.root, title=title, message=message)
            result = None
        elif kind == "error":
            messagebox.showerror(parent=self.root, title=title, message=message)
            result = None
        else:
            messagebox.showinfo(parent=self.root, title=title, message=message)
            result = None
        return result


# ------------------------------------------------------------------ util

def _APP_VERSION() -> str:
    try:
        from bakaxl_tool import TOOL_VERSION
        return TOOL_VERSION
    except Exception:
        return "dev"


def _open_in_explorer(path: Path):
    try:
        os.startfile(str(path))  # Windows
    except Exception:
        pass


def main():
    root = tk.Tk()
    MigrateApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
