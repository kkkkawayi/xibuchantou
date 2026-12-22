#!/usr/bin/env python3
"""LibTV × 西枢词元 一键配置向导。

双击/运行后会在本机 127.0.0.1 起一个配置页面（只在浏览器里操作）：
  1. 装好 LibTV 官方命令行（直接下载官方 zip，不改 shell 配置）
  2. 打开浏览器登录 LibTV
  3. 保存西枢词元 API Key（只写本机 ~/.config/libtv-xishu/config.json）
  4. 选择要出片的画布项目
  5. 在桌面生成「西枢出片」图标，双击即守候画布

不依赖任何第三方 Python 包；API Key 只保存到本机，只在验证余额和查看余额时发往你填写的接口地址
（默认西枢词元 https://api.xibuchantou.com），不会发往其它第三方。
"""

import argparse
import json
import os
import platform
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "1.0.1"
SITE = os.environ.get("LIBTV_XISHU_PUBLIC_BASE", "https://api.xibuchantou.com").rstrip("/")
DOCS_DIR = SITE + "/market/docs/libtv"
GUIDE_URL = SITE + "/market/docs/libtv.html"
SETUP_URL = DOCS_DIR + "/libtv_xishu_setup.py"
BRIDGE_URL = DOCS_DIR + "/libtv_xishu.py"
CONSOLE_URL = SITE + "/console"
SIGNUP_URL = SITE + "/sign-up"
CLI_MANIFEST = "https://liblibai-web-static.liblib.cloud/cli/latest/manifest.json"
CLI_BASE = "https://liblibai-web-static.liblib.cloud/cli"
CANVAS_URL = "https://www.liblib.tv/canvas?projectId="
PYTHON_URL = "https://www.python.org/downloads/"

HOME = Path.home()
APP_DIR = Path(os.environ.get("LIBTV_XISHU_HOME") or (HOME / ".libtv-xishu"))
BRIDGE = APP_DIR / "libtv_xishu.py"
CONFIG = HOME / ".config" / "libtv-xishu" / "config.json"
CLI_DIR = Path(os.environ.get("LIBTV_CLI_INSTALL_DIR") or (HOME / ".libtv"))
QUOTA_PER_YUAN = 500000
UA = "libtv-xishu-setup/" + VERSION

_lock = threading.Lock()
_env_lock = threading.Lock()
_bal_lock = threading.Lock()
_bridge_lock = threading.Lock()
_task = {
    "id": 0, "kind": "", "running": False, "code": None, "output": [],
    "url": "", "started": 0.0, "ended": 0.0, "cancel": False,
}
_cache = {"at": 0.0, "cli": {"installed": False, "path": "", "version": ""},
          "account": None, "account_error": "", "balance": None, "balance_at": 0.0,
          "balance_stale": False, "loading": False, "bal_busy": False, "projects": None,
          "watch_started": 0.0, "gen": 0}
TOKEN = secrets.token_urlsafe(24)
PORT = 0
SHUTDOWN = threading.Event()


# ---------------------------------------------------------------- 小工具

def task_log(msg):
    line = str(msg).rstrip()
    if not line:
        return
    with _lock:
        _task["output"].append(line)
        if len(_task["output"]) > 400:
            del _task["output"][:100]


def task_snapshot():
    with _lock:
        return {
            "id": _task["id"], "kind": _task["kind"], "running": _task["running"],
            "code": _task["code"], "output": list(_task["output"]), "url": _task["url"],
            "cancel": _task["cancel"],
        }


def start_task(kind, fn):
    with _lock:
        if _task["running"]:
            return False
        _task.update({
            "id": _task["id"] + 1, "kind": kind, "running": True, "code": None,
            "output": [], "url": "", "started": time.time(), "ended": 0.0, "cancel": False,
        })

    def worker():
        code = 0
        try:
            fn(task_log)
        except Exception as e:  # noqa: BLE001 — 任务失败只影响这个任务
            task_log(f"错误：{e}")
            code = 1
        finally:
            with _lock:
                _task.update({"running": False, "code": code, "ended": time.time()})
            # 任务成功时函数自己已经更新了 _cache（安装/登录），这里只把「过期」标记推到当前时间，
            # 保证任务结束后的第一次 /api/state 直接返回新状态，而不是旧缓存。
            _cache["at"] = time.time()

    threading.Thread(target=worker, daemon=True).start()
    return True


def json_any(text):
    """从 CLI 输出里取 JSON（对象或数组），前后有提示文字也能取到。"""
    text = (text or "").strip()
    if not text:
        return None
    candidates = []
    if "{" in text and "}" in text:
        candidates.append(text[text.index("{"):text.rindex("}") + 1])
    if "[" in text and "]" in text:
        candidates.append(text[text.index("["):text.rindex("]") + 1])
    candidates.append(text)
    candidates.append(text.splitlines()[-1])
    for cand in candidates:
        try:
            value = json.loads(cand)
        except ValueError:
            continue
        if isinstance(value, (dict, list)):
            return value
    return None


def json_from_text(text):
    value = json_any(text)
    return value if isinstance(value, dict) else None


def parse_version(text):
    nums = re.findall(r"\d+", text or "")
    return tuple(int(x) for x in nums[:3]) + (0,) * (3 - min(3, len(nums)))


def atomic_write_text(path, text, mode=0o600):
    """临时文件 + os.replace 原子替换；Windows/FAT 上 600 权限可能不保证。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-" + secrets.token_hex(4))
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(str(tmp), str(path))
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def desktop_dir():
    """桌面目录：env 覆盖 → Windows 注册表 User Shell Folders（OneDrive 重定向）→ ~/Desktop。"""
    env = os.environ.get("LIBTV_XISHU_DESKTOP")
    if env:
        return Path(env)
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                value = winreg.QueryValueEx(k, "Desktop")[0]
            if value:
                return Path(os.path.expandvars(value))
        except (OSError, ImportError):
            pass
    return HOME / "Desktop"


def safe_extract(z, dest):
    """解压前检查每个成员：不能绝对路径、不能含 ..、不能是符号链接。"""
    base = Path(dest).resolve()
    for m in z.infolist():
        name = m.filename.replace("\\", "/")
        if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
            raise RuntimeError(f"安装包里有绝对路径成员（{m.filename}），已拒绝解压")
        if ".." in Path(name).parts:
            raise RuntimeError(f"安装包里有越界路径成员（{m.filename}），已拒绝解压")
        try:
            mode = (m.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise RuntimeError(f"安装包里有符号链接成员（{m.filename}），已拒绝解压")
        except (AttributeError, TypeError):
            pass
        target = (base / name).resolve()
        if target != base and base not in target.parents:
            raise RuntimeError(f"安装包成员会写到安装目录外（{m.filename}），已拒绝解压")
    z.extractall(dest)


def bridge_lock_path():
    return APP_DIR / "xishu.lock"


def watch_lock_busy():
    """只探测桥接的实例锁是否被占用；能探测到就返回 True/False，探测不了返回 None。"""
    path = bridge_lock_path()
    if not path.exists():
        return False
    try:
        f = open(str(path), "a+b")
    except OSError:
        return None
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0, os.SEEK_END)
            if f.tell() == 0:
                return False
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        return False
    except (OSError, IOError):
        return True
    finally:
        try:
            f.close()
        except OSError:
            pass


def read_config():
    try:
        data = json.loads(CONFIG.read_text("utf-8")) if CONFIG.exists() else {}
    except (ValueError, OSError):
        return {}
    if not isinstance(data, dict):
        return {}
    for field in ("api_key", "base_url", "project_uuid"):
        if field in data and data[field] is not None and not isinstance(data[field], str):
            data.pop(field, None)  # 手改坏的字段直接忽略，避免页面/向导崩溃
    return data


def write_config(cfg):
    atomic_write_text(CONFIG, json.dumps(cfg, ensure_ascii=False, indent=2), 0o600)


def normalize_base(raw):
    raw = (raw or SITE).strip().rstrip("/")
    if not re.match(r"^https?://[^/\s]+", raw):
        raise RuntimeError("接口地址要以 https:// 开头")
    if raw.startswith("http://") and not re.match(r"^http://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?(?:/|$)", raw):
        raise RuntimeError("接口地址要用 https://（只有本机调试可以用 http://localhost）")
    return re.sub(r"/(?:v1|api/v3|ark/api/v3)$", "", raw)


def bridge_version():
    try:
        text = BRIDGE.read_text("utf-8")
        m = re.search(r'^VERSION\s*=\s*"([^"]+)"', text, re.M)
        return m.group(1) if m else ""
    except OSError:
        return ""


def download_file(url, dest, log, timeout=600):
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(dest) + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r, open(tmp, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            got, last = 0, -1
            while True:
                chunk = r.read(262144)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if total:
                    pct = int(got * 100 / total)
                    if pct >= last + 10:
                        if total >= 1048576:
                            log(f"下载 {pct}%（{got // 1048576} / {total // 1048576} MB）")
                        else:
                            log(f"下载 {pct}%（{got // 1024} / {max(1, total // 1024)} KB）")
                        last = pct
        os.replace(tmp, dest)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RuntimeError(f"下载失败：{e}（{url}）")


def version_of_file(path):
    try:
        text = Path(path).read_text("utf-8")
        m = re.search(r'^VERSION\s*=\s*"([^"]+)"', text, re.M)
        return m.group(1) if m else ""
    except OSError:
        return ""


def ensure_bridge(log=None, force=True):
    """准备桥接脚本：先下到临时文件读版本；线上版本更低时保留本机版本，不静默降级。"""
    log = log or (lambda m: None)
    with _bridge_lock:
        if not force and BRIDGE.exists():
            return
        APP_DIR.mkdir(parents=True, exist_ok=True)
        local_v = version_of_file(BRIDGE) if BRIDGE.exists() else ""
        tmp = APP_DIR / "libtv_xishu.py.remote"  # 固定临时名，避免每次启动堆积下载文件
        log("下载桥接脚本…")
        try:
            download_file(BRIDGE_URL, tmp, log, timeout=120)
        except RuntimeError as e:
            if local_v:
                log(f"下载桥接脚本失败（{e}），继续使用本机 v{local_v}")
                return
            raise
        remote_v = version_of_file(tmp)
        if not remote_v:
            if local_v:
                log(f"下载的桥接脚本读不到版本号，继续使用本机 v{local_v}")
                return
            raise RuntimeError("下载的桥接脚本里读不到版本号，站点文件可能有问题；请稍后重试或联系客服")
        if local_v and parse_version(local_v) > parse_version(remote_v):
            log(f"线上桥接版本 {remote_v} 低于本机 {local_v}，保留本机版本（不会覆盖成旧版）")
            return
        os.replace(str(tmp), str(BRIDGE))
        log(f"桥接脚本已就绪：{BRIDGE}（v{version_of_file(BRIDGE) or remote_v}）")


# ---------------------------------------------------------------- LibTV CLI

def cli_path():
    env = os.environ.get("LIBTV_BIN")
    if env and Path(env).expanduser().exists():
        return str(Path(env).expanduser())
    found = shutil.which("libtv")
    if found:
        return found
    for name in ("libtv.exe", "libtv"):
        p = CLI_DIR / name
        if p.exists():
            return str(p)
    return ""


def cli_version(path):
    if not path:
        return ""
    try:
        r = subprocess.run([path, "--version"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    out = (r.stdout or r.stderr).strip().splitlines()
    return out[0] if r.returncode == 0 and out else ""


def account_info(path):
    if not path:
        return None, "未安装 LibTV 命令行"
    try:
        r = subprocess.run([path, "account", "info"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=20)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, str(e)
    if r.returncode != 0:
        msg = (r.stderr or r.stdout or "").strip().splitlines()
        return None, (msg[-1] if msg else f"退出码 {r.returncode}")[:300]
    data = json_from_text(r.stdout)
    if not data:
        return None, "account info 返回的不是 JSON"
    user = data.get("user") if isinstance(data.get("user"), dict) else {}
    acc = data.get("activeAccount") if isinstance(data.get("activeAccount"), dict) else {}
    if not user and not acc:
        msg = data.get("msg") or data.get("message") or "未登录"
        return None, str(msg)[:300]
    member = acc.get("memberAccount") if isinstance(acc.get("memberAccount"), dict) else {}
    return {"nickname": user.get("nickname") or "", "member": member.get("memberName") or ""}, ""


def set_env_cache(cli, account, error=""):
    """安装/登录成功后直接写缓存，并让正在跑的旧刷新线程作废（避免旧状态盖回来）。"""
    with _env_lock:
        _cache.update({"at": time.time(), "cli": cli, "account": account, "account_error": error})
        _cache["gen"] = _cache.get("gen", 0) + 1


def set_cli_cache(cli):
    """只更新 CLI 状态；账号状态保持不动（安装不影响登录态）。"""
    with _env_lock:
        _cache.update({"at": time.time(), "cli": cli})
        _cache["gen"] = _cache.get("gen", 0) + 1


def _refresh_env():
    gen = _cache.get("gen", 0)
    try:
        path = cli_path()
        version = cli_version(path) if path else ""
        account, error = account_info(path) if path else (None, "未安装 LibTV 命令行")
        with _env_lock:
            if _cache.get("gen", 0) == gen:  # 期间安装/登录已直接更新过，旧结果丢掉
                _cache.update({"at": time.time(),
                               "cli": {"installed": bool(path), "path": path, "version": version},
                               "account": account, "account_error": error})
    finally:
        with _env_lock:
            _cache["loading"] = False


def env_state(force=False):
    """返回缓存；过期时后台刷新，不阻塞页面请求。"""
    stale = force or time.time() - _cache["at"] >= 15
    with _env_lock:
        if stale and not _cache["loading"]:
            _cache["loading"] = True
            threading.Thread(target=_refresh_env, daemon=True).start()
    return _cache


def cli_zip_name():
    system = platform.system()
    machine = platform.machine().lower()
    arm = machine in ("arm64", "aarch64")
    if system == "Darwin":
        return "libtv-macos-arm64.zip" if arm else "libtv-macos-x64.zip"
    if system == "Linux":
        return "libtv-linux-arm64.zip" if arm else "libtv-linux-x64.zip"
    if system == "Windows":
        return "libtv-windows-arm64.zip" if arm else "libtv-windows-amd64.zip"
    raise RuntimeError(f"暂不支持这个系统：{system}")


def find_cli_binary(root):
    for p in root.rglob("*"):
        try:
            if p.is_file() and p.name in ("libtv", "libtv.exe"):
                return p
        except OSError:
            continue
    return None


def install_cli(log):
    existing = cli_path()
    if existing and cli_version(existing):
        version = cli_version(existing)
        log(f"LibTV 命令行已安装：{existing}（{version}）")
        set_cli_cache({"installed": True, "path": existing, "version": version})
        return
    try:
        manifest_req = urllib.request.Request(CLI_MANIFEST, headers={"User-Agent": UA})
        with urllib.request.urlopen(manifest_req, timeout=30) as r:
            manifest = json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RuntimeError(f"读取 LibTV 版本清单失败：{e}；检查网络或代理后重试")
    except ValueError:
        raise RuntimeError("LibTV 版本清单不是有效的 JSON，站点可能临时异常；稍后重试")
    if not isinstance(manifest, dict):
        raise RuntimeError("LibTV 版本清单格式不对；稍后重试")
    ver = str(manifest.get("version") or "").strip()
    if not ver:
        raise RuntimeError("读不到 LibTV 最新版本号；稍后重试")
    if not re.fullmatch(r"[0-9A-Za-z._-]{1,40}", ver):
        raise RuntimeError(f"LibTV 版本号格式不对（{ver[:40]}）；稍后重试")
    name = cli_zip_name()
    zip_path = APP_DIR / "downloads" / ver / name
    extracted = None
    for attempt in (1, 2):
        if zip_path.exists() and zip_path.stat().st_size > 100000:
            log(f"使用已下载的安装包：{zip_path}")
        else:
            url = f"{CLI_BASE}/{ver}/{name}"
            log(f"下载 LibTV 命令行 {ver}（{name}）")
            try:
                download_file(url, zip_path, log, timeout=900)
            except RuntimeError as e:
                raise RuntimeError(f"下载 LibTV 命令行失败：{e}\n检查网络 / 代理后重试。")
        extract_dir = APP_DIR / "downloads" / f"{ver}-{name[:-4]}-a{attempt}"
        try:
            extract_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise RuntimeError(f"无法创建解压目录 {extract_dir}：{e}")
        log("解压…")
        try:
            with zipfile.ZipFile(zip_path) as z:
                safe_extract(z, extract_dir)
            extracted = extract_dir
            break
        except zipfile.BadZipFile as e:
            bad = zip_path.with_name(zip_path.name + ".bad-" + time.strftime("%Y%m%d-%H%M%S"))
            try:
                os.replace(str(zip_path), str(bad))
                keep = f"（已改名保留为 {bad.name}）"
            except OSError:
                keep = ""
            log(f"安装包损坏：{e}{keep}")
            if attempt == 2:
                raise RuntimeError("LibTV 安装包两次都损坏，请检查网络 / 代理后重试，或到 liblib.tv 手动安装")
            log("重新下载一次…")
        except RuntimeError as e:
            raise RuntimeError(f"解压 LibTV 安装包失败：{e}\n请联系客服或手动安装。")
        except OSError as e:
            raise RuntimeError(f"解压 LibTV 安装包失败（可能磁盘空间不足或无权限）：{e}")
    if extracted is None:
        raise RuntimeError("没有解压出 LibTV 命令行，请重试")
    binary = find_cli_binary(extracted)
    if not binary:
        raise RuntimeError("安装包里没有找到 libtv 可执行文件；请稍后重试或联系客服")
    target = CLI_DIR / ("libtv.exe" if os.name == "nt" else "libtv")
    try:
        CLI_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy2(binary, target)
        if os.name != "nt":
            os.chmod(target, 0o755)
    except PermissionError as e:
        raise RuntimeError(f"没有权限写入 {CLI_DIR}（{e}）。可以设置环境变量 LIBTV_CLI_INSTALL_DIR 指向一个可写目录后重试")
    except OSError as e:
        raise RuntimeError(f"安装 LibTV 命令行失败（{e}）；检查磁盘空间和目录权限")
    log(f"已安装到 {target}")
    resolved = cli_path() or str(target)
    version = cli_version(resolved)
    if not version:
        raise RuntimeError(f"装好了但无法运行 {resolved} --version（可能被系统安全策略拦截）；请手动安装或联系客服")
    set_cli_cache({"installed": True, "path": resolved, "version": version})
    log(f"已确认可运行：{version}")


def login_web(log):
    path = cli_path()
    if not path:
        raise RuntimeError("先安装 LibTV 命令行")
    account, _ = account_info(path)
    if account:
        log(f"已经登录：{account.get('nickname') or '当前账号'}")
        set_env_cache({"installed": True, "path": path, "version": cli_version(path)}, account, "")
        return
    log("打开浏览器登录 LibTV（完成后这个页面会自动继续）…")
    proc = subprocess.Popen([path, "login", "web", "--open"], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", bufsize=1)

    def pump(stream):
        try:
            for line in iter(stream.readline, ""):
                line = line.rstrip()
                if not line:
                    continue
                log(line)
                m = re.search(r"https?://[^\s]+", line)
                if m and "liblib" in m.group(0):
                    with _lock:
                        _task["url"] = m.group(0)
        finally:
            try:
                stream.close()
            except OSError:
                pass

    threads = [threading.Thread(target=pump, args=(proc.stdout,), daemon=True),
               threading.Thread(target=pump, args=(proc.stderr,), daemon=True)]
    for t in threads:
        t.start()
    deadline = time.time() + 900
    while proc.poll() is None and time.time() < deadline:
        time.sleep(0.5)
        with _lock:
            if _task["cancel"]:
                proc.terminate()
                break
    if proc.poll() is None:
        proc.terminate()
        raise RuntimeError("登录等待超时（15 分钟），请重试")
    code = proc.wait(timeout=10)
    for t in threads:
        t.join(timeout=2)
    if code != 0:
        raise RuntimeError("登录没有完成，请看上面的提示重试")
    account, error = account_info(path)
    if not account:
        raise RuntimeError(f"登录后仍读不到账号：{error}")
    log(f"登录成功：{account.get('nickname') or ''}")
    set_env_cache({"installed": True, "path": path, "version": cli_version(path)}, account, "")


# ---------------------------------------------------------------- 西枢 Key / 项目 / 启动器

def check_key(key, base):
    if not key.startswith("sk-"):
        raise RuntimeError("API Key 应以 sk- 开头（在西枢控制台「令牌管理」里创建）")
    url = base.rstrip("/") + "/api/usage/token/"
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + key, "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            payload = json.loads(e.read().decode("utf-8"))
            detail = ((payload.get("error") or {}).get("message") if isinstance(payload.get("error"), dict) else "") or payload.get("message") or ""
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError(f"验证失败：HTTP {e.code}{('，' + detail) if detail else '（Key 无效或已禁用）'}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RuntimeError(f"连不上西枢接口：{e}")
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise RuntimeError("接口返回的不是 JSON，请检查接口地址")
    d = data.get("data") if isinstance(data, dict) else None
    q = d.get("user_quota") if isinstance(d, dict) else None
    quota = q.get("total_available") if isinstance(q, dict) else None
    if not isinstance(quota, (int, float)):
        raise RuntimeError("令牌没有返回额度（Key 是否正确？）")
    return quota / QUOTA_PER_YUAN


def balance_cached(force=False):
    cfg = read_config()
    key = cfg.get("api_key") or ""
    if not key:
        return None
    if not force and time.time() - _cache["balance_at"] < 60 and _cache["balance"] is not None:
        return _cache["balance"]
    try:
        bal = check_key(key, normalize_base(cfg.get("base_url") or SITE))
    except RuntimeError:
        # 失败时保留上一次的余额，页面标记为旧值，不要显示成 0
        _cache["balance_at"] = time.time()
        _cache["balance_stale"] = True
        return _cache["balance"]
    _cache["balance"] = bal
    _cache["balance_at"] = time.time()
    _cache["balance_stale"] = False
    return bal


def kick_balance():
    with _bal_lock:
        if _cache["bal_busy"]:
            return
        _cache["bal_busy"] = True

    def run():
        try:
            balance_cached(force=True)
        finally:
            with _bal_lock:
                _cache["bal_busy"] = False

    threading.Thread(target=run, daemon=True).start()


def list_projects():
    path = cli_path()
    if not path:
        raise RuntimeError("先安装 LibTV 命令行")
    account, error = account_info(path)
    if not account:
        raise RuntimeError("还没登录 LibTV：先点「打开浏览器登录」，完成后再读取画布"
                           + (f"（{error}）" if error else ""))
    r = subprocess.run([path, "project", "list", "-p", "1", "-s", "100"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=60)
    if r.returncode != 0:
        msg = (r.stderr or r.stdout or "").strip().splitlines()
        raise RuntimeError(msg[-1] if msg else f"libtv 退出码 {r.returncode}")
    data = json_any(r.stdout)
    if data is None:
        raise RuntimeError("项目列表返回的不是 JSON")
    out, seen = [], set()

    def walk(o):
        if isinstance(o, dict):
            uuid = o.get("uuid") or o.get("projectUuid") or o.get("project_uuid") or o.get("projectId")
            if isinstance(uuid, str):
                u = uuid.strip()
                if re.fullmatch(r"[0-9a-fA-F]{32}|[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,}", u) and u.lower() not in seen:
                    name = o.get("name") or o.get("title") or o.get("projectName") or o.get("project_name") or ""
                    if isinstance(name, str) and name.strip():
                        seen.add(u.lower())
                        out.append({"uuid": u, "name": name.strip(),
                                    "updated": str(o.get("updated_at") or o.get("updatedAt") or "")[:19]})
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(data)
    return out


def create_project(name="西枢出片"):
    path = cli_path()
    if not path:
        raise RuntimeError("先安装 LibTV 命令行")
    name = (name or "西枢出片").strip()[:40] or "西枢出片"
    r = subprocess.run([path, "project", "create", name], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    if r.returncode != 0:
        msg = (r.stderr or r.stdout or "").strip().splitlines()
        raise RuntimeError(msg[-1] if msg else f"libtv 退出码 {r.returncode}")
    data = json_any(r.stdout)
    uuid = ""

    def walk(o):
        nonlocal uuid
        if uuid:
            return
        if isinstance(o, dict):
            for k in ("uuid", "projectUuid", "project_uuid", "id"):
                v = o.get(k)
                if isinstance(v, str) and re.fullmatch(r"[0-9a-fA-F]{32}|[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,}", v.strip()):
                    uuid = v.strip()
                    return
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(data)
    if not uuid:
        raise RuntimeError("新建成功但没有拿到项目 UUID，请到画布页面复制 projectId 手动填")
    set_project(uuid)
    return uuid


def set_project(uuid):
    if not re.fullmatch(r"[0-9a-fA-F]{32}|[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,}", uuid or ""):
        raise RuntimeError("项目 UUID 格式不对")
    cfg = read_config()
    cfg["project_uuid"] = uuid
    write_config(cfg)
    bind = APP_DIR / ".libtv"
    bind.mkdir(parents=True, exist_ok=True)
    with open(bind / "project.json", "w", encoding="utf-8") as f:
        json.dump({"projectUuid": uuid}, f)


def launcher_path():
    system = platform.system()
    name = "西枢出片.bat" if system == "Windows" else ("西枢出片.command" if system == "Darwin" else "西枢出片.sh")
    return desktop_dir() / name


def _bat_quote(text):
    """Windows 批处理里的路径：双引号包住，百分号写成 %% 防止被当变量展开。"""
    return '"' + str(text).replace("%", "%%") + '"'


def make_launcher():
    desktop = desktop_dir()
    try:
        desktop.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise RuntimeError(f"无法写入桌面目录 {desktop}（{e}）；可用环境变量 LIBTV_XISHU_DESKTOP 指定一个可写目录")
    path = launcher_path()
    system = platform.system()
    py = sys.executable or ("python" if os.name == "nt" else "python3")
    script = APP_DIR / "libtv_xishu.py"
    default_cli = HOME / ".libtv" / ("libtv.exe" if os.name == "nt" else "libtv")
    cli = cli_path()
    env_lines = []
    try:
        cli_is_default = bool(cli) and Path(cli).resolve() == default_cli.resolve()
    except OSError:
        cli_is_default = False
    if cli and not cli_is_default:
        env_lines.append(("LIBTV_BIN", str(Path(cli).resolve())))
    if APP_DIR != HOME / ".libtv-xishu":
        env_lines.append(("LIBTV_XISHU_HOME", str(APP_DIR)))
    if system == "Windows":
        lines = ['@echo off', 'chcp 65001 >nul', f'cd /d {_bat_quote(APP_DIR)}']
        for k, v in env_lines:
            lines.append(f'set "{k}={str(v).replace("%", "%%")}"')
        lines += [
            f'{_bat_quote(py)} {_bat_quote(script)} watch',
            'set "RC=%errorlevel%"',
            'if "%RC%"=="9009" goto pyfallback',
            'goto done',
            ':pyfallback',
            'where py >nul 2>nul',
            'if errorlevel 1 goto plainpython',
            f'py -3 {_bat_quote(script)} watch',
            'goto done',
            ':plainpython',
            f'python {_bat_quote(script)} watch',
            ':done',
            'pause',
        ]
        content = "\r\n".join(lines) + "\r\n"
        newline = ""
    else:
        sh_lines = ['#!/bin/bash', f'cd {shlex.quote(str(APP_DIR))} || exit 1']
        for k, v in env_lines:
            sh_lines.append(f'export {k}={shlex.quote(str(v))}')
        sh_lines += [
            'if command -v python3 >/dev/null 2>&1; then PY=python3; else',
            f'  PY={shlex.quote(str(py))}',
            'fi',
            f'exec "$PY" {shlex.quote(str(script))} watch',
        ]
        content = "\n".join(sh_lines) + "\n"
        newline = "\n"
    encoding = "mbcs" if system == "Windows" else "utf-8"  # cmd 默认按系统 ANSI 代码页读 .bat
    try:
        with open(path, "w", encoding=encoding, newline=newline) as f:
            f.write(content)
    except (UnicodeEncodeError, LookupError):
        with open(path, "w", encoding="utf-8", newline=newline) as f:
            f.write(content)
    except OSError as e:
        raise RuntimeError(f"无法写入桌面图标 {path}（{e}）；检查桌面目录权限")
    if os.name != "nt":
        os.chmod(path, 0o755)
    return path


def watch_preflight():
    """开始守候前的检查；返回中文错误，空字符串表示可以启动。"""
    path = cli_path()
    if not path:
        return "还没有安装 LibTV 命令行：先点第 1 步「安装 / 修复 LibTV 命令行」"
    version = cli_version(path)
    if not version:
        return f"LibTV 命令行无法运行（{path} --version 没有输出）：点第 1 步重新安装"
    account, error = account_info(path)
    if not account:
        return "还没登录 LibTV：先点第 2 步「打开浏览器登录」" + (f"（{error}）" if error else "")
    cfg = read_config()
    if not cfg.get("api_key"):
        return "还没保存西枢令牌：在第 3 步粘贴 sk-… 并点「保存并验证」"
    if not BRIDGE.exists():
        return "桥接脚本还没下载好：点「一键开始」，或重启向导后重试"
    if not cfg.get("project_uuid"):
        return "先选择画布项目（第 4 步：读取我的画布 / 新建一个画布）"
    busy = watch_lock_busy()
    if busy is None:
        return "无法确认是否已有守候进程（锁文件不可读）：先关掉旧的「西枢出片」窗口，或检查 ~/.libtv-xishu 目录权限"
    if busy:
        return "已有一个守候/出片进程在运行：不要重复打开；要重启先关掉原来的终端窗口"
    if time.time() - _cache["watch_started"] < 30:
        return "已经打开过守候窗口（刚打开不久）：如果没看到，检查任务栏/终端，或关掉旧窗口后再试"
    return ""


def start_watch():
    # 每次都重写一遍：CLI / APP_DIR 变了以后，旧图标里的 LIBTV_BIN 会失效
    path = make_launcher()
    system = platform.system()
    try:
        if system == "Darwin":
            r = subprocess.run(["open", "-a", "Terminal", str(path)], capture_output=True,
                               text=True, timeout=10)
            if r.returncode != 0:
                r = subprocess.run(["open", "-b", "com.apple.Terminal", str(path)], capture_output=True,
                                   text=True, timeout=10)
            return r.returncode == 0
        if system == "Windows":
            subprocess.Popen(["cmd", "/c", "start", "", str(path)], shell=False)
            return True
        for cmd in (["x-terminal-emulator", "-e", str(path)], ["gnome-terminal", "--", str(path)],
                    ["konsole", "-e", str(path)]):
            try:
                subprocess.Popen(cmd)
                return True
            except FileNotFoundError:
                continue
    except OSError:
        return False
    return False


def open_url(url):
    system = platform.system()
    if system == "Darwin":
        subprocess.Popen(["open", url])
    elif system == "Windows":
        os.startfile(url)  # type: ignore[attr-defined]
    else:
        webbrowser.open(url)


def state():
    env = env_state()
    cfg = read_config()
    key = cfg.get("api_key") or ""
    if key and time.time() - _cache["balance_at"] >= 60:
        kick_balance()  # 每 60 秒都后台刷新一次，不再只在「没有值」时刷新
    balance = _cache["balance"]
    project = cfg.get("project_uuid") or ""
    return {
        "version": VERSION,
        "os": f"{platform.system()} {platform.machine()}",
        "python": platform.python_version(),
        "app_dir": str(APP_DIR),
        "bridge": {"path": str(BRIDGE), "exists": BRIDGE.exists(), "version": bridge_version()},
        "cli": env["cli"],
        "login": {"ok": bool(env["account"]), "account": env["account"], "error": env["account_error"]},
        "config": {"base_url": cfg.get("base_url") or SITE, "has_key": bool(key),
                   "key_tail": key[-4:] if len(key) >= 8 else "", "balance": balance,
                   "balance_at": _cache["balance_at"], "balance_stale": bool(_cache["balance_stale"])},
        "project_uuid": project,
        "projects": _cache.get("projects"),
        "launcher": {"path": str(launcher_path()), "exists": launcher_path().exists()},
        "canvas_url": CANVAS_URL + project if project else "",
        "task": task_snapshot(),
    }


# ---------------------------------------------------------------- HTTP

PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>LibTV × 西枢 Seedance 一键配置</title>
<style>
:root{--bg:#f5f7fa;--card:#fff;--text:#1c1f23;--text2:#4b5563;--muted:#6b7280;--line:#e5e7eb;--accent:#2563eb;--accent2:#1d4ed8;--ok:#047857;--okbg:#ecfdf5;--warn:#b45309;--warnbg:#fff7ed;--err:#b91c1c;--errbg:#fef2f2;--code:#0f172a;--codefg:#e2e8f0}
@media (prefers-color-scheme:dark){:root{--bg:#111317;--card:#1a1d23;--text:#eceef1;--text2:#c3c8d0;--muted:#9aa1ab;--line:#2c313a;--accent:#7aa2ff;--accent2:#5b8cff;--ok:#34d399;--okbg:#12261f;--warn:#fbbf24;--warnbg:#2a2112;--err:#f87171;--errbg:#2a1414;--code:#0b1020;--codefg:#dbe4f0}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.7 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei","Segoe UI",sans-serif}
.wrap{max-width:860px;margin:0 auto;padding:28px 16px 70px}
header h1{margin:0 0 6px;font-size:26px}
header .sub{margin:0;color:var(--text2)}
.meta{margin-top:10px;color:var(--muted);font-size:13px}
.top{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:18px 0 6px}
.btn{border:1px solid var(--line);background:var(--card);color:var(--text);border-radius:9px;padding:8px 16px;font:inherit;font-size:14px;cursor:pointer;text-decoration:none;display:inline-block}
.btn:hover{border-color:var(--accent);color:var(--accent)}
.btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}
.btn.primary:hover{background:var(--accent2);color:#fff}
.btn:disabled{opacity:.45;cursor:not-allowed}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px 20px;margin:14px 0}
.card.done{border-color:var(--ok)}
.hd{display:flex;align-items:center;gap:10px;margin-bottom:6px}
.num{width:28px;height:28px;border-radius:50%;background:var(--bg);border:1px solid var(--line);display:flex;align-items:center;justify-content:center;font-size:14px;font-weight:600;flex:none}
.card.done .num{background:var(--okbg);border-color:var(--ok);color:var(--ok)}
h2{font-size:18px;margin:0;flex:1}
.pill{font-size:12px;border-radius:999px;padding:2px 10px;background:var(--bg);color:var(--muted);border:1px solid var(--line);white-space:nowrap}
.pill.ok{background:var(--okbg);color:var(--ok);border-color:var(--ok)}
.pill.warn{background:var(--warnbg);color:var(--warn);border-color:var(--warn)}
.pill.err{background:var(--errbg);color:var(--err);border-color:var(--err)}
.status{margin:6px 0 12px;color:var(--text2);font-size:14px;word-break:break-all}
.status b{color:var(--text)}
.row{display:flex;flex-wrap:wrap;gap:10px;align-items:center}
input,select{font:inherit;font-size:14px;color:var(--text);background:var(--card);border:1px solid var(--line);border-radius:8px;padding:8px 11px;min-width:0}
input[type=password],input[type=text]{flex:1 1 320px}
input:focus,select:focus{outline:2px solid var(--accent);outline-offset:0;border-color:transparent}
.hint{color:var(--muted);font-size:13px;margin:8px 0 0}
.hint a,.status a{color:var(--accent)}
details{margin-top:10px;color:var(--text2);font-size:14px}
summary{cursor:pointer}
pre.log{background:var(--code);color:var(--codefg);border-radius:10px;padding:12px 14px;font-size:12.5px;line-height:1.55;max-height:260px;overflow:auto;white-space:pre-wrap;word-break:break-all;margin:8px 0 0}
#logcard{display:none}
.toast{position:fixed;left:50%;bottom:22px;transform:translateX(-50%);background:#111827;color:#fff;border-radius:10px;padding:10px 18px;font-size:14px;max-width:90vw;box-shadow:0 8px 30px rgba(0,0,0,.25);opacity:0;pointer-events:none;transition:opacity .2s;z-index:9}
.toast.show{opacity:1}
.toast.err{background:#991b1b}
footer{color:var(--muted);font-size:13px;text-align:center;margin-top:26px}
@media (max-width:520px){header h1{font-size:22px}.card{padding:16px}.btn{width:100%;text-align:center}}
</style>
</head>
<body>
<div class="wrap">
<header>
  <h1>LibTV × 西枢 Seedance 一键配置</h1>
  <p class="sub">最少两步：浏览器登录 LibTV、粘贴西枢令牌。多个画布需要选一下，没有画布可以一键新建；系统权限可能需要确认。令牌只保存在本机。</p>
  <div class="meta" id="meta"></div>
  <div class="top">
    <button class="btn primary" id="auto">一键开始</button>
    <a class="btn" href="__GUIDE__" target="_blank" rel="noopener">查看使用指南</a>
  </div>
</header>

<section class="card" id="step1">
  <div class="hd"><div class="num">1</div><h2>安装 LibTV 命令行</h2><span class="pill" id="p1">检查中</span></div>
  <div class="status" id="s1"></div>
  <div class="row"><button class="btn" id="install">安装 / 修复 LibTV 命令行</button></div>
  <p class="hint">从 LibTV 官方静态站下载，装到 <code>~/.libtv</code>，不修改 shell 配置。</p>
</section>

<section class="card" id="step2">
  <div class="hd"><div class="num">2</div><h2>登录 LibTV</h2><span class="pill" id="p2">待登录</span></div>
  <div class="status" id="s2"></div>
  <div class="row"><button class="btn" id="login">打开浏览器登录</button></div>
  <p class="hint">登录凭据由 LibTV 命令行保存在本机 <code>~/.libtv/credentials.json</code>，向导不接触。</p>
</section>

<section class="card" id="step3">
  <div class="hd"><div class="num">3</div><h2>西枢词元 API Key</h2><span class="pill" id="p3">待填写</span></div>
  <div class="status" id="s3"></div>
  <div class="row">
    <input type="password" id="key" placeholder="粘贴 sk-… 令牌" autocomplete="off" spellcheck="false">
    <button class="btn primary" id="savekey">保存并验证</button>
  </div>
  <details><summary>经销商站点 / 自定义接口地址</summary>
    <div class="row" style="margin-top:8px"><input type="text" id="base" placeholder="https://api.你的站点.com" autocomplete="off" spellcheck="false"></div>
  </details>
  <p class="hint">在西枢控制台 <a id="linkconsole" href="__CONSOLE__" target="_blank" rel="noopener">令牌管理</a> 创建；还没有账号？<a id="linksignup" href="__SIGNUP__" target="_blank" rel="noopener">先注册并充值</a>。Key 只写到本机 <code>~/.config/libtv-xishu/config.json</code>（权限 600；Windows / FAT 文件系统上 600 不保证）。</p>
</section>

<section class="card" id="step4">
  <div class="hd"><div class="num">4</div><h2>选择画布项目</h2><span class="pill" id="p4">待选择</span></div>
  <div class="status" id="s4"></div>
  <div class="row">
    <button class="btn" id="loadprojects">读取我的画布</button>
    <button class="btn" id="newproject">新建一个画布</button>
    <select id="projects" style="flex:1 1 280px;display:none"></select>
  </div>
  <details><summary>读不到？直接粘贴项目 UUID</summary>
    <div class="row" style="margin-top:8px">
      <input type="text" id="uuid" placeholder="32 位项目 UUID（画布地址 projectId= 后面那串）" autocomplete="off" spellcheck="false">
      <button class="btn" id="useuuid">使用这个项目</button>
    </div>
  </details>
  <p class="hint">画布地址形如 <code>https://www.liblib.tv/canvas?projectId=…</code>；选错可以随时重选。</p>
</section>

<section class="card" id="step5">
  <div class="hd"><div class="num">5</div><h2>生成桌面图标并开始</h2><span class="pill" id="p5">未生成</span></div>
  <div class="status" id="s5"></div>
  <div class="row">
    <button class="btn" id="mklauncher">生成桌面图标</button>
    <button class="btn primary" id="start">开始守候</button>
    <button class="btn" id="opencanvas">打开画布</button>
  </div>
  <p class="hint">双击桌面「西枢出片」= 开始守候；在画布里把视频节点改名为「西枢 镜头1」就会自动出片。费用走西枢账户，不扣 LibTV 积分。</p>
</section>

<section class="card" id="logcard">
  <div class="hd"><div class="num">·</div><h2>运行日志</h2><span class="pill" id="pt">空闲</span></div>
  <pre class="log" id="log"></pre>
  <div class="row" style="margin-top:8px"><button class="btn" id="cancel" style="display:none">取消登录</button></div>
  <p id="loginurl" style="display:none;margin:8px 0 0">浏览器没打开？<a id="loginlink" href="#" target="_blank" rel="noopener">点这里打开 LibTV 登录页</a></p>
</section>

<footer>西枢词元 · 向导只监听 127.0.0.1 · <a href="__GUIDE__" target="_blank" rel="noopener">使用指南</a> · <a href="__SETUP__" download="libtv_xishu_setup.py">下载向导</a></footer>
<details style="margin-top:14px"><summary>数据去哪儿 / 隐私</summary>
  <p class="hint">西枢令牌只发往你填写的接口地址（默认 https://api.xibuchantou.com），用于查余额、提交和查询视频任务；提示词和参考素材会发往西枢（出片必需）——≤4MB 图片以 base64 内容随请求提交，视频 / 音频 / 大图发地址由西枢转存；成片由工具上传回 LibTV；LibTV 登录凭据由 LibTV 命令行保存在本机。任务记录在 ~/.libtv-xishu/xishu-tasks.jsonl。</p>
</details>
</div>
<div class="toast" id="toast"></div>
<script>
const TOKEN="__TOKEN__";
const $=id=>document.getElementById(id);
let S=null, busy=false, startUntil=0;
function toast(msg,err){const t=$('toast');t.textContent=msg;t.className='toast show'+(err?' err':'');clearTimeout(t._h);t._h=setTimeout(()=>t.className='toast',4200);}
async function api(path,opt){opt=opt||{};const r=await fetch(path,{method:opt.method||'GET',headers:{'X-Setup-Token':TOKEN,'Content-Type':'application/json'},body:opt.body});let j;try{j=await r.json();}catch(e){throw new Error('返回不是 JSON（HTTP '+r.status+'）');}if(!r.ok||j.ok===false)throw new Error(j.message||('HTTP '+r.status));return j;}
function pill(id,text,cls){const e=$(id);e.textContent=text;e.className='pill'+(cls?' '+cls:'');}
function card(id,done){$(id).className='card'+(done?' done':'');}
function render(){
  if(!S)return;
  $('meta').textContent=S.os+' · Python '+S.python+' · 桥接 v'+(S.bridge.version||'?');
  const c=S.cli, l=S.login, k=S.config;
  pill('p1',c.installed?'已安装':'待安装',c.installed?'ok':'warn');
  $('s1').innerHTML=c.installed?('已安装 <b>'+esc(c.version||'libtv')+'</b><br><span class="hint">'+esc(c.path)+'</span>'):'还没有 LibTV 命令行，点下面的按钮自动安装。';
  $('install').disabled=c.installed&&!!c.version;
  card('step1',c.installed&&!!c.version);
  pill('p2',l.ok?'已登录':'待登录',l.ok?'ok':'warn');
  $('s2').innerHTML=l.ok?('已登录：<b>'+esc((l.account&&l.account.nickname)||'当前账号')+'</b>'+(l.account&&l.account.member?'（'+esc(l.account.member)+'）':'')):('还没登录 LibTV。'+(l.error?'<br><span class="hint">'+esc(l.error)+'</span>':''));
  $('login').disabled=l.ok;
  card('step2',l.ok);
  pill('p3',k.has_key?'已保存':'待填写',k.has_key?'ok':'warn');
  var balText='';
  if(k.balance!=null){
    balText='，当前余额 <b>¥'+Number(k.balance).toFixed(2)+'</b>';
    if(k.balance_at)balText+='<span class="hint">（更新于 '+fmtTime(k.balance_at)+'）</span>';
    if(k.balance_stale)balText+='<span class="hint" style="color:var(--warn)">（刷新失败，显示上次成功的余额）</span>';
  }
  $('s3').innerHTML=k.has_key?('已保存（尾号 '+esc(k.key_tail)+'）'+balText):'粘贴西枢令牌后点「保存并验证」。';
  if(k.has_key&&!$('base').value)$('base').value=k.base_url;
  try{const b=(k.base_url||"https://api.xibuchantou.com").replace(/\/+$/,"");$('linkconsole').href=b+"/console";$('linksignup').href=b+"/sign-up";}catch(e){}
  card('step3',k.has_key);
  const p=S.project_uuid;
  pill('p4',p?'已选择':'待选择',p?'ok':'warn');
  $('s4').innerHTML=p?('已选择项目 <b>'+esc(p)+'</b>'):'点「读取我的画布」选择要出片的项目。';
  card('step4',!!p);
  pill('p5',S.launcher.exists?'已生成':'未生成',S.launcher.exists?'ok':'warn');
  $('s5').innerHTML=S.launcher.exists?('桌面图标：<b>'+esc(S.launcher.path)+'</b>'):'配置完成后生成桌面图标，双击就开始守候画布。';
  card('step5',S.launcher.exists&&!!p);
  $('start').disabled=!p||Date.now()<startUntil;
  $('opencanvas').disabled=!p;
  $('mklauncher').disabled=!p;
  renderProjects();
  renderTask(S.task);
}
function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
function fmtTime(ts){try{var d=new Date(Number(ts)*1000);return d.toLocaleTimeString('zh-CN',{hour12:false});}catch(e){return '';}}
function renderProjects(){
  const sel=$('projects');
  if(!S.projects){sel.style.display='none';return;}
  sel.style.display='';
  sel.innerHTML='';
  const ph=document.createElement('option');ph.value='';ph.textContent=S.projects.length?('选择画布（'+S.projects.length+' 个）'):'没有读到画布';sel.appendChild(ph);
  S.projects.forEach(function(p){const o=document.createElement('option');o.value=p.uuid;o.textContent=p.name+(p.updated?'（'+p.updated+'）':'');if(p.uuid===S.project_uuid)o.selected=true;sel.appendChild(o);});
}
function renderTask(t){
  if(!t)return;
  const has=t.running||(t.output&&t.output.length);
  $('logcard').style.display=has?'':'none';
  if(!has)return;
  pill('pt',t.running?'运行中':(t.code===0?'完成':(t.code==null?'空闲':'失败')),t.running?'warn':(t.code===0?'ok':(t.code==null?'':'err')));
  $('log').textContent=(t.output||[]).join('\n');
  const cEl=$('cancel');
  cEl.style.display=(t.kind==='login'&&t.running&&!t.cancel)?'':'none';
  cEl.disabled=!!t.cancel;
  cEl.textContent=t.cancel?'正在取消…':'取消登录';
  if(t.url){$('loginlink').href=t.url;$('loginurl').style.display='';}else{$('loginurl').style.display='none';}
  $('log').scrollTop=$('log').scrollHeight;
}
async function refresh(){try{S=await api('/api/state');render();if(S.task&&S.task.running)setTimeout(poll,800);}catch(e){toast(e.message,true);}}
async function poll(){try{const t=await api('/api/task');renderTask(t);if(t.running)setTimeout(poll,800);else await refresh();}catch(e){toast(e.message,true);}}
async function waitTask(){
  for(;;){const t=await api('/api/task');renderTask(t);if(!t.running){if(t.code!=null&&t.code!==0)throw new Error('任务失败，请看运行日志');return t;}await new Promise(r=>setTimeout(r,900));}
}
async function run(action,label){
  if(busy)return;busy=true;
  try{toast(label||'开始…');await api(action,{method:'POST',body:'{}'});await waitTask();await refresh();}
  catch(e){toast(e.message,true);}
  finally{busy=false;}
}
async function saveKey(){
  const key=$('key').value.trim(), base=$('base').value.trim();
  if(!key){toast('先粘贴西枢令牌',true);return;}
  try{const j=await api('/api/key',{method:'POST',body:JSON.stringify({key:key,base_url:base})});toast('令牌已保存，余额 ¥'+Number(j.balance).toFixed(2));$('key').value='';await refresh();await afterKey();}
  catch(e){toast(e.message,true);}
}
async function loadProjects(){
  try{const j=await api('/api/projects');S.projects=j.projects;renderProjects();if(!j.projects.length)toast('没有读到画布项目，先在 LibTV 里新建一个再点读取');}
  catch(e){toast(e.message,true);}
}
async function selectProject(uuid){
  try{await api('/api/project',{method:'POST',body:JSON.stringify({uuid:uuid})});await refresh();toast('已选择画布项目');}
  catch(e){toast(e.message,true);}
}
async function makeLauncher(){
  try{const j=await api('/api/launcher',{method:'POST',body:'{}'});await refresh();toast('已生成桌面图标：'+j.path);}
  catch(e){toast(e.message,true);}
}
async function afterKey(){
  if(!S.projects)await loadProjects();
  if(S.projects&&S.projects.length===1&&!S.project_uuid)await selectProject(S.projects[0].uuid);
  if(S.project_uuid&&!S.launcher.exists)await makeLauncher();
  await refresh();
}
async function auto(){
  if(busy)return;busy=true;
  try{
    if(!S)await refresh();
    if(!S.bridge.exists){toast('准备桥接脚本…');await api('/api/ensure-bridge',{method:'POST',body:'{}'});await refresh();}
    if(!S.cli.installed){toast('安装 LibTV 命令行…');await api('/api/install-cli',{method:'POST',body:'{}'});await waitTask();await refresh();}
    if(!S.login.ok){toast('请在弹出的浏览器里登录 LibTV…');await api('/api/login',{method:'POST',body:'{}'});await waitTask();await refresh();}
    if(!S.config.has_key){toast('最后一步：粘贴西枢令牌');$('step3').scrollIntoView({behavior:'smooth',block:'center'});$('key').focus();return;}
    await afterKey();
    toast('配置完成，可以点「开始守候」了');
  }catch(e){toast(e.message,true);}
  finally{busy=false;}
}
$('auto').onclick=auto;
$('install').onclick=()=>run('/api/install-cli','安装 LibTV 命令行…');
$('login').onclick=()=>run('/api/login','打开浏览器登录…');
$('savekey').onclick=saveKey;
$('key').addEventListener('keydown',e=>{if(e.key==='Enter')saveKey();});
$('loadprojects').onclick=loadProjects;
$('newproject').onclick=async()=>{try{const j=await api('/api/project-create',{method:'POST',body:JSON.stringify({name:'西枢出片'})});toast('已新建并选择画布');await refresh();await afterKey();}catch(e){toast(e.message,true);}};
$('projects').onchange=e=>{if(e.target.value)selectProject(e.target.value);};
$('useuuid').onclick=()=>{const u=$('uuid').value.trim();if(!u){toast('先粘贴项目 UUID',true);return;}selectProject(u);};
$('mklauncher').onclick=makeLauncher;
$('start').onclick=async()=>{
  if($('start').disabled)return;
  $('start').disabled=true;
  try{
    await api('/api/start-watch',{method:'POST',body:'{}'});
    startUntil=Date.now()+30000;
    toast('已打开终端窗口，守候中…（30 秒内不会重复打开）');
  }catch(e){toast(e.message,true);}
  finally{if(S)render();setTimeout(function(){if(S)render();},31000);}
};
$('cancel').onclick=async()=>{
  $('cancel').disabled=true;
  try{const j=await api('/api/task-cancel',{method:'POST',body:'{}'});toast(j.message||'正在取消登录…');}
  catch(e){toast(e.message,true);$('cancel').disabled=false;}
};
$('opencanvas').onclick=async()=>{try{const j=await api('/api/open',{method:'POST',body:JSON.stringify({url:S.canvas_url})});}catch(e){toast(e.message,true);}};
refresh();
setInterval(function(){if(!busy&&S&&!(S.task&&S.task.running))refresh();},60000);
</script>
</body>
</html>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "libtv-xishu-setup/" + VERSION

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                         "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
                         "frame-ancestors 'none'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code=200):
        payload = {"ok": True}
        payload.update(obj)
        self._send(code, json.dumps(payload, ensure_ascii=False))

    def _err(self, msg, code=400):
        self._send(code, json.dumps({"ok": False, "message": str(msg)}, ensure_ascii=False))

    def _authed(self):
        if self.headers.get("X-Setup-Token") != TOKEN:
            return False
        origin = self.headers.get("Origin")
        if origin and origin not in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"):
            return False
        return True

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 1024 * 1024:
            raise ValueError("请求太大")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise ValueError("请求不是 JSON")
        return data if isinstance(data, dict) else {}

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if path in ("/", "/index.html"):
            token = urllib.parse.parse_qs(parsed.query).get("t", [""])[0]
            if token != TOKEN:
                return self._err("链接无效：请从终端里显示的地址打开这个页面", 403)
            page = (PAGE.replace("__TOKEN__", TOKEN).replace("__GUIDE__", GUIDE_URL)
                    .replace("__CONSOLE__", CONSOLE_URL).replace("__SIGNUP__", SIGNUP_URL).replace("__SETUP__", SETUP_URL))
            return self._send(200, page, "text/html; charset=utf-8")
        if path == "/favicon.ico":
            return self._send(204, b"")
        if not self._authed():
            return self._err("没有权限", 403)
        if path == "/api/state":
            return self._json(state())
        if path == "/api/task":
            return self._json(task_snapshot())
        if path == "/api/projects":
            try:
                projects = list_projects()
                _cache["projects"] = projects
                return self._json({"projects": projects})
            except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
                return self._err(e)
        if path == "/api/refresh":
            env_state(force=True)
            return self._json(state())
        return self._err("未知接口", 404)

    def do_POST(self):
        if not self._authed():
            return self._err("没有权限", 403)
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        try:
            body = self._body()
        except ValueError as e:
            return self._err(e, 400)
        try:
            if path == "/api/ensure-bridge":
                ok = start_task("bridge", lambda log: ensure_bridge(log))
                return self._json({"task": task_snapshot()}) if ok else self._err("有任务正在运行", 409)
            if path == "/api/install-cli":
                ok = start_task("install", install_cli)
                return self._json({"task": task_snapshot()}) if ok else self._err("有任务正在运行", 409)
            if path == "/api/login":
                ok = start_task("login", login_web)
                return self._json({"task": task_snapshot()}) if ok else self._err("有任务正在运行", 409)
            if path == "/api/task-cancel":
                with _lock:
                    if not _task["running"]:
                        return self._json({"message": "当前没有正在运行的任务"})
                    if _task["kind"] != "login":
                        return self._err("只有登录任务可以取消")
                    _task["cancel"] = True
                return self._json({"message": "正在取消登录"})
            if path == "/api/key":
                key = str(body.get("key") or "").strip().replace("Bearer ", "")
                base = normalize_base(str(body.get("base_url") or ""))
                balance = check_key(key, base)
                cfg = read_config()
                cfg.update({"api_key": key, "base_url": base})
                write_config(cfg)
                _cache["balance"] = balance
                _cache["balance_at"] = time.time()
                _cache["balance_stale"] = False
                return self._json({"balance": balance})
            if path == "/api/project":
                uuid = str(body.get("uuid") or "").strip()
                set_project(uuid)
                return self._json({"project_uuid": uuid})
            if path == "/api/project-create":
                uuid = create_project(str(body.get("name") or "西枢出片"))
                _cache["projects"] = None
                return self._json({"project_uuid": uuid})
            if path == "/api/launcher":
                if not read_config().get("project_uuid"):
                    return self._err("先选择画布项目")
                path_ = make_launcher()
                return self._json({"path": str(path_)})
            if path == "/api/start-watch":
                problem = watch_preflight()
                if problem:
                    return self._err(problem)
                ok = start_watch()
                if not ok:
                    return self._err("没能自动打开终端，请双击桌面图标「西枢出片」")
                _cache["watch_started"] = time.time()
                return self._json({"message": "已打开终端，守候中"})
            if path == "/api/open":
                url = str(body.get("url") or "")
                allowed = (SITE + "/", "https://www.liblib.tv/", "https://www.python.org/")
                if not any(url.startswith(a) for a in allowed):
                    return self._err("地址不在允许范围")
                open_url(url)
                return self._json({"message": "已打开"})
            if path == "/api/quit":
                SHUTDOWN.set()
                return self._json({"message": "已关闭"})
        except RuntimeError as e:
            return self._err(e)
        except (OSError, subprocess.TimeoutExpired) as e:
            return self._err(e)
        return self._err("未知接口", 404)


def main(argv=None):
    global PORT
    ap = argparse.ArgumentParser(prog="libtv_xishu_setup.py", description="LibTV × 西枢词元一键配置向导")
    ap.add_argument("--version", action="version", version=VERSION)
    ap.add_argument("--port", type=int, default=0, help="本地端口（默认随机）")
    ap.add_argument("--no-browser", action="store_true", help="只打印地址，不自动打开浏览器")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    APP_DIR.mkdir(parents=True, exist_ok=True)

    # 后台准备桥接脚本，不阻塞页面打开
    def prepare_bridge():
        try:
            ensure_bridge(lambda m: print(m, flush=True))
        except Exception as e:  # noqa: BLE001 — 页面里可以重试
            print(f"桥接脚本下载失败：{e}", flush=True)

    threading.Thread(target=prepare_bridge, daemon=True).start()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as e:
        print(f"无法监听 127.0.0.1:{args.port}：{e}；请换一个端口，或去掉 --port 使用随机端口。", flush=True)
        return 1
    PORT = server.server_address[1]
    url = f"http://127.0.0.1:{PORT}/?t={TOKEN}"
    print("=" * 60, flush=True)
    print("LibTV × 西枢词元 一键配置", flush=True)
    print(f"在浏览器打开：{url}", flush=True)
    print("配置完成后关掉这个窗口即可；Ctrl+C 可随时退出。", flush=True)
    print("=" * 60, flush=True)

    def shutdown_watch():
        while not SHUTDOWN.is_set():
            time.sleep(0.3)
        server.shutdown()

    threading.Thread(target=shutdown_watch, daemon=True).start()
    if not args.no_browser:
        threading.Timer(0.6, lambda: open_url(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    print("向导已退出。", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
