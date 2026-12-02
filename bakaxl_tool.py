"""
BakaXL v4 实例打包/迁移工具 — 核心逻辑模块

职责：
1. 自动发现 BakaXL 数据目录
2. 列出所有实例
3. 依据 package.info 的 components / CurseForge manifest / 目录兜底识别 MC 版本与 loader
4. 解析 loader 的 meta version.json（forge / neoforge / fabric / quilt 统一处理）
5. 导出：实例独有文件 + 核心依赖 + meta 版本描述 → zip，并生成缺失清单
6. 导入：zip → 恢复实例 + 核心文件 + meta，并做自检回写 installState

zip 内部结构（扁平）：
  ├── _manifest.json          # 本工具生成的元数据（工具版本、MC 版本、loader、complete/missing）
  ├── manifest.json           # BakaXL 原有的 CurseForge 格式 manifest（如果实例有）
  ├── package.info            # BakaXL 实例元信息（如果实例有）
  ├── playtime-stats.json     # 游戏时长统计（如果实例有）
  ├── .minecraft/             # 实例独有文件（mods, config, saves, resourcepacks, options.txt, ...）
  └── _core/                  # 核心依赖
      ├── meta/<uid>/<ver>.json   # 版本描述（BakaXL 启动必需）
      ├── libraries/...           # MC client jar + loader + 第三方库
      ├── assets/...              # assets index / objects / log_configs
      └── natives/<uuid>/...      # 该实例专属的原生库

导入时：
  .minecraft/ → instances/<名字>/.minecraft/
  _core/*     → .BakaXL/minecraft/*
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional


# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

TOOL_VERSION = "1.2.0"

# 需要从实例 .minecraft/ 中排除的目录/文件（纯缓存、日志、进程锁）
INSTANCE_EXCLUDES = {
    "logs", "downloads", "crash-reports", "screenshots",
    "telemetry", "session.lock", ".fabric",
}

# BakaXL 数据目录名（v4 开始统一叫 .BakaXL）
BAKAXL_DIR_NAME = ".BakaXL"

# 原版 meta 命名空间
META_MC_DIR = "net.minecraft"

# loader 类型 → meta 命名空间（版本号一律不硬编码，从实例元数据里读）
LOADER_NAMESPACES: dict[str, tuple[str, ...]] = {
    "forge": ("net.minecraftforge",),
    "neoforge": ("net.neoforged",),
    "fabric": ("net.fabricmc.fabric-loader",),
    "quilt": ("org.quiltmc.quilt-loader",),
}

# loader 兜底收集时允许的库路径前缀（避免把无关目录当成 loader 库）
LOADER_LIB_PREFIXES: dict[str, tuple[str, ...]] = {
    "forge": ("net/minecraftforge/", "cpw/mods/", "de/oceanlabs/"),
    "neoforge": ("net/neoforged/", "cpw/mods/"),
    "fabric": ("net/fabricmc/",),
    "quilt": ("org/quiltmc/",),
}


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
    meta: Path                # minecraft / meta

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
                return cls.from_root(root)
        raise FileNotFoundError(
            "找不到 BakaXL 数据目录。请确认你已经安装并至少启动过一次 BakaXL v4，"
            f"或手动指定路径。已检查：{[str(c) for c in candidates]}"
        )

    @classmethod
    def from_root(cls, root: Path) -> "BakaXLPaths":
        """用一个已知的 .BakaXL 根目录构造路径集合（测试/手动指定时使用）"""
        root = Path(root)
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


@dataclass
class Instance:
    """一个 BakaXL 实例"""
    name: str
    dir: Path                   # instances / 名字
    minecraft_dir: Path         # dir / .minecraft
    manifest: Optional[dict]    # manifest.json (CurseForge 格式，可能不存在)
    package_info: Optional[Path]  # package.info (BakaXL 内部标记)
    playtime_stats: Optional[Path]
    package_info_data: Optional[dict] = None  # package.info 的已解析内容

    # ----------------------------- 基础信息 -----------------------------

    @property
    def components(self) -> list[dict]:
        """package.info 里声明的组件（net.minecraft + loader）"""
        data = self.package_info_data
        if not data:
            return []
        comps = data.get("components")
        if isinstance(comps, list):
            return [c for c in comps if isinstance(c, dict)]
        return []

    @property
    def mc_version(self) -> Optional[str]:
        """优先 components → manifest → package.info 顶层字段"""
        for c in self.components:
            if (c.get("uid") or "").lower() == META_MC_DIR:
                ver = c.get("version")
                if ver:
                    return str(ver)
        if self.manifest and "minecraft" in self.manifest:
            ver = self.manifest["minecraft"].get("version")
            if ver:
                return str(ver)
        if self.package_info_data:
            ver = (self.package_info_data.get("minecraftVersion")
                   or self.package_info_data.get("gameVersion"))
            if ver:
                return str(ver)
        return None

    @property
    def _component_loader(self) -> Optional[tuple[str, Optional[str]]]:
        for c in self.components:
            uid = (c.get("uid") or "").lower()
            if uid == META_MC_DIR:
                continue
            kind = _loader_kind_from_text(uid)
            if kind:
                ver = c.get("version")
                return kind, (str(ver) if ver else None)
        return None

    @property
    def _manifest_loader(self) -> Optional[tuple[str, Optional[str]]]:
        if not self.manifest or "minecraft" not in self.manifest:
            return None
        loaders = self.manifest["minecraft"].get("modLoaders") or []
        primary = None
        for ml in loaders:
            if ml.get("primary"):
                primary = ml
                break
        if primary is None and loaders:
            primary = loaders[0]
        if not primary:
            return None
        lid = str(primary.get("id") or "")
        kind = _loader_kind_from_text(lid)
        if not kind:
            return None
        return kind, _version_from_loader_id(lid, kind)

    @property
    def _install_request_loader(self) -> Optional[tuple[str, Optional[str]]]:
        data = self.package_info_data or {}
        req = data.get("installRequest") or {}
        loader = req.get("loader") or {}
        kind = _loader_kind_from_text(str(loader.get("kind") or ""))
        if not kind:
            return None
        ver = loader.get("version")
        return kind, (str(ver) if ver else None)

    @property
    def _mods_loader(self) -> Optional[tuple[str, Optional[str]]]:
        mods_dir = self.minecraft_dir / "mods"
        if not mods_dir.is_dir():
            return None
        for jar in mods_dir.glob("*.jar"):
            name = jar.name.lower()
            if "quilt-loader" in name or "quilt_loader" in name:
                return "quilt", None
            if "fabric-loader" in name or "fabric_loader" in name:
                return "fabric", None
        return None

    @property
    def loader_kind_and_version(self) -> tuple[str, Optional[str]]:
        """
        loader 识别顺序：
          package.info components → CurseForge manifest.modLoaders
          → installRequest.loader → mods/ 里的 loader core jar → 原版
        """
        for hit in (self._component_loader, self._manifest_loader,
                    self._install_request_loader, self._mods_loader):
            if hit:
                return hit
        return "vanilla", None

    @property
    def mod_loader(self) -> str:
        """返回 mod loader 类型（forge / neoforge / fabric / quilt / vanilla）"""
        return self.loader_kind_and_version[0]

    @property
    def loader_version(self) -> Optional[str]:
        """loader 版本号（如 forge 64.1.6 / fabric 0.15.3），原版为 None"""
        return self.loader_kind_and_version[1]

    @property
    def loader_id(self) -> Optional[str]:
        """完整 loader ID，如 forge-47.4.20；原版为 None"""
        kind, ver = self.loader_kind_and_version
        if kind == "vanilla":
            return None
        return f"{kind}-{ver}" if ver else kind


@dataclass
class CoreFileEntry:
    """一个需要打包的核心 jar / assets / meta 文件"""
    # 相对于 .BakaXL/minecraft/ 的目标路径（导入时要恢复到这里）
    target_rel: str
    # 在 zip 内部的路径
    zip_inner: str
    # 源文件路径（导出时读取）
    source_path: Optional[Path] = None
    # 本地缺失时的官方下载信息（仅导出阶段使用，不修改源机文件）
    download_url: Optional[str] = None
    sha1: Optional[str] = None
    size: Optional[int] = None
    # 可选文件下载失败只警告，不影响 complete（目前仅 log_configs）
    optional: bool = False


@dataclass
class CorePlan:
    """核心依赖收集结果"""
    entries: list[CoreFileEntry] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    mc_version: Optional[str] = None
    loader_type: str = "vanilla"
    loader_version: Optional[str] = None
    seen: set[str] = field(default_factory=set, repr=False)
    temp_dirs: list[Path] = field(default_factory=list, repr=False)
    _missing_set: set[str] = field(default_factory=set, repr=False)

    def cleanup(self):
        """清理导出阶段生成的临时 Forge processor 文件。"""
        while self.temp_dirs:
            shutil.rmtree(self.temp_dirs.pop(), ignore_errors=True)

    def __del__(self):
        try:
            self.cleanup()
        except Exception:
            pass

    def add_missing(self, text: str):
        if text not in self._missing_set:
            self._missing_set.add(text)
            self.missing.append(text)

    def add_warning(self, text: str):
        if text not in self.warnings:
            self.warnings.append(text)


@dataclass
class ExportResult:
    """导出结果（GUI 用来展示缺失清单）"""
    instance_files: int
    core_files: int
    complete: bool
    missing: list[str]
    warnings: list[str]
    downloaded_files: int = 0


@dataclass
class ImportResult:
    """导入 + 自检结果"""
    name: str
    instance_files: int
    core_files: int
    complete: bool
    missing: list[str]
    warnings: list[str]


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _read_json(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _loader_kind_from_text(text: str) -> Optional[str]:
    """从 uid / manifest loader id / installRequest.kind 中识别 loader 类型"""
    t = (text or "").lower()
    if not t:
        return None
    if "neoforge" in t or "neoforged" in t:
        return "neoforge"
    if "minecraftforge" in t or "forge" in t:
        return "forge"
    if "quilt" in t:
        return "quilt"
    if "fabric" in t:
        return "fabric"
    return None


def _version_from_loader_id(loader_id: str, kind: str) -> Optional[str]:
    """从 forge-47.4.20 / fabric-0.15.3 / net.minecraftforge:forge:1.20.1-47.4.20 提取版本"""
    text = (loader_id or "").strip()
    if ":" in text:
        tail = text.rsplit(":", 1)[-1].strip()
        if tail:
            return tail
    low = text.lower()
    for token in (kind, kind + "loader", "minecraft" + kind):
        idx = low.find(token)
        if idx >= 0:
            tail = text[idx + len(token):].lstrip("-_: ")
            if tail:
                return tail
    return None


def _dedup(items):
    out = []
    seen = set()
    for it in items:
        if it and it not in seen:
            seen.add(it)
            out.append(it)
    return out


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
            manifest=_read_json(manifest_path) if manifest_path.exists() else None,
            package_info=package_info if package_info.exists() else None,
            playtime_stats=playtime if playtime.exists() else None,
            package_info_data=_read_json(package_info) if package_info.exists() else None,
        ))
    return results


# ---------------------------------------------------------------------------
# 依赖链解析（精准提取）
# ---------------------------------------------------------------------------

def _is_current_os(rule: dict) -> bool:
    """判断一条 download rule 是否匹配当前 Windows 系统"""
    os_info = rule.get("os")
    if os_info:
        if platform.system() != "Windows":
            return False
        name = (os_info.get("name") or "").lower()
        if name not in ("windows", "win32", "win64"):
            return False
    # features 规则（is_demo_user / has_custom_resolution 等），导出只拿静态文件
    if "features" in rule:
        return False
    return True


def _library_applies(lib: dict) -> bool:
    """判断一个 version.json 里的 library 条目适用于当前 Windows"""
    rules = lib.get("rules")
    if not rules:
        return True
    allowed = False
    for r in rules:
        if not _is_current_os(r):
            continue
        if r.get("action", "allow") == "allow":
            allowed = True
        else:
            return False
    return allowed


def _maven_to_jar_path(coord: str) -> str:
    """
    把 Maven 坐标转成 libraries/ 下的相对路径。
    格式：group:artifact:version[:classifier][@extension]
    """
    coord = (coord or "").strip()
    if not coord:
        return ""
    ext = "jar"
    if "@" in coord:
        coord, ext = coord.rsplit("@", 1)
    parts = coord.split(":")
    if len(parts) < 3:
        return ""
    group, artifact, version = parts[0], parts[1], parts[2]
    classifier = parts[3] if len(parts) > 3 else ""
    group_path = group.replace(".", "/")
    jar_name = f"{artifact}-{version}"
    if classifier:
        jar_name += f"-{classifier}"
    jar_name += f".{ext or 'jar'}"
    return f"{group_path}/{artifact}/{version}/{jar_name}"


def _lib_to_core_specs(lib: dict) -> list[tuple[str, dict]]:
    """返回 (libraries 相对路径, 官方下载信息)，包含 Windows natives classifier。"""
    results: list[tuple[str, dict]] = []
    downloads = lib.get("downloads") or {}

    artifact = downloads.get("artifact") or {}
    classifiers = downloads.get("classifiers") or downloads.get("classifies") or {}
    if artifact.get("path"):
        results.append((artifact["path"], artifact))
    elif not classifiers:
        # 没有 downloads.classifiers 才从 Maven 坐标推断主 jar。
        # 旧版 jinput-platform 等只有 natives，没有主 jar，不能凭空补路径。
        inferred = _maven_to_jar_path(lib.get("name", ""))
        if inferred:
            results.append((inferred, {}))

    if platform.system() == "Windows":
        classifiers = downloads.get("classifiers") or downloads.get("classifies") or {}
        natives_map = lib.get("natives") or {}
        keys: list[str] = ["natives-windows"]
        win_key = natives_map.get("windows")
        if win_key:
            keys.append(str(win_key).replace("${arch}", "64"))
        for key in list(classifiers.keys()):
            if str(key).startswith("natives-windows") and key not in keys:
                keys.append(str(key))
        for key in keys:
            info = classifiers.get(key)
            if isinstance(info, dict) and info.get("path"):
                results.append((info["path"], info))

    deduped: list[tuple[str, dict]] = []
    seen: set[str] = set()
    for rel, info in results:
        if rel not in seen:
            seen.add(rel)
            deduped.append((rel, info))
    return deduped


def _lib_to_target_rels(lib: dict) -> list[str]:
    """从 version.json 的一条 library 条目推断 libraries/ 相对路径列表。"""
    return [rel for rel, _ in _lib_to_core_specs(lib)]


def _find_version_json(
    meta_root: Path,
    namespaces: tuple[str, ...],
    mc_ver: Optional[str],
    loader_ver: Optional[str],
) -> Optional[Path]:
    """
    在所有候选命名空间里定位 version.json。
    先按精确文件名匹配，再退化为目录内扫描打分（不硬编码任何版本号）。
    """
    exact: list[Path] = []
    for ns in namespaces:
        ns_dir = meta_root / ns
        names: list[str] = []
        if loader_ver:
            names.append(loader_ver)
            if mc_ver and not loader_ver.lower().startswith(mc_ver.lower()):
                names.append(f"{mc_ver}-{loader_ver}")
            if mc_ver and loader_ver.lower().startswith(mc_ver.lower() + "-"):
                names.append(loader_ver[len(mc_ver) + 1:])
        elif mc_ver:
            names.append(mc_ver)
        for n in _dedup(names):
            exact.append(ns_dir / f"{n}.json")

    for p in exact:
        if p.is_file():
            return p

    # 目录扫描兜底：按 id / inheritsFrom / 文件名里是否含版本号打分
    best: Optional[Path] = None
    best_score = 0
    for ns in namespaces:
        ns_dir = meta_root / ns
        if not ns_dir.is_dir():
            continue
        for p in sorted(ns_dir.glob("*.json")):
            vj = _read_json(p)
            if vj is None:
                continue
            name = p.stem
            vid = str(vj.get("id") or "")
            inherits = str(vj.get("inheritsFrom") or "")
            score = 0
            if loader_ver:
                lv = loader_ver.lower()
                if name.lower() == lv:
                    score += 6
                elif lv in name.lower() or lv in vid.lower():
                    score += 3
            if mc_ver:
                mv = mc_ver.lower()
                if inherits.lower() == mv:
                    score += 2
                if name.lower().startswith(mv) or mv in vid.lower():
                    score += 1
            if score > best_score:
                best, best_score = p, score
    return best


def _add_core_file(
    plan: CorePlan,
    bxl: BakaXLPaths,
    rel: str,
    download: Optional[dict] = None,
    allow_download: bool = False,
    optional: bool = False,
    source_path: Optional[Path] = None,
) -> bool:
    """把 minecraft/<rel> 加入打包列表；不存在则记入缺失清单。

    仅当 allow_download=True（导出阶段）且 meta 提供官方 URL 时，
    才生成待下载条目；导入自检不会因此误判为完整。
    """
    rel = rel.replace("\\", "/")
    if rel in plan.seen:
        return True
    full = source_path if source_path is not None else bxl.minecraft / rel
    if full.is_file():
        source: Optional[Path] = full
        download_url = None
    elif allow_download and download and download.get("url"):
        source = None
        download_url = str(download["url"])
    else:
        plan.add_missing(rel)
        return False
    plan.seen.add(rel)
    size = download.get("size") if download else None
    plan.entries.append(CoreFileEntry(
        target_rel=rel,
        zip_inner="_core/" + rel,
        source_path=source,
        download_url=download_url,
        sha1=str(download.get("sha1")) if download and download.get("sha1") else None,
        size=int(size) if size is not None else None,
        optional=optional,
    ))
    return True


def _probe_url(url: str, timeout: int = 15) -> int:
    """HEAD 探测 URL 可用性，返回 HTTP 状态码；网络异常返回 -1。"""
    req = urllib.request.Request(
        url,
        method="HEAD",
        headers={"User-Agent": f"BakaXL-Instance-Migrator/{TOOL_VERSION}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status
    except Exception as exc:  # 含 HTTPError（有 .code）与网络/超时异常
        code = getattr(exc, "code", None)
        return code if isinstance(code, int) else -1


def _find_processor_java(bxl: BakaXLPaths) -> Path:
    """查找可运行 Forge installer 的 Java 17+，优先使用 Java 17。"""
    executable = "java.exe" if os.name == "nt" else "java"
    candidates: list[Path] = []
    system_java = shutil.which("java")
    if system_java:
        candidates.append(Path(system_java))
    java_root = bxl.root / "java"
    if java_root.is_dir():
        candidates.extend(sorted(java_root.rglob(executable)))

    compatible: list[tuple[int, Path]] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate).lower()
        if key in seen or not candidate.is_file():
            continue
        seen.add(key)
        try:
            proc = subprocess.run(
                [str(candidate), "-version"],
                capture_output=True, text=True, errors="replace", timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        match = re.search(r'version\s+"(?:1\.)?(\d+)', proc.stdout + proc.stderr)
        if not match:
            continue
        major = int(match.group(1))
        if major >= 17:
            compatible.append((major, candidate))

    if not compatible:
        raise RuntimeError("未找到 Java 17+，无法运行 Forge installer；请先在 BakaXL 中安装 Java 17")
    compatible.sort(key=lambda item: (item[0] != 17, item[0], str(item[1])))
    return compatible[0][1]


def _run_forge_processor(
    bxl: BakaXLPaths,
    mc_ver: str,
    loader_ver: str,
    report: Callable[[str], None],
) -> Path:
    """在独立临时目录运行 Forge installer，绝不写入源机 BakaXL 数据。"""
    java = _find_processor_java(bxl)
    mc_ld = f"{mc_ver}-{loader_ver}"
    url = (
        "https://maven.minecraftforge.net/net/minecraftforge/forge/"
        f"{mc_ld}/forge-{mc_ld}-installer.jar"
    )
    temp_root = Path(tempfile.mkdtemp(prefix="bakaxl-forge-processor-"))
    try:
        report(f"下载 Forge installer（{mc_ld}）...")
        entry = CoreFileEntry(target_rel="", zip_inner="", download_url=url)
        installer = temp_root / "forge-installer.jar"
        installer.write_bytes(_download_core_entry(entry))
        if not zipfile.is_zipfile(installer):
            raise RuntimeError("下载的 Forge installer 不是有效 jar 文件")

        client_dir = temp_root / "client"
        client_dir.mkdir()
        # 无 launcher profile 时官方 installer 会拒绝执行 --installClient。
        (client_dir / "launcher_profiles.json").write_text(
            json.dumps({"profiles": {}, "settings": {}, "version": 3}),
            encoding="utf-8",
        )
        report(f"运行 Forge processor 生成反混淆产物（Java: {java}）...")
        proc = subprocess.run(
            [str(java), "-jar", str(installer), "--installClient", str(client_dir)],
            cwd=str(client_dir), stdin=subprocess.DEVNULL,
            capture_output=True, text=True, errors="replace", timeout=900,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if proc.returncode != 0:
            output = (proc.stdout + "\n" + proc.stderr).strip()
            raise RuntimeError(f"Forge installer 退出码 {proc.returncode}: {output[-1500:]}")
        return temp_root
    except Exception:
        shutil.rmtree(temp_root, ignore_errors=True)
        raise


def _collect_forge_processor_files(
    bxl: BakaXLPaths,
    entry_json: Path,
    plan: CorePlan,
    mc_ver: str,
    loader_ver: Optional[str],
    allow_downloads: bool,
    report: Callable[[str], None],
) -> None:
    """收集 Forge installer 生成的 client 反混淆产物和 mcp_config。"""
    mcp_ver: Optional[str] = None
    vj = _read_json(entry_json) or {}
    game_args = (vj.get("arguments") or {}).get("game") or []
    for idx, arg in enumerate(game_args[:-1]):
        if arg == "--fml.mcpVersion":
            mcp_ver = str(game_args[idx + 1])
            break

    if not mcp_ver or not loader_ver:
        # 旧版 Forge 没有这组产物；保留目录兜底收集逻辑。
        client_lib = bxl.libraries / "net" / "minecraft" / "client"
        if client_lib.is_dir():
            for jar in sorted(client_lib.rglob("*.jar")):
                if jar.parent.name.startswith(f"{mc_ver}-"):
                    rel = jar.relative_to(bxl.minecraft).as_posix()
                    _add_core_file(plan, bxl, rel)
                    report(f"收集反混淆 jar: {jar.name}")
        return

    versioned = f"{mc_ver}-{mcp_ver}"
    client_base = f"libraries/net/minecraft/client/{versioned}/client-{versioned}"
    mcp_base = f"libraries/de/oceanlabs/mcp/mcp_config/{versioned}/mcp_config-{versioned}"
    required = [
        f"{client_base}-srg.jar",
        f"{client_base}-slim.jar",
        f"{client_base}-extra.jar",
        f"{mcp_base}.zip",
        f"{mcp_base}-mappings.txt",
    ]

    missing: list[str] = []
    for rel in required:
        if rel in plan.seen:
            continue
        if (bxl.minecraft / rel).is_file():
            _add_core_file(plan, bxl, rel)
            report(f"收集 Forge processor 产物: {Path(rel).name}")
        else:
            missing.append(rel)
    if not missing:
        return

    if not allow_downloads:
        for rel in missing:
            plan.add_missing(rel)
        return

    report(f"源机缺少 {len(missing)} 个 Forge processor 产物，准备在临时目录生成...")
    try:
        temp_root = _run_forge_processor(bxl, mc_ver, loader_ver, report)
    except Exception as exc:
        for rel in missing:
            plan.add_missing(rel)
        plan.add_warning(f"Forge processor 自动生成失败: {exc}")
        return

    plan.temp_dirs.append(temp_root)
    generated = 0
    for rel in missing:
        source = temp_root / "client" / rel
        if _add_core_file(plan, bxl, rel, source_path=source):
            generated += 1
            report(f"收集自动生成的 Forge 产物: {Path(rel).name}")
    if generated != len(missing):
        plan.add_warning(f"Forge installer 已完成，但仍有 {len(missing) - generated} 个预期产物未生成")


def _collect_assets_objects(
    bxl: BakaXLPaths,
    index_id: str,
    plan: CorePlan,
    report: Callable[[str], None],
):
    """收集 assets/objects/ 下的资源文件，统计缺失数量"""
    index_path = bxl.assets / "indexes" / f"{index_id}.json"
    idx = _read_json(index_path) if index_path.exists() else None
    if not idx:
        return
    objects = idx.get("objects") or {}
    missing = 0
    for name, info in objects.items():
        h = str((info or {}).get("hash") or "")
        if len(h) < 2:
            continue
        rel = f"assets/objects/{h[:2]}/{h}"
        if not (bxl.minecraft / rel).is_file():
            missing += 1
        else:
            _add_core_file(plan, bxl, rel)
    if missing:
        plan.add_missing(f"assets/objects（索引 {index_id}，缺失 {missing}/{len(objects)} 个对象）")
    report(f"  assets objects: {len(objects) - missing}/{len(objects)} 个文件")


def _collect_version_chain(
    bxl: BakaXLPaths,
    version_json_path: Path,
    plan: CorePlan,
    visited: set[str],
    report: Callable[[str], None],
    allow_downloads: bool = False,
):
    """
    递归解析 version.json（含 inheritsFrom 链），收集：
    meta 描述文件、libraries、MC client jar、assets、log_configs。
    """
    try:
        key = str(version_json_path.resolve())
    except OSError:
        key = str(version_json_path)
    if key in visited:
        return
    visited.add(key)

    if not version_json_path.is_file():
        plan.add_missing(f"meta/{version_json_path.name}")
        return

    try:
        rel = version_json_path.relative_to(bxl.meta).as_posix()
    except ValueError:
        rel = version_json_path.name

    # 1. 版本描述本身必须打包（BakaXL 启动时读它）
    plan.seen.add(f"meta/{rel}")
    plan.entries.append(CoreFileEntry(
        target_rel=f"meta/{rel}",
        zip_inner="_core/meta/" + rel,
        source_path=version_json_path,
    ))

    vj = _read_json(version_json_path)
    if vj is None:
        plan.add_missing(f"meta/{rel}")
        return

    vj_id = vj.get("id", version_json_path.stem)
    report(f"  解析 {vj_id} ({len(vj.get('libraries') or [])} 条 libraries)...")

    # 2. libraries（严格按当前平台规则过滤，避免跨平台/跨版本）
    for lib in vj.get("libraries") or []:
        if not isinstance(lib, dict) or not _library_applies(lib):
            continue
        for lib_rel, download in _lib_to_core_specs(lib):
            _add_core_file(
                plan, bxl, "libraries/" + lib_rel,
                download=download, allow_download=allow_downloads,
            )

    # 3. MC client jar（仅原版 version.json 有 downloads.client）
    client_dl = (vj.get("downloads") or {}).get("client")
    if client_dl:
        cid = str(vj.get("id") or "")
        if cid:
            _add_core_file(
                plan, bxl,
                f"libraries/com/mojang/minecraft/{cid}/minecraft-{cid}-client.jar",
                download=client_dl, allow_download=allow_downloads,
            )

    # 4. assets index + objects
    asset_index = vj.get("assetIndex") or {}
    if asset_index.get("id"):
        index_rel = f"assets/indexes/{asset_index['id']}.json"
        if _add_core_file(plan, bxl, index_rel):
            _collect_assets_objects(bxl, str(asset_index["id"]), plan, report)

    # 5. log4j 配置（可选；导出时可从官方 URL 补齐，失败只警告）
    log_file = ((vj.get("logging") or {}).get("client") or {}).get("file") or {}
    if log_file.get("id"):
        log_rel = f"assets/log_configs/{log_file['id']}"
        if (bxl.minecraft / log_rel).is_file():
            _add_core_file(plan, bxl, log_rel)
        elif allow_downloads and log_file.get("url"):
            _add_core_file(
                plan, bxl, log_rel,
                download=log_file, allow_download=True, optional=True,
            )
        else:
            plan.add_warning(f"日志配置未在本地找到（可忽略）: {log_rel}")

    # 6. inheritsFrom → 原版 meta
    inherits = vj.get("inheritsFrom")
    if inherits:
        parent = bxl.meta / META_MC_DIR / f"{inherits}.json"
        if not parent.is_file():
            plan.add_missing(f"meta/{META_MC_DIR}/{inherits}.json")
        else:
            report(f"  继承自 {inherits}，继续解析...")
            _collect_version_chain(
                bxl, parent, plan, visited, report, allow_downloads,
            )


def _collect_loader_libs_fallback(
    bxl: BakaXLPaths,
    plan: CorePlan,
    loader_kind: str,
    loader_ver: Optional[str],
    mc_ver: Optional[str],
):
    """
    loader 的 meta json 丢失时的兜底：按版本号目录精确扫描 loader 库。
    只接受路径段等于 loader 版本 / MC-版本 组合的文件，避免误收其他版本。
    """
    if not loader_ver or not bxl.libraries.is_dir():
        return 0
    targets = {loader_ver.lower(), f"{mc_ver}-{loader_ver}".lower()} if mc_ver else {loader_ver.lower()}
    prefixes = LOADER_LIB_PREFIXES.get(loader_kind, ())
    found = 0
    for jar in bxl.libraries.rglob("*.jar"):
        rel = jar.relative_to(bxl.minecraft).as_posix()
        if prefixes and not any(rel.startswith(p) for p in prefixes):
            continue
        segments = {s.lower() for s in rel.split("/")}
        if not (segments & targets):
            continue
        if _add_core_file(plan, bxl, rel):
            found += 1
    return found


def _collect_natives(bxl: BakaXLPaths, instance: Instance, plan: CorePlan):
    """优先收集实例专属 natives/<uuid>/；找不到则由 BakaXL 首次启动时解压"""
    candidates: list[Path] = []
    uuid = str((instance.package_info_data or {}).get("uuid") or "").strip()
    if uuid:
        candidates.append(bxl.natives / uuid)
    if instance.mc_version:
        candidates.append(bxl.natives / str(instance.mc_version))
    for d in candidates:
        if not d.is_dir():
            continue
        for f in sorted(d.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(bxl.minecraft).as_posix()
            _add_core_file(plan, bxl, rel)
        return
    plan.add_warning("未找到该实例的 natives 目录；目标机首次启动时 BakaXL 会自动解压原生库")


def collect_core_files(
    bxl: BakaXLPaths,
    instance: Instance,
    progress: Optional[Callable[[int, int, str], None]] = None,
    allow_downloads: bool = False,
) -> CorePlan:
    """
    从实例的 components / manifest / 目录信息出发，收集全部核心文件。
    失败项写入 plan.missing，供 GUI 红字展示；导出仍会生成 zip。
    """
    steps: list[str] = []

    def _report(msg: str):
        steps.append(msg)
        if progress:
            progress(len(steps), len(steps), msg)

    plan = CorePlan()
    visited: set[str] = set()

    # ---------- 1. MC 版本 ----------
    mc_ver = instance.mc_version
    plan.mc_version = mc_ver
    if not mc_ver:
        plan.add_missing("无法确定 MC 版本（package.info / manifest.json 均无版本信息）")
        _report("无法确定 MC 版本，跳过核心打包")
        return plan

    # ---------- 2. loader 类型/版本 ----------
    loader_kind, loader_ver = instance.loader_kind_and_version
    # 目录兜底：仅在实例完全没有 loader 元数据时才看 meta 命名空间，
    # 避免原版实例被同一 .BakaXL 里其他实例的 forge/fabric meta 污染。
    has_loader_metadata = bool(instance.components) or bool(instance.manifest)
    install_loader = ((instance.package_info_data or {}).get("installRequest") or {}).get("loader")
    if install_loader:
        has_loader_metadata = True
    if loader_kind == "vanilla" and not has_loader_metadata and bxl.meta.is_dir():
        for kind, namespaces in LOADER_NAMESPACES.items():
            for ns in namespaces:
                ns_dir = bxl.meta / ns
                if ns_dir.is_dir() and any(ns_dir.glob("*.json")):
                    loader_kind = kind
                    plan.add_warning(f"实例元数据未声明 loader，按 meta/{ns}/ 推断为 {kind}")
                    break
            if loader_kind != "vanilla":
                break

    plan.loader_type = loader_kind
    plan.loader_version = loader_ver

    # ---------- 3. 定位入口 version.json ----------
    entry_json: Optional[Path] = None
    if loader_kind != "vanilla":
        namespaces = LOADER_NAMESPACES[loader_kind]
        entry_json = _find_version_json(bxl.meta, namespaces, mc_ver, loader_ver)
        if entry_json:
            _report(f"找到 {loader_kind} version.json: {entry_json.name}")
        else:
            ns_desc = "/".join(namespaces)
            expected = f"meta/{ns_desc}/{loader_ver or '<loader版本>'}.json"
            plan.add_missing(expected)
            plan.add_warning(f"{loader_kind} 的 meta version.json 缺失，核心依赖无法完整解析")
            found = _collect_loader_libs_fallback(bxl, plan, loader_kind, loader_ver, mc_ver)
            if found:
                plan.add_warning(f"{loader_kind} meta 缺失，已按版本目录兜底打包 {found} 个库文件")

    if entry_json is None:
        vanilla_json = _find_version_json(bxl.meta, (META_MC_DIR,), mc_ver, None)
        if vanilla_json is None:
            plan.add_missing(f"meta/{META_MC_DIR}/{mc_ver}.json")
            _report("原版 version.json 也不存在，跳过依赖解析")
            _collect_natives(bxl, instance, plan)
            return plan
        entry_json = vanilla_json

    # ---------- 4. 递归收集 ----------
    _report(f"开始解析依赖链（MC {mc_ver}, loader={loader_kind}）...")
    _collect_version_chain(
        bxl, entry_json, plan, visited, _report, allow_downloads,
    )

    # ---------- 4.5 旧版 Forge 补齐 bootstrap 核心 jar ----------
    # BakaXL 简化版 Forge meta（47.x 及更早）只声明 29 个库，漏掉了：
    #   forge-universal / forge-client / fmlcore / javafmllanguage /
    #   lowcodelanguage / mclanguage
    # 其中 fmlcore 是 FMLLoader 的 MinecraftLocator 必需项，缺失会直接崩溃：
    #   java.io.IOException: Invalid paths argument, contained no existing paths: [...fmlcore...]
    # 新版 Forge meta（64+）已完整声明这些条目。
    # 用 HEAD 探测区分版本：200 才补；404 说明该版本确实没有（如 1.16.5 用旧版
    # FML、1.19.x 改为 processor 生成），跳过且不误报。
    if loader_kind == "forge" and loader_ver and allow_downloads:
        mc_ld = f"{mc_ver}-{loader_ver}"
        maven = "https://maven.minecraftforge.net/net/minecraftforge"
        _report(f"检查旧版 Forge bootstrap 组件（{mc_ld}）...")

        def _ensure_forge_jar(rel: str, url: str, optional: bool) -> None:
            if rel in plan.seen:
                return
            if (bxl.minecraft / rel).is_file():
                _add_core_file(plan, bxl, rel, optional=optional)
                return
            status = _probe_url(url)
            if status == 404:
                _report(f"  {rel.rsplit('/', 1)[-1]} 该 Forge 版本未分发，跳过")
                return
            _add_core_file(plan, bxl, rel, download={"url": url},
                           allow_download=True, optional=optional)

        # forge universal / client
        for suffix, optional in (("universal", False), ("client", True)):
            name = f"forge-{mc_ld}-{suffix}.jar"
            _ensure_forge_jar(
                f"libraries/net/minecraftforge/forge/{mc_ld}/{name}",
                f"{maven}/forge/{mc_ld}/{name}", optional,
            )
        # fmlcore + 三种 language provider（1.17+ Forge 启动必需）
        for art in ("fmlcore", "javafmllanguage", "lowcodelanguage", "mclanguage"):
            name = f"{art}-{mc_ld}.jar"
            _ensure_forge_jar(
                f"libraries/net/minecraftforge/{art}/{mc_ld}/{name}",
                f"{maven}/{art}/{mc_ld}/{name}", False,
            )

    # ---------- 4.6 Forge installer processor 产物 ----------
    # 这些文件不在官方 maven 托管。源机缺失时，在临时目录运行 installer 生成，
    # 生成结果直接写入导出 zip，不修改源机 BakaXL 数据。
    if loader_kind == "forge":
        _collect_forge_processor_files(
            bxl, entry_json, plan, mc_ver, loader_ver, allow_downloads, _report,
        )

    # ---------- 5. natives ----------
    _collect_natives(bxl, instance, plan)

    _report(f"核心文件总计 {len(plan.entries)} 个，缺失 {len(plan.missing)} 项")
    return plan


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------

def _count_instance_files(instance: Instance) -> int:
    n = sum(1 for _ in _iter_instance_files(instance))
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


def _download_core_entry(entry: CoreFileEntry) -> bytes:
    """按 version.json 的官方 URL 下载单个缺失文件，并校验大小/SHA1。

    多源 fallback：先试 entry.download_url，404 时依次试 Forge 其他常用源
    （files.minecraftforge.net / downloads.minecraftforge.org），仅替换 host 部分。
    """
    if not entry.download_url:
        raise ValueError("无下载地址")
    import urllib.parse as _uparse
    parsed = _uparse.urlparse(entry.download_url)
    base_hosts = [parsed.netloc]
    # Forge 的几个分发源，保持 path 不变
    for h in ("maven.minecraftforge.net", "files.minecraftforge.net",
              "downloads.minecraftforge.org"):
        if h not in base_hosts:
            base_hosts.append(h)

    last_err = None
    for host in base_hosts:
        url = f"{parsed.scheme}://{host}{parsed.path}"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": f"BakaXL-Instance-Migrator/{TOOL_VERSION}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read()
            break  # 下载成功，跳出 host 循环
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code == 404:
                continue  # 换源
            raise
        except Exception as e:
            last_err = e
            continue  # 网络/超时 → 换源
    else:
        raise last_err or ValueError("所有下载源均失败")

    if entry.size is not None and len(data) != entry.size:
        raise ValueError(f"大小不符：期望 {entry.size}，实际 {len(data)}")
    if entry.sha1:
        actual = hashlib.sha1(data).hexdigest().lower()
        if actual != entry.sha1.lower():
            raise ValueError(f"SHA1 不符：期望 {entry.sha1}，实际 {actual}")
    return data


def export_instance(
    instance: Instance,
    output_zip: Path,
    bxl: BakaXLPaths,
    progress: Optional[Callable[[int, int, str], None]] = None,
    progress_core: Optional[Callable[[int, int, str], None]] = None,
) -> ExportResult:
    """
    导出一个实例到 zip。缺失文件不会中断导出，而是写入 _manifest.json 的 missing。
    """
    total_inst = _count_instance_files(instance)
    plan = collect_core_files(
        bxl, instance, progress_core, allow_downloads=True,
    )
    core_total = len(plan.entries) + 2  # + _manifest.json + 可能新增缺失

    missing = list(plan.missing)
    warnings = list(plan.warnings)
    downloaded_files = 0

    with zipfile.ZipFile(output_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        # --- 1. 实例独有文件 ---
        idx = 0
        for file_path in _iter_instance_files(instance):
            idx += 1
            arcname = file_path.relative_to(instance.dir).as_posix()
            zf.write(file_path, arcname)
            if progress:
                progress(idx, total_inst + core_total,
                         f"实例文件 {idx}/{total_inst}: {arcname}")

        # --- 2. 实例根目录元数据 ---
        for meta_name in ("manifest.json", "package.info", "playtime-stats.json"):
            meta_path = instance.dir / meta_name
            if meta_path.exists():
                zf.write(meta_path, meta_name)
                if progress:
                    progress(idx + 1, total_inst + core_total, f"实例元数据: {meta_name}")

        # --- 3. 核心文件 + meta 描述 ---
        for jdx, entry in enumerate(plan.entries):
            label = f"核心文件 {jdx + 1}/{len(plan.entries)}: {entry.target_rel}"
            if entry.source_path and entry.source_path.is_file():
                zf.write(entry.source_path, entry.zip_inner)
            elif entry.download_url:
                # 源机尚未下载的旧版 natives 等：直接下载进 zip，不改源机环境
                if progress:
                    progress(total_inst + jdx + 1, total_inst + core_total,
                             f"联网补齐 {jdx + 1}/{len(plan.entries)}: {entry.target_rel}")
                try:
                    data = _download_core_entry(entry)
                    zf.writestr(entry.zip_inner, data)
                    downloaded_files += 1
                except Exception as exc:
                    if entry.optional:
                        warning = f"可选文件下载失败（可忽略）: {entry.target_rel} ({exc})"
                        if warning not in warnings:
                            warnings.append(warning)
                    elif entry.target_rel not in missing:
                        missing.append(entry.target_rel)
            else:
                # 收集后被删/被锁：降级为缺失，不中断
                if entry.target_rel not in missing:
                    missing.append(entry.target_rel)
            if progress:
                progress(total_inst + jdx + 1, total_inst + core_total, label)

        # --- 4. _manifest.json ---
        complete = not missing
        manifest = {
            "tool": "BakaXL Instance Migrator",
            "toolVersion": TOOL_VERSION,
            "exportedAt": datetime.now(timezone.utc).isoformat(),
            "instanceName": instance.name,
            "mcVersion": instance.mc_version,
            "loaderType": instance.mod_loader,
            "loaderId": instance.loader_id,
            "loaderVersion": instance.loader_version,
            "components": instance.components,
            "complete": complete,
            "missing": missing,
            "warnings": warnings,
            "coreFileCount": len(plan.entries),
            "downloadedFileCount": downloaded_files,
            "instanceFileCount": total_inst,
            "bxlRoot": str(bxl.root),
            "coreEntries": [
                {"zip": e.zip_inner, "target": e.target_rel}
                for e in plan.entries
            ],
        }
        zf.writestr("_manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))

    result = ExportResult(
        instance_files=total_inst,
        core_files=len(plan.entries),
        complete=not missing,
        missing=missing,
        warnings=warnings,
        downloaded_files=downloaded_files,
    )
    plan.cleanup()
    return result


# ---------------------------------------------------------------------------
# 导入
# ---------------------------------------------------------------------------

class ImportConflict(Exception):
    """实例名冲突时抛出的异常，带 choices 让 GUI 处理"""
    def __init__(self, name: str, existing_dir: Path):
        self.name = name
        self.existing_dir = existing_dir


def _check_imported_instance(bxl: BakaXLPaths, inst_dir: Path) -> tuple[bool, list[str], list[str]]:
    """
    导入后的自检：校验 components 的 meta 与核心 libraries 是否存在，
    并把 package.info 的 installState 回写为 installed / incomplete。
    """
    mc_dir = inst_dir / ".minecraft"
    pi_path = inst_dir / "package.info"
    pi_data = _read_json(pi_path) if pi_path.exists() else None
    manifest_path = inst_dir / "manifest.json"

    inst = Instance(
        name=inst_dir.name,
        dir=inst_dir,
        minecraft_dir=mc_dir,
        manifest=_read_json(manifest_path) if manifest_path.exists() else None,
        package_info=pi_path if pi_path.exists() else None,
        playtime_stats=None,
        package_info_data=pi_data,
    )

    plan = collect_core_files(bxl, inst, None)
    missing = list(plan.missing)

    # components 逐项校验 meta 描述是否存在
    for comp in inst.components:
        uid = str(comp.get("uid") or "")
        ver = str(comp.get("version") or "")
        if not uid or not ver:
            continue
        ns_dir = bxl.meta / uid
        ok = (ns_dir / f"{ver}.json").is_file()
        if not ok and ns_dir.is_dir():
            ok = any(ver in p.stem for p in ns_dir.glob("*.json"))
        if not ok:
            entry = f"meta/{uid}/{ver}.json"
            if entry not in missing:
                missing.append(entry)

    complete = not missing

    if pi_data is not None:
        pi_data["installState"] = "installed" if complete else "incomplete"
        try:
            pi_path.write_text(
                json.dumps(pi_data, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:
            pass

    return complete, missing, list(plan.warnings)


def import_instance(
    zip_path: Path,
    target_name: Optional[str],
    bxl: BakaXLPaths,
    conflict_action: str = "ask",  # "overwrite" | "rename" | "skip"
    renamed_name: Optional[str] = None,
    progress: Optional[Callable[[int, int, str], None]] = None,
) -> ImportResult:
    """
    从 zip 导入实例，并做完整性自检。

    :param target_name: 导入后的实例名。None = 用 zip 里 _manifest.json 的 instanceName
    :param conflict_action: 若同名已存在怎么处理
    :param renamed_name: conflict_action=rename 时使用的名字
    """
    with zipfile.ZipFile(zip_path, "r") as zf:
        manifest = None
        if "_manifest.json" in zf.namelist():
            try:
                manifest = json.loads(zf.read("_manifest.json").decode("utf-8"))
            except Exception:
                manifest = None

        effective_name = target_name or (manifest.get("instanceName") if manifest else None)
        if not effective_name:
            effective_name = zip_path.stem

        # --- 冲突检查 ---
        target_dir = bxl.instances / effective_name
        if target_dir.exists():
            if conflict_action in ("ask", "skip"):
                raise ImportConflict(effective_name, target_dir)
            if conflict_action == "overwrite":
                shutil.rmtree(target_dir)
            elif conflict_action == "rename":
                effective_name = renamed_name or f"{effective_name}_导入"
                target_dir = bxl.instances / effective_name
                counter = 1
                while target_dir.exists():
                    counter += 1
                    target_dir = bxl.instances / f"{effective_name}_{counter}"
                effective_name = target_dir.name

        # 纯原版等空实例可能没有任何 .minecraft 文件，这里显式建目录，
        # 否则 BakaXLMigrator 的列表会因缺少 .minecraft/ 而跳过该实例。
        target_dir.mkdir(parents=True, exist_ok=True)
        (target_dir / ".minecraft").mkdir(parents=True, exist_ok=True)

        total = len(zf.namelist())
        inst_count = 0
        core_count = 0

        for idx, info in enumerate(zf.infolist()):
            arcname = info.filename
            if arcname == "_manifest.json":
                continue  # 不写入实例目录
            if arcname.endswith("/"):
                continue  # 跳过目录条目

            if arcname.startswith("_core/"):
                # 核心文件 / meta → .BakaXL/minecraft/<target_rel>
                target_rel = arcname[len("_core/"):]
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

    # --- 导入后自检 + 回写 installState ---
    complete, missing, warnings = _check_imported_instance(bxl, target_dir)

    return ImportResult(
        name=effective_name,
        instance_files=inst_count,
        core_files=core_count,
        complete=complete,
        missing=missing,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# 便捷 API
# ---------------------------------------------------------------------------

def discover_and_list() -> tuple[BakaXLPaths, list[Instance]]:
    """一键发现 + 列实例"""
    bxl = BakaXLPaths.discover()
    instances = list_instances(bxl)
    return bxl, instances
