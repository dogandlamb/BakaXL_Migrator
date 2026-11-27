"""
BakaXL v4 实例打包/迁移工具 — 核心逻辑模块

职责：
1. 自动发现 BakaXL 数据目录
2. 列出所有实例
3. 解析 manifest.json + version.json 精准提取 MC 核心依赖链
4. 导出：实例独有文件 + 核心依赖 → zip
5. 导入：zip → 恢复实例 + 核心 jar + 冲突处理

zip 内部结构（扁平）：
  ├── _manifest.json          # 本工具生成的元数据（工具版本、导出时间、MC 版本、loader 版本、打包路径映射）
  ├── manifest.json           # BakaXL 原有的 CurseForge 格式 manifest（如果实例有）
  ├── package.info            # BakaXL 实例元信息（如果实例有）
  ├── playtime-stats.json     # 游戏时长统计（如果实例有）
  ├── .minecraft/             # 实例独有文件（mods, config, saves, resourcepacks, options.txt, ...）
  └── _core/                  # 核心依赖（MC jar + Forge/Fabric loader + libraries + natives + assets）
      └── library_entries.json # 核心 jar 清单，每个条目含 source_path（zip 内路径）和 target_rel（目标相对路径）

导入时：
  .minecraft/ → instances/<用户选择的名字>/.minecraft/
  _core/*     → .BakaXL/minecraft/libraries/ 和 .BakaXL/minecraft/natives/ 和 .BakaXL/minecraft/assets/
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import sys
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional


# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

TOOL_VERSION = "1.0.0"

# 需要从实例 .minecraft/ 中排除的目录/文件（纯缓存、日志、进程锁）
INSTANCE_EXCLUDES = {
    "logs", "downloads", "crash-reports", "screenshots",
    "telemetry", "session.lock", ".fabric",
}

# BakaXL 数据目录名（v4 开始统一叫 .BakaXL）
BAKAXL_DIR_NAME = ".BakaXL"

# meta 目录（存放各版本的 version.json）
META_MC_DIR = "net.minecraft"


# ---------------------------------------------------------------------------
# 数据类
# ---------------------------------------------------------------------------

@dataclass
class BakaXLPaths:
    """BakaXL v4 全局目录布局"""
    root: Path               # %APPDATA%\.BakaXL
    minecraft: Path          # root / minecraft
    instances: Path          # minecraft / instances
    libraries: Path          # minecraft / libraries
    natives: Path            # minecraft / natives
    assets: Path             # minecraft / assets
    meta: Path               # minecraft / meta

    @classmethod
    def discover(cls) -> "BakaXLPaths":
        """自动发现 BakaXL 数据目录。优先查 %APPDATA%，其次查 ~/.BakaXL"""
        candidates = []
        appdata = os.environ.get("APPDATA")
        if appdata:
            candidates.append(Path(appdata) / BAKAXL_DIR_NAME)
        candidates.append(Path.home() / BAKAXL_DIR_NAME)
        # 也查启动器 exe 同目录（便携模式）
        if getattr(sys, "frozen", False):
            candidates.append(Path(sys.executable).parent / BAKAXL_DIR_NAME)

        for root in candidates:
            if (root / "minecraft" / "instances").exists():
                mc = root / "minecraft"
                return cls(
                    root=root,
                    minecraft=mc,
                    instances=mc / "instances",
                    libraries=mc / "libraries",
                    natives=mc / "natives",
                    assets=mc / "assets",
                    meta=mc / "meta",
                )
        raise FileNotFoundError(
            "找不到 BakaXL 数据目录。请确认你已经安装并至少启动过一次 BakaXL v4，"
            f"或手动指定路径。已检查：{[str(c) for c in candidates]}"
        )


@dataclass
class Instance:
    """一个 BakaXL 实例"""
    name: str
    dir: Path                   # instances / 名字
    minecraft_dir: Path         # dir / .minecraft
    manifest: Optional[dict]    # manifest.json (CurseForge 格式，可能不存在)
    package_info: Optional[Path]  # package.info (BakaXL 内部标记)
    playtime_stats: Optional[Path]

    @property
    def mc_version(self) -> Optional[str]:
        """从 manifest.json 或 package.info 推断 MC 版本"""
        if self.manifest and "minecraft" in self.manifest:
            return self.manifest["minecraft"].get("version")
        # fallback: 尝试从 package.info 读
        pi_path = self.dir / "package.info"
        if pi_path.exists():
            try:
                pi = json.loads(pi_path.read_text(encoding="utf-8"))
                return pi.get("minecraftVersion") or pi.get("gameVersion")
            except Exception:
                return None
        return None

    @property
    def mod_loader(self) -> Optional[str]:
        """返回 mod loader 类型（forge / fabric / quilt / 原版）"""
        if self.manifest and "minecraft" in self.manifest:
            loaders = self.manifest["minecraft"].get("modLoaders", [])
            for ml in loaders:
                lid = ml.get("id", "").lower()
                if "forge" in lid:
                    return "forge"
                if "fabric" in lid:
                    return "fabric"
                if "quilt" in lid:
                    return "quilt"
                if "neoforge" in lid:
                    return "neoforge"
        # fallback: 看 mods/ 里有没有 loader 的 core jar
        mods_dir = self.minecraft_dir / "mods"
        if mods_dir.exists():
            for jar in mods_dir.glob("*fabric*loader*.jar"):
                return "fabric"
            for jar in mods_dir.glob("*quilt*loader*.jar"):
                return "quilt"
        return "vanilla"

    @property
    def loader_id(self) -> Optional[str]:
        """完整 loader ID，如 forge-47.4.20"""
        if self.manifest and "minecraft" in self.manifest:
            loaders = self.manifest["minecraft"].get("modLoaders", [])
            for ml in loaders:
                if ml.get("primary"):
                    return ml.get("id")
        return None


@dataclass
class CoreFileEntry:
    """一个需要打包的核心 jar / assets 文件"""
    # 相对于 .BakaXL/minecraft/ 的目标路径（导入时要恢复到这里）
    target_rel: str
    # 在 zip 内部的路径
    zip_inner: str
    # 源文件路径（导出时读取）
    source_path: Optional[Path] = None


# ---------------------------------------------------------------------------
# 发现实例
# ---------------------------------------------------------------------------

def list_instances(bxl: BakaXLPaths) -> list[Instance]:
    """列出所有 BakaXL 实例"""
    results: list[Instance] = []
    if not bxl.instances.exists():
        return results
    for d in sorted(bxl.instances.iterdir()):
        if not d.is_dir():
            continue
        mc_dir = d / ".minecraft"
        # 没有 .minecraft/ 的跳过（损坏/半成品实例）
        if not mc_dir.exists():
            continue
        manifest_path = d / "manifest.json"
        package_info = d / "package.info"
        playtime = d / "playtime-stats.json"
        results.append(Instance(
            name=d.name,
            dir=d,
            minecraft_dir=mc_dir,
            manifest=json.loads(manifest_path.read_text(encoding="utf-8"))
                if manifest_path.exists() else None,
            package_info=package_info if package_info.exists() else None,
            playtime_stats=playtime if playtime.exists() else None,
        ))
    return results


# ---------------------------------------------------------------------------
# 依赖链解析（精准提取）
# ---------------------------------------------------------------------------

def _is_current_os(rule: dict) -> bool:
    """判断一条 download rule 是否适用于当前 Windows 系统"""
    action = rule.get("action", "allow")
    os_info = rule.get("os")
    if os_info:
        name = os_info.get("name", "")
        if platform.system() != "Windows":
            return False
        if name not in ("windows", "win32", "win64"):
            # allow on osx but we're on windows → 不适用
            if action == "allow":
                return False
            # disallow on osx but we're on windows → 继续看 features
        elif action == "disallow":
            return False  # disallow on windows = 不适用
    # features 规则（is_demo_user 之类），我们一律视为不匹配（导出时只拿静态文件）
    if "features" in rule:
        if action == "allow":
            return False  # 需要特定 feature 才能用，导出时不拿
    return True


def _library_applies(lib: dict) -> bool:
    """判断一个 version.json 里的 library 条目适用于当前 Windows"""
    rules = lib.get("rules", [])
    if not rules:
        return True  # 无规则 → 全平台适用
    allowed = False
    for r in rules:
        if r.get("action") == "allow" and _is_current_os(r):
            allowed = True
        if r.get("action") == "disallow" and _is_current_os(r):
            return False
    return allowed


def _maven_to_jar_path(coord: str) -> str:
    """
    把 Maven 坐标转成 libraries/ 下的相对路径。
    格式：group:artifact:version[:classifier][@extension]
    例如：
      com.google.guava:guava:31.1-jre
        → com/google/guava/guava/31.1-jre/guava-31.1-jre.jar
      net.minecraftforge:fmlloader:1.20.1-47.4.20
        → net/minecraftforge/fmlloader/1.20.1-47.4.20/fmlloader-1.20.1-47.4.20.jar
      net.minecraftforge:mergetool:1.1.5:api
        → net/minecraftforge/mergetool/1.1.5/mergetool-1.1.5-api.jar
    """
    coord = coord.split("@")[0]  # 去掉 @zip 之类的后缀
    parts = coord.split(":")
    if len(parts) < 3:
        return ""
    group, artifact, version = parts[0], parts[1], parts[2]
    classifier = parts[3] if len(parts) > 3 else ""
    group_path = group.replace(".", "/")
    jar_name = f"{artifact}-{version}"
    if classifier:
        jar_name += f"-{classifier}"
    jar_name += ".jar"
    return f"{group_path}/{artifact}/{version}/{jar_name}"


def _lib_to_target_rels(lib: dict) -> list[str]:
    """
    从 version.json 的一条 library 条目推断它在 libraries/ 下的相对路径列表。
    优先用 downloads.artifact.path，缺失则从 name（Maven 坐标）推断。
    同时收集 natives-windows classifier。
    """
    results: list[str] = []

    # artifact
    artifact = lib.get("downloads", {}).get("artifact", {})
    if artifact.get("path"):
        results.append(artifact["path"])
    else:
        # 从 Maven 坐标推断
        name = lib.get("name", "")
        inferred = _maven_to_jar_path(name)
        if inferred:
            results.append(inferred)

    # natives-windows classifier
    classifies = lib.get("downloads", {}).get("classifiers", {})
    # 兼容 BakaXL 可能用的 classifies 拼写
    if not classifies:
        classifies = lib.get("downloads", {}).get("classifies", {})
    native = classifies.get("natives-windows")
    if native and native.get("path"):
        results.append(native["path"])

    return results


def _find_loader_version_json(bxl: BakaXLPaths, mc_ver: str, loader_id: str, loader_type: str) -> Optional[Path]:
    """
    定位 loader 自己的 version.json。
    Forge:   meta/net.minecraftforge/<loader_ver>.json
    Fabric:  meta/net.fabricmc.fabric-loader/<ver>.json
    Quilt:   meta/org.quiltmc.quilt-loader/<ver>.json
    NeoForge: meta/net.neoforged/<ver>.json
    """
    if loader_type == "vanilla" or not loader_id:
        return None

    # loader_id 格式: "forge-47.4.20", "fabric-0.15.3", "neoforge-21.1.93"
    parts = loader_id.split("-", 1)
    loader_ver = parts[1] if len(parts) > 1 else loader_id

    candidates: list[Path] = []

    if loader_type == "forge":
        forge_meta = bxl.meta / "net.minecraftforge"
        if forge_meta.exists():
            candidates.append(forge_meta / f"{loader_ver}.json")
            # 也试试带 MC 前缀的
            candidates.append(forge_meta / f"{mc_ver}-{loader_ver}.json")

    elif loader_type == "fabric":
        fabric_meta = bxl.meta / "net.fabricmc.fabric-loader"
        if fabric_meta.exists():
            candidates.append(fabric_meta / f"{loader_ver}.json")

    elif loader_type == "quilt":
        quilt_meta = bxl.meta / "org.quiltmc.quilt-loader"
        if quilt_meta.exists():
            candidates.append(quilt_meta / f"{loader_ver}.json")

    elif loader_type == "neoforge":
        neo_meta = bxl.meta / "net.neoforged"
        if neo_meta.exists():
            candidates.append(neo_meta / f"{loader_ver}.json")
            candidates.append(neo_meta / f"{mc_ver}-{loader_ver}.json")

    for c in candidates:
        if c.exists():
            return c
    return None


def _collect_version_json_recursive(
    bxl: BakaXLPaths,
    version_json_path: Path,
    core_files: list[CoreFileEntry],
    seen_targets: set[str],
    visited: set[str],
    report: Callable[[str], None],
):
    """
    递归解析 version.json（含 inheritsFrom 链），收集所有 libraries jar。
    """
    resolved = str(version_json_path.resolve())
    if resolved in visited:
        return
    visited.add(resolved)

    if not version_json_path.exists():
        report(f"  version.json 不存在: {version_json_path.name}")
        return

    try:
        vj = json.loads(version_json_path.read_text(encoding="utf-8"))
    except Exception as e:
        report(f"  version.json 解析失败: {e}")
        return

    vj_id = vj.get("id", version_json_path.stem)
    report(f"  解析 {vj_id} ({len(vj.get('libraries', []))} 条 libraries)...")

    # 1. 收集 libraries 数组中的 jar
    for lib in vj.get("libraries", []):
        if not _library_applies(lib):
            continue
        for rel in _lib_to_target_rels(lib):
            _add_if_exists(bxl, core_files, seen_targets, "libraries/" + rel, lib.get("name", "?"))

    # 2. MC client jar（只有原版 version.json 有 downloads.client）
    client_dl = vj.get("downloads", {}).get("client")
    if client_dl:
        # 优先用 path 字段（如果有）
        if client_dl.get("path"):
            _add_if_exists(bxl, core_files, seen_targets,
                           "libraries/" + client_dl["path"], "MC client jar")
        else:
            # 从磁盘扫描：libraries/com/mojang/minecraft/<ver>/minecraft-<ver>-client.jar
            mc_ver = vj.get("id", "")
            client_dir = bxl.libraries / "com" / "mojang" / "minecraft"
            if client_dir.exists():
                for ver_dir in client_dir.iterdir():
                    if ver_dir.is_dir():
                        for jar in ver_dir.glob("minecraft-*-client.jar"):
                            rel = jar.relative_to(bxl.minecraft).as_posix()
                            _add_if_exists(bxl, core_files, seen_targets, rel, f"MC client jar ({ver_dir.name})")

    # 3. assets index json
    asset_index = vj.get("assetIndex", {})
    if asset_index.get("id"):
        _add_if_exists(bxl, core_files, seen_targets,
                       f"assets/indexes/{asset_index['id']}.json", "assets index")
        # 同时收集 assets objects
        _collect_assets_objects(bxl, asset_index["id"], core_files, seen_targets, report)

    # 4. Forge 处理器产物（client slim/extra/srg jar）
    _collect_forge_processor_outputs(bxl, core_files, seen_targets)

    # 5. 递归处理 inheritsFrom
    inherits = vj.get("inheritsFrom")
    if inherits:
        parent_path = bxl.meta / META_MC_DIR / f"{inherits}.json"
        if parent_path.exists():
            report(f"  继承自 {inherits}，继续解析...")
            _collect_version_json_recursive(bxl, parent_path, core_files, seen_targets, visited, report)


def _collect_assets_objects(
    bxl: BakaXLPaths,
    index_id: str,
    core_files: list[CoreFileEntry],
    seen: set[str],
    report: Callable[[str], None],
):
    """
    收集 assets/objects/ 下的资源文件。
    先读 assets/indexes/<id>.json，按哈希表收集 assets/objects/<前两位>/<完整哈希>。
    """
    index_path = bxl.assets / "indexes" / f"{index_id}.json"
    if not index_path.exists():
        report(f"  assets index 不存在: {index_id}.json")
        return

    try:
        idx = json.loads(index_path.read_text(encoding="utf-8"))
    except Exception:
        return

    objects = idx.get("objects", {})
    count = 0
    for name, info in objects.items():
        h = info.get("hash", "")
        if len(h) >= 2:
            obj_path = bxl.assets / "objects" / h[:2] / h
            if obj_path.exists():
                rel = obj_path.relative_to(bxl.minecraft).as_posix()
                _add_if_exists(bxl, core_files, seen, rel, f"asset: {name}")
                count += 1
    report(f"  assets objects: {count}/{len(objects)} 个文件")


def _collect_forge_processor_outputs(
    bxl: BakaXLPaths,
    core_files: list[CoreFileEntry],
    seen: set[str],
):
    """
    收集 Forge 安装处理器生成的产物 jar。
    这些在 libraries/net/minecraft/client/<mcver>-<timestamp>/ 下：
      client-*-slim.jar, client-*-extra.jar, client-*-srg.jar
    """
    client_base = bxl.libraries / "net" / "minecraft" / "client"
    if not client_base.exists():
        return
    for ver_dir in client_base.iterdir():
        if not ver_dir.is_dir():
            continue
        for jar in ver_dir.glob("client-*.jar"):
            rel = jar.relative_to(bxl.minecraft).as_posix()
            _add_if_exists(bxl, core_files, seen, rel, f"Forge processor: {jar.name}")


def collect_core_files(
    bxl: BakaXLPaths,
    instance: Instance,
    progress: Optional[Callable[[int, int, str], None]] = None,
) -> list[CoreFileEntry]:
    """
    从 instance 的 MC 版本 + loader 信息出发，精准收集所有需要打包的核心文件。

    策略：
    1. 找到 loader 的 version.json（如果有），递归解析 inheritsFrom 链
    2. 如果没有 loader，直接解析 MC 原版的 version.json
    3. 每条 library 从 Maven 坐标推断 jar 路径
    4. 收集 MC client jar、assets index + objects、Forge 处理器产物
    """
    steps: list[str] = []

    def _report(msg: str):
        steps.append(msg)
        if progress:
            progress(len(steps), len(steps), msg)

    core_files: list[CoreFileEntry] = []
    seen_targets: set[str] = set()
    visited: set[str] = set()

    # ---------- 1. 确定 MC 版本 ----------
    mc_ver = instance.mc_version
    if not mc_ver:
        _report(f"实例 {instance.name} 无 manifest.json，尝试扫描推断版本...")
        if (bxl.meta / META_MC_DIR).exists():
            versions = sorted(p.stem for p in (bxl.meta / META_MC_DIR).iterdir() if p.suffix == ".json")
            if versions:
                mc_ver = versions[-1]

    if not mc_ver:
        _report("无法确定 MC 版本，跳过核心打包")
        return core_files

    # ---------- 2. 定位入口 version.json ----------
    loader_id = instance.loader_id
    loader_type = instance.mod_loader

    # 优先从 loader 的 version.json 开始（它会 inheritsFrom MC 原版）
    entry_json = None
    if loader_type != "vanilla" and loader_id:
        entry_json = _find_loader_version_json(bxl, mc_ver, loader_id, loader_type)
        if entry_json:
            _report(f"找到 {loader_type} version.json: {entry_json.name}")

    # 没有 loader 或找不到 loader json，直接用 MC 原版
    if not entry_json:
        entry_json = bxl.meta / META_MC_DIR / f"{mc_ver}.json"

    if not entry_json.exists():
        _report(f"version.json 不存在: {entry_json}")
        return core_files

    # ---------- 3. 递归收集 ----------
    _report(f"开始解析依赖链（MC {mc_ver}, loader={loader_type}）...")
    _collect_version_json_recursive(bxl, entry_json, core_files, seen_targets, visited, _report)

    # ---------- 4. 额外兜底：扫描 natives 目录 ----------
    natives_dir = bxl.natives
    if natives_dir.exists():
        for dll in natives_dir.rglob("*.dll"):
            rel = dll.relative_to(bxl.minecraft).as_posix()
            _add_if_exists(bxl, core_files, seen_targets, rel, f"native: {dll.name}")

    _report(f"核心文件总计 {len(core_files)} 个")
    return core_files


def _add_if_exists(
    bxl: BakaXLPaths,
    core_files: list[CoreFileEntry],
    seen: set[str],
    target_rel: str,  # 相对于 .BakaXL/minecraft/
    desc: str = "",
):
    """如果文件存在且未重复，加入收集列表"""
    if target_rel in seen:
        return
    seen.add(target_rel)
    full_path = bxl.minecraft / target_rel
    if not full_path.exists():
        return
    zip_inner = "_core/" + target_rel.replace("\\", "/")
    core_files.append(CoreFileEntry(
        target_rel=target_rel,
        zip_inner=zip_inner,
        source_path=full_path,
    ))


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------

def export_instance(
    instance: Instance,
    output_zip: Path,
    bxl: BakaXLPaths,
    progress: Optional[Callable[[int, int, str], None]] = None,
    progress_core: Optional[Callable[[int, int, str], None]] = None,
) -> tuple[int, int]:
    """
    导出一个实例到 zip。

    返回 (实例独有文件数, 核心文件数)
    """
    total_inst = _count_instance_files(instance)
    core_files = collect_core_files(bxl, instance, progress_core)

    with zipfile.ZipFile(output_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        # --- 1. 打包实例独有文件 ---
        idx = 0
        for file_path in _iter_instance_files(instance):
            idx += 1
            # zip 内相对路径（从 instance.dir 起算）
            arcname = file_path.relative_to(instance.dir).as_posix()
            zf.write(file_path, arcname)
            if progress:
                progress(idx, total_inst + len(core_files),
                         f"实例文件 {idx}/{total_inst}: {arcname}")

        # --- 1b. 打包实例根目录元数据（manifest.json / package.info / playtime-stats.json） ---
        for meta_name in ("manifest.json", "package.info", "playtime-stats.json"):
            meta_path = instance.dir / meta_name
            if meta_path.exists():
                zf.write(meta_path, meta_name)
                if progress:
                    progress(min(idx + 1, total_inst), total_inst + len(core_files),
                             f"实例元数据: {meta_name}")

        # --- 2. 打包核心文件 ---
        for jdx, entry in enumerate(core_files):
            if entry.source_path and entry.source_path.exists():
                zf.write(entry.source_path, entry.zip_inner)
                if progress:
                    progress(total_inst + jdx + 1, total_inst + len(core_files),
                             f"核心文件 {jdx + 1}/{len(core_files)}: {entry.target_rel}")

        # --- 3. 写 _manifest.json ---
        manifest = {
            "tool": "BakaXL Instance Migrator",
            "toolVersion": TOOL_VERSION,
            "exportedAt": datetime.now(timezone.utc).isoformat(),
            "instanceName": instance.name,
            "mcVersion": instance.mc_version,
            "loaderType": instance.mod_loader,
            "loaderId": instance.loader_id,
            "coreFileCount": len(core_files),
            "instanceFileCount": total_inst,
            "bxlRoot": str(bxl.root),
            "coreEntries": [
                {"zip": e.zip_inner, "target": e.target_rel}
                for e in core_files
            ],
        }
        zf.writestr("_manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))

    return total_inst, len(core_files)


def _count_instance_files(instance: Instance) -> int:
    mc = instance.minecraft_dir
    if not mc.exists():
        return 0
    n = 0
    for p in _iter_instance_files(instance):
        n += 1
    # 加上 dir 根下的文件（manifest.json, package.info, playtime-stats.json）
    for name in ("manifest.json", "package.info", "playtime-stats.json"):
        if (instance.dir / name).exists():
            n += 1
    return n


def _iter_instance_files(instance: Instance):
    """迭代实例 .minecraft/ 下所有要打包的文件（排除日志/缓存/锁）"""
    mc = instance.minecraft_dir
    if not mc.exists():
        return
    for root, dirs, files in os.walk(mc):
        # 就地修改 dirs 来排除
        dirs[:] = [d for d in dirs if d not in INSTANCE_EXCLUDES]
        for fname in files:
            if fname in INSTANCE_EXCLUDES:
                continue
            if fname.endswith(".lock"):
                continue
            yield Path(root) / fname


# ---------------------------------------------------------------------------
# 导入
# ---------------------------------------------------------------------------

class ImportConflict(Exception):
    """实例名冲突时抛出的异常，带 choices 让 GUI 处理"""
    def __init__(self, name: str, existing_dir: Path):
        self.name = name
        self.existing_dir = existing_dir


def import_instance(
    zip_path: Path,
    target_name: Optional[str],
    bxl: BakaXLPaths,
    conflict_action: str = "ask",  # "overwrite" | "rename" | "skip"
    renamed_name: Optional[str] = None,
    progress: Optional[Callable[[int, int, str], None]] = None,
) -> tuple[str, int, int]:
    """
    从 zip 导入实例。

    :param target_name: 导入后的实例名。None = 用 zip 里 _manifest.json 的 instanceName
    :param conflict_action: 若同名已存在怎么处理
    :param renamed_name: conflict_action=rename 时使用的名字
    :return: (最终实例名, 实例文件数, 核心文件数)
    """
    # --- 1. 读取 zip 元数据 ---
    with zipfile.ZipFile(zip_path, "r") as zf:
        manifest = None
        if "_manifest.json" in zf.namelist():
            manifest = json.loads(zf.read("_manifest.json").decode("utf-8"))

        effective_name = target_name or (manifest.get("instanceName") if manifest else None)
        if not effective_name:
            # 用 zip 文件名去后缀
            effective_name = zip_path.stem

        # --- 2. 冲突检查 ---
        target_dir = bxl.instances / effective_name
        if target_dir.exists():
            if conflict_action == "ask":
                raise ImportConflict(effective_name, target_dir)
            if conflict_action == "skip":
                raise ImportConflict(effective_name, target_dir)
            if conflict_action == "overwrite":
                shutil.rmtree(target_dir)
            elif conflict_action == "rename":
                effective_name = renamed_name or f"{effective_name}_导入"
                target_dir = bxl.instances / effective_name
                # 如果还是冲突，加数字后缀
                counter = 1
                while target_dir.exists():
                    counter += 1
                    target_dir = bxl.instances / f"{effective_name}_{counter}"

        # --- 3. 解压实例文件到 instances/<name>/ ---
        # zip 里的文件结构：.minecraft/xxx、manifest.json、_manifest.json、_core/xxx
        total = len(zf.namelist())
        inst_count = 0
        core_count = 0

        for idx, info in enumerate(zf.infolist()):
            arcname = info.filename
            if arcname == "_manifest.json":
                continue  # 不写入实例目录
            if arcname.endswith("/"):
                continue  # 跳过目录条目

            # 实例文件 → instances/<name>/
            if arcname.startswith("_core/"):
                # 核心文件 → .BakaXL/minecraft/<target_rel>
                target_rel = arcname[len("_core/"):]  # 去掉 _core/ 前缀
                dest = bxl.minecraft / target_rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(dest, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                core_count += 1
                if progress:
                    progress(idx + 1, total, f"核心恢复 {core_count}: {target_rel}")
            else:
                dest = target_dir / arcname
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(dest, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                inst_count += 1
                if progress:
                    progress(idx + 1, total, f"实例恢复 {inst_count}: {arcname}")

    return effective_name, inst_count, core_count


# ---------------------------------------------------------------------------
# 便捷 API
# ---------------------------------------------------------------------------

def discover_and_list() -> tuple[BakaXLPaths, list[Instance]]:
    """一键发现 + 列实例"""
    bxl = BakaXLPaths.discover()
    instances = list_instances(bxl)
    return bxl, instances
