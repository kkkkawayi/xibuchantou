#!/usr/bin/env python3
"""LibTV × 西枢词元：用西枢词元（西部产投）的 Seedance 接口给 LibTV 画布里的视频节点出片。

LibTV 本身不能填第三方 API Key，所以本工具在画布外面完成生成：
  读 LibTV 视频节点（提示词、模型、模式、比例、清晰度、时长、连进来的图片/视频/音频/文本）
  → 调西枢词元 POST /v1/video/generations（Seedance 2.0 / 2.5，专线）
  → 等出片、下载到本地
  → 用 LibTV 官方 CLI 上传回画布，并把成片写进原视频节点（画布上直接显示）。
费用从西枢词元账户扣，不消耗 LibTV 积分。

依赖：Python 3.8+（只用标准库）、LibTV 官方 CLI `libtv`（已 `libtv login`）。

常用命令（在已 `libtv project use <项目UUID>` 的目录里执行，或每条命令加 -p <项目UUID>）：
  python3 libtv_xishu.py login                 # 保存西枢词元 API Key（sk-…）
  python3 libtv_xishu.py doctor                # 检查 LibTV 登录、项目、西枢余额
  python3 libtv_xishu.py run 镜头1 镜头2        # 给指定视频节点出片
  python3 libtv_xishu.py run -g 第一场          # 给某个分组里的全部视频节点出片
  python3 libtv_xishu.py watch                 # 守候：把节点改名为「西枢 xxx」就自动出片
  python3 libtv_xishu.py fetch <task_id> -n 镜头1  # 程序中断后，按任务 ID 取回成片

接口文档：https://api.xibuchantou.com/market/docs/seedance-yys.html
"""

import argparse
import base64
import concurrent.futures
import datetime
import getpass
import http.client
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

VERSION = "1.0.7"
DEFAULT_BASE_URL = "https://api.xibuchantou.com"
CONFIG_FILE = Path.home() / ".config" / "libtv-xishu" / "config.json"
STATE_DIR = Path(os.environ.get("LIBTV_XISHU_HOME") or (Path.home() / ".libtv-xishu"))
LEGACY_LOG_FILE = Path(".libtv") / "xishu-tasks.jsonl"
MAX_DATA_URL_BYTES = 8 * 1024 * 1024
MAX_REDIRECTS = 3
QUOTA_PER_YUAN = 500000          # 西枢额度单位：500000 = ¥1
INLINE_IMAGE_MAX = 4 * 1024 * 1024   # 不超过 4MB 的图片直接随请求提交
POLL_SECONDS = 8
DEADLINE_SECONDS = 60 * 60
UA = "libtv-xishu/" + VERSION

MODEL_20 = "doubao-seedance-2-0-260128"
MODEL_25 = "doubao-seedance-2-5-260628"
SPECS = {
    # 时长范围、参考素材上限、标准价（元/百万 token）：[480p·720p, 1080p, 480p·720p 含视频输入, 1080p 含视频输入]
    MODEL_20: dict(label="Seedance 2.0", dmin=4, dmax=15, images=9, videos=3, audios=3, draft=False,
                   price=(29.9, 33.15, 18.2, 20.15)),
    MODEL_25: dict(label="Seedance 2.5", dmin=4, dmax=30, images=30, videos=10, audios=10, draft=True,
                   price=(45.5, 50.05, 27.3, 29.9)),
}
RESOLUTIONS = ("480p", "720p", "1080p")
RATIOS = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9", "adaptive")
PIXELS = {  # Seedance 各档实际出片尺寸，用来估算 token
    "480p": {"16:9": 864 * 496, "4:3": 752 * 560, "1:1": 640 * 640, "3:4": 560 * 752, "9:16": 496 * 864, "21:9": 992 * 432},
    "720p": {"16:9": 1280 * 720, "4:3": 1112 * 834, "1:1": 960 * 960, "3:4": 834 * 1112, "9:16": 720 * 1280, "21:9": 1470 * 630},
    "1080p": {"16:9": 1920 * 1080, "4:3": 1664 * 1248, "1:1": 1440 * 1440, "3:4": 1248 * 1664, "9:16": 1080 * 1920, "21:9": 2206 * 946},
}
WATCH_PREFIX = re.compile(r"^\s*西枢[\s:：·・\-_|｜]*")
STATUS_SUFFIX = re.compile(r"[（(]西枢[^）)]*[）)]\s*$")
REF_TAG = re.compile(r"\{\{\s*(Image|Video|Audio|图片|图|视频|音频)\s*(\d+)\s*\}\}", re.I)
REF_WORD = {"image": "图", "图片": "图", "图": "图", "video": "视频", "视频": "视频", "audio": "音频", "音频": "音频"}

_print_lock = threading.Lock()
STOP = threading.Event()  # Ctrl+C 后置位：已提交的任务不再等，提示用 fetch 取回


class Fail(Exception):
    """可以直接给用户看的错误；status 是 HTTP 状态码（网络错误为 0）。"""

    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


def say(*parts):
    with _print_lock:
        print(*parts, flush=True)


def parse_int(value, label, default=None):
    """节点设置里的数字：允许 4 / 4.0 / "4"；不能识别时给中文提示，不抛 traceback。"""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = str(value).strip()
    if re.fullmatch(r"-?\d+(?:\.\d+)?", text):
        return int(float(text))
    raise Fail(f"节点里的{label}「{value}」不是数字")


def is_public_http(url):
    """只允许公网 http(s)：挡住 file:// 本机文件外泄和 localhost / 内网探测。

    只检查字面地址（含 IPv4-mapped IPv6），不对域名做 DNS 解析：
    本机常见 Clash fake-ip，正常域名会解析到 198.18.x，按解析结果拒绝会误杀。
    因此域名仍可能被 DNS rebinding 指到内网，这一残余风险在文档里已写明。
    """
    try:
        p = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    host = p.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        return False
    if "%" in host:  # IPv6 zone id（fe80::1%25en0）
        host = host.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # 数字写法的 IPv4（127.1 / 2130706433 / 0x7f.0.0.1）：不做 DNS 解析也不能放过
        parts = host.split(".")
        if parts and all(re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)", x or "") for x in parts):
            return False
        return True
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10"):
        return False  # 运营商级 NAT（CGNAT），也不是公网
    return not (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """跟随重定向时逐跳检查，最多 MAX_REDIRECTS 跳；指向字面内网就拒绝。"""

    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        if not is_public_http(target):
            raise Fail(f"重定向到非公网地址，已拒绝：{str(target)[:120]}")
        return super().redirect_request(req, fp, code, msg, headers, target)


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler(), _SafeRedirectHandler())


def data_url_bytes(url):
    """data: URL 的实际内容大小（base64 按解码后估算）。不认识的写法按原文长度算。"""
    header, _, payload = str(url).partition(",")
    if ";base64" in header.lower():
        payload = re.sub(r"\s+", "", payload)
        return max(0, len(payload) * 3 // 4 - payload.count("="))
    try:
        return len(urllib.parse.unquote_to_bytes(payload))
    except Exception:  # noqa: BLE001
        return len(payload)


def atomic_write_text(path, text, mode=0o600):
    """临时文件 + os.replace 原子替换；Windows/FAT 上 600 权限可能不生效。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex[:8])
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(str(tmp), str(path))
    except OSError:
        # 失败时保留临时文件（不删除用户文件），方便排查
        raise
    try:
        os.chmod(path, mode)
    except OSError:
        pass


# ---------------------------------------------------------------- 配置

def load_config(args):
    cfg = {}
    if CONFIG_FILE.exists():
        try:
            cfg = json.loads(CONFIG_FILE.read_text("utf-8"))
        except ValueError:
            raise Fail(f"配置文件 {CONFIG_FILE} 不是有效的 JSON，可重新执行 login")
        except OSError as e:
            raise Fail(f"读不了配置文件 {CONFIG_FILE}（{e}）；检查文件权限或重新执行 login")
        if not isinstance(cfg, dict):
            raise Fail(f"配置文件 {CONFIG_FILE} 格式不对，可重新执行 login")
    for field in ("api_key", "base_url"):
        value = cfg.get(field)
        if value is not None and not isinstance(value, str):
            raise Fail(f"配置文件 {CONFIG_FILE} 的 {field} 格式不对，请重新执行 login")
    key = os.environ.get("XISHU_API_KEY") or cfg.get("api_key") or ""
    base = getattr(args, "base_url", None) or os.environ.get("XISHU_BASE_URL") or cfg.get("base_url") or DEFAULT_BASE_URL
    return key.strip().replace("Bearer ", ""), normalize_base(base)


def configured_base():
    """配置文件里已经保存的接口地址（登录换 Key 时沿用，避免经销商站点被重置成默认站）。"""
    try:
        cfg = json.loads(CONFIG_FILE.read_text("utf-8")) if CONFIG_FILE.exists() else {}
    except (ValueError, OSError):
        return ""
    return cfg.get("base_url") if isinstance(cfg, dict) and isinstance(cfg.get("base_url"), str) else ""


def configured_project():
    """配置里保存的画布项目 UUID（一键配置向导写入）；命令行 -p 优先。"""
    try:
        cfg = json.loads(CONFIG_FILE.read_text("utf-8")) if CONFIG_FILE.exists() else {}
    except (ValueError, OSError):
        return ""
    if isinstance(cfg, dict) and isinstance(cfg.get("project_uuid"), str):
        return cfg["project_uuid"]
    return ""


def local_project():
    """当前目录用 libtv project use 绑定的项目（优先于配置里的默认项目）。"""
    p = Path(".libtv") / "project.json"
    try:
        d = json.loads(p.read_text("utf-8")) if p.exists() else {}
    except (ValueError, OSError):
        return ""
    return d.get("projectUuid") if isinstance(d, dict) and isinstance(d.get("projectUuid"), str) else ""


def default_project():
    if (Path(".libtv") / "project.json").exists():
        return None  # 交给 libtv 自己读当前目录绑定
    return configured_project()


def normalize_base(raw):
    raw = raw.strip().rstrip("/")
    if not re.match(r"^https?://[^/\s]+", raw):
        raise Fail("接口地址要以 https:// 开头，例如 https://api.xibuchantou.com")
    if raw.startswith("http://") and not re.match(r"^http://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?(?:/|$)", raw):
        raise Fail("接口地址要用 https://（只有本机调试可以用 http://localhost），否则 API Key 会明文传输")
    # 文档里的 /v1、/api/v3 常被一起粘进来，统一去掉
    return re.sub(r"/(?:v1|api/v3|ark/api/v3)$", "", raw)


def cmd_login(args):
    try:
        key = (args.key or getpass.getpass("西枢词元 API Key（sk-…，输入时不显示）：")).strip().replace("Bearer ", "")
    except EOFError:
        raise Fail("没有输入 API Key；可重试，或设置环境变量 XISHU_API_KEY")
    if not key.startswith("sk-"):
        raise Fail("API Key 应以 sk- 开头，在西枢词元控制台「令牌管理」里创建")
    base = normalize_base(args.base_url or os.environ.get("XISHU_BASE_URL") or configured_base() or DEFAULT_BASE_URL)
    bal = Xishu(base, key).balance()
    cfg = {}
    if CONFIG_FILE.exists():
        try:
            old = json.loads(CONFIG_FILE.read_text("utf-8"))
            cfg = old if isinstance(old, dict) else {}
        except ValueError:
            cfg = {}
    cfg.update({"api_key": key, "base_url": base})  # 保留向导写入的 project_uuid 等字段
    atomic_write_text(CONFIG_FILE, json.dumps(cfg, ensure_ascii=False), 0o600)
    say(f"已保存到 {CONFIG_FILE}；接口 {base}，账户余额 ¥{bal:.2f}")


# ---------------------------------------------------------------- 西枢词元接口

class Xishu:
    def __init__(self, base, key):
        if not key:
            raise Fail("还没有西枢词元 API Key：先执行 `python3 libtv_xishu.py login`，或设置环境变量 XISHU_API_KEY")
        self.base, self.key = base, key

    def call(self, method, path, body=None, timeout=120, what="请求西枢词元"):
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "Authorization": "Bearer " + self.key, "Content-Type": "application/json", "User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw, status, rid = r.read(), r.status, r.headers.get("X-Request-Id", "")
        except urllib.error.HTTPError as e:
            try:
                raw = e.read()
            except (OSError, http.client.HTTPException):
                raw = b""
            status, rid = e.code, e.headers.get("X-Request-Id", "")
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as e:
            raise Fail(f"{what}失败：连不上 {self.base}（{e}）", 0)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise Fail(f"{what}失败：HTTP {status}，返回的不是 JSON（网关或代理页面；稍后重试或检查接口地址）", status)
        if not isinstance(payload, dict):
            raise Fail(f"{what}失败：HTTP {status}，接口返回的结构不认识（不是对象）", status)
        if status >= 400:
            raise Fail(f"{what}失败：{describe_error(payload, status, rid)}", status)
        return payload

    def balance(self):
        d = self.call("GET", "/api/usage/token/", what="查询余额").get("data")
        if not isinstance(d, dict):
            raise Fail("查询余额失败：接口没有返回账户额度（API Key 是否正确？）")
        quota = (d.get("user_quota") or {}).get("total_available") if isinstance(d.get("user_quota"), dict) else None
        if not isinstance(quota, (int, float)):
            raise Fail("查询余额失败：接口没有返回账户额度（API Key 是否正确？）")
        return quota / QUOTA_PER_YUAN

    def transfer(self, url, what):
        """让西枢把公网地址转存成本站 72 小时地址（视频 / 音频 / 大图都走这里）。"""
        p = self.call("POST", "/v1/api/asset/upload", {"URL": url}, timeout=300, what=f"{what}转存")
        got = ((p.get("Result") or {}) if isinstance(p.get("Result"), dict) else {}).get("URL")
        if not got:
            err = ((p.get("ResponseMetadata") or {}).get("Error") or {}).get("Message") or "接口没有返回地址"
            if any(k in str(err).lower() for k in ("30mb", "size", "large", "超过", "太大")):
                err += "（本站转存上限 30MB，请先压缩参考视频 / 音频）"
            raise Fail(f"{what}转存失败：{err}")
        return got

    def submit(self, body):
        p = self.call("POST", "/v1/video/generations", body, what="提交视频任务")
        tid = p.get("task_id") or p.get("id")
        if not tid:
            raise Fail("提交成功但没有返回任务 ID，请到西枢控制台「任务日志」确认，避免重复提交")
        return tid, p.get("upstream_task_id") or ""

    def wait(self, tid, log):
        deadline, last = time.time() + DEADLINE_SECONDS, ""
        time.sleep(5)
        while True:
            if STOP.is_set():
                raise Fail(f"已中断；任务 {tid} 仍在西枢后台，可用 fetch {tid} 取回（不会重复扣费）")
            if time.time() > deadline:
                raise Fail(f"等了 60 分钟还没出片，任务 {tid} 可能仍在排队；稍后用 fetch {tid} 取回")
            try:
                p = self.call("GET", "/v1/video/generations/" + tid, timeout=60, what="查询任务")
            except Fail as e:
                if e.status == 0 or e.status == 429 or (e.status or 0) >= 500:
                    time.sleep(POLL_SECONDS)  # 网络抖动 / 网关 5xx / 限流：继续等，不判失败
                    continue
                raise
            d = p.get("data")
            if not isinstance(d, dict):
                time.sleep(POLL_SECONDS)  # 结构异常但 HTTP 200：等下一轮（任务多半还在跑）
                continue
            st = str(d.get("status") or "").upper()
            if st != last:
                log(f"任务 {tid} 状态 {st or '?'}")
                last = st
            if st == "SUCCESS":
                inner = d.get("data") if isinstance(d.get("data"), dict) else {}
                content = inner.get("content") if isinstance(inner.get("content"), dict) else {}
                url = d.get("result_url") or content.get("video_url")
                if not url:
                    raise Fail(f"任务 {tid} 已成功，但没有返回视频地址")
                return url, p.get("upstream_task_id") or ""
            if st in ("FAILURE", "FAILED", "CANCELLED", "EXPIRED"):
                inner = d.get("data") if isinstance(d.get("data"), dict) else {}
                err = inner.get("error") if isinstance(inner.get("error"), dict) else {}
                up = err.get("code") or ""
                reason = d.get("fail_reason") or st
                raise Fail(f"视频生成失败：{reason}{'（' + up + '）' if up else ''}；费用已自动退回。任务 {tid}")
            time.sleep(POLL_SECONDS)


def describe_error(payload, status, rid):
    err = payload.get("error") if isinstance(payload.get("error"), dict) else {}
    msg = err.get("message") or payload.get("message") or ""
    if not msg:
        meta = ((payload.get("ResponseMetadata") or {}).get("Error") or {})
        msg = meta.get("Message") or ""
    code = err.get("code") or payload.get("code") or ""
    param = err.get("param") or ""
    rid = err.get("request_id") or rid
    hint = {401: "（API Key 无效或已禁用）", 403: "（没有权限或余额不足）", 429: "（请求太频繁或并发已满，请稍后再试）"}.get(status, "")
    parts = [msg or f"HTTP {status}"]
    if code:
        parts.append(f"code={code}")
    if param:
        parts.append(f"param={param}")
    if rid:
        parts.append(f"请求ID {rid}")
    return "，".join(str(x) for x in parts) + hint


# ---------------------------------------------------------------- LibTV CLI

class Libtv:
    def __init__(self, project=None, group=None):
        self.bin = find_libtv()
        self.project, self.group = project, group

    def run(self, *args, scope=True, timeout=600):
        cmd = [self.bin, *args]
        if scope and self.project:
            cmd += ["-p", self.project]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            raise Fail(f"libtv {args[0] if args else ''} 超过 {timeout} 秒没有结束；可重试，已提交的任务不受影响")
        except OSError as e:
            raise Fail(f"运行 libtv 失败（{e}）：{self.bin}")
        out = r.stdout.strip()
        if r.returncode != 0:
            err = (r.stderr.strip() or out or f"退出码 {r.returncode}").splitlines()[-1]
            raise Fail(f"libtv {args[0]} 失败：{err}")
        candidates = []
        if "{" in out and "}" in out:
            candidates.append(out[out.index("{"):out.rindex("}") + 1])  # CLI 前后可能有提示文字
        candidates.append(out)
        if out:
            candidates.append(out.splitlines()[-1])
        for chunk in candidates:
            try:
                value = json.loads(chunk)
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
        return {"raw": out}

    def node(self, ref):
        if str(ref).startswith("-"):
            raise Fail(f"节点「{ref}」以 - 开头会被 libtv 当成参数，请改用节点 id")
        d = self.run("node", ref, *(["-g", self.group] if self.group else []))
        if "data" not in d:
            raise Fail(f"画布里没找到节点「{ref}」（按节点名或 id 精确匹配）")
        return d

    def nodes(self, group=None):
        args = ["node", "list"] + (["-g", group] if group else [])
        v = self.run(*args).get("nodes")
        return v if isinstance(v, list) else []

    def upload(self, name, path):
        if str(name).startswith("-"):
            raise Fail(f"上传名「{name}」以 - 开头会被 libtv 当成参数，请改名")
        d = self.run("upload", name, "-f", str(path), "-t", "video", timeout=1800)
        if not d.get("cdnUrl"):
            raise Fail("上传回 LibTV 失败：没有返回地址")
        return d

    def set_urls(self, key, urls):
        self.run("node", key, "-u", "url=" + json.dumps(urls, ensure_ascii=False))

    def rename(self, key, name):
        self.run("node", key, "--name", name)

    def delete(self, key):
        self.run("node", "delete", key)


def find_libtv():
    cands = [os.environ.get("LIBTV_BIN")]
    cli_dir = os.environ.get("LIBTV_CLI_INSTALL_DIR")
    if cli_dir:
        cands += [str(Path(cli_dir) / "libtv"), str(Path(cli_dir) / "libtv.exe")]
    cands += [shutil.which("libtv"), str(Path.home() / ".libtv" / "libtv"),
              str(Path.home() / ".libtv" / "libtv.exe")]
    for cand in cands:
        if cand and Path(cand).exists():
            return cand
    raise Fail("找不到 LibTV CLI（libtv）。安装：curl -fL https://liblibai-web-static.liblib.cloud/cli/latest/install-libtv-cli.sh | sh"
               "，然后 libtv login web；装在别处可设环境变量 LIBTV_BIN 或 LIBTV_CLI_INSTALL_DIR")


# ---------------------------------------------------------------- 节点 → 西枢请求

def pick_model(params, override):
    if override:
        o = override.strip().lower()
        if o in ("2", "2.0", "20", "seedance2.0", "seedance-2.0"):
            return MODEL_20, False
        if o in ("2.5", "25", "seedance2.5", "seedance-2.5"):
            return MODEL_25, False
        if o in ("2.5-draft", "2.5样片", "draft"):
            return MODEL_25, True
        return override.strip(), False
    m = str(params.get("model") or "").lower()
    if not m:
        raise Fail("节点里没有选模型：请在节点里选 Seedance 2.0 / 2.5，或加 --model 2.0 / 2.5")
    if "seedance" in m or m.startswith("star-video"):
        is25 = "2.5" in m
        wants_draft = "draft" in m or "样片" in m
        if wants_draft and not is25:
            raise Fail(f"节点选的是「{params.get('model')}」：样片模式只有 Seedance 2.5 支持，请改选 2.5 样片")
        return (MODEL_25 if is25 else MODEL_20), wants_draft
    raise Fail(f"节点选的是「{params.get('model')}」，西枢词元只提供 Seedance 2.0 / 2.5。"
               "请在节点里改选 Seedance 模型，或加 --model 2.0 / 2.5 强制使用")


def fetch_bytes(url, limit=200 * 1024 * 1024):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with _OPENER.open(req, timeout=300) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise Fail(f"素材太大：{url}")
    return data


def sniff_image(data):
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:2] == b"BM":
        return "image/bmp"
    return None


def media_url(xs, url, kind, what):
    """LibTV 素材地址 → 西枢能用的地址。LibTV CDN 回 application/octet-stream，所以不直接给上游。"""
    if not url:
        raise Fail(f"{what}还没有内容（节点里没有图片/视频地址）")
    if url.startswith("asset://"):
        return url
    if url.startswith("data:"):
        size = data_url_bytes(url)
        if size > MAX_DATA_URL_BYTES:
            raise Fail(f"{what}的 data: 内容约 {size // 1048576}MB，超过 8MB 上限；请先压缩再连进节点")
        return url
    if not is_public_http(url):
        raise Fail(f"{what}地址不是公网 http(s)：{str(url)[:120]}（本机文件或内网地址不会上传）")
    if kind == "image":
        try:
            data = fetch_bytes(url, INLINE_IMAGE_MAX)
            mime = sniff_image(data)
            if mime:
                return f"data:{mime};base64,{base64.b64encode(data).decode()}"
        except (Fail, urllib.error.URLError, OSError, http.client.HTTPException):
            pass  # 太大或下载失败，交给西枢转存
    return xs.transfer(url, what)


def text_of(item):
    """textList 的一项 → 文本。正常是 content: string[]，这里也兼容对象和字符串。"""
    c = item.get("content") if isinstance(item, dict) else item
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        out = []
        for x in c:
            if isinstance(x, str):
                out.append(x)
            elif isinstance(x, dict):
                out.append(str(x.get("text") or x.get("content") or ""))
            else:
                out.append(str(x))
        return "".join(out)
    return str(c or "")


def build_request(xs, node, model_override=None, resolve_media=True, video_secs=None):
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    if data.get("type") != "video":
        raise Fail(f"节点「{data.get('name')}」不是视频节点（type={data.get('type')}）")
    p = data.get("params") if isinstance(data.get("params"), dict) else {}
    st = p.get("settings") if isinstance(p.get("settings"), dict) else {}
    model, draft = pick_model(p, model_override)
    spec = SPECS.get(model)

    def media_list(key):
        return [x.get("url") for x in (p.get(key) or []) if isinstance(x, dict)]

    images = media_list("imageList")
    videos = media_list("videoList")
    audios = media_list("audioList")
    mode = str(p.get("modeType") or ("text2video" if not (images or videos or audios) else "mixed2video"))
    follow_source = mode in ("videoEdit2video", "videoExtend2video")  # 编辑/延长：比例、时长跟随原视频

    roles = []  # (kind, url, role, 说明)
    if mode == "text2video":
        pass
    elif mode == "singleImage2video":
        if len(images) != 1 or videos or audios:
            raise Fail("图生视频模式要求只连 1 张图片")
        roles.append(("image", images[0], "first_frame", "首帧图"))
    elif mode == "frames2video":
        if not 1 <= len(images) <= 2 or videos or audios:
            raise Fail("首尾帧模式要求连 1–2 张图片（第 1 张首帧、第 2 张尾帧）")
        roles.append(("image", images[0], "first_frame", "首帧图"))
        if len(images) == 2:
            roles.append(("image", images[1], "last_frame", "尾帧图"))
    else:  # image2video / mixed2video / video2video / videoEdit2video / videoExtend2video / audio2video
        roles += [("image", u, "reference_image", f"参考图{i + 1}") for i, u in enumerate(images)]
        roles += [("video", u, "reference_video", f"参考视频{i + 1}") for i, u in enumerate(videos)]
        roles += [("audio", u, "reference_audio", f"参考音频{i + 1}") for i, u in enumerate(audios)]
    if spec:
        refs = [r for r in roles if r[2].startswith("reference")]
        for kind, cap, name in (("image", spec["images"], "参考图"), ("video", spec["videos"], "参考视频"), ("audio", spec["audios"], "参考音频")):
            n = sum(1 for r in refs if r[0] == kind)
            if n > cap:
                raise Fail(f"{spec['label']} 最多 {cap} 个{name}，节点连了 {n} 个")

    prompt = str(p.get("prompt") or "").strip()
    texts = [text_of(t).strip() for t in p.get("textList") or []]
    prompt = "\n".join(x for x in [prompt] + [t for t in texts if t] if x)
    prompt = REF_TAG.sub(lambda m: REF_WORD[m.group(1).lower()] + m.group(2), prompt)
    if not prompt:
        raise Fail(f"节点「{data.get('name')}」没有提示词：请在节点里写提示词，或连一个文本节点")

    meta = {}
    res = str(st.get("resolution") or "").lower()
    if draft:
        res = "480p"
        meta["draft"] = True
    if res:
        if res not in RESOLUTIONS:
            raise Fail(f"西枢专线支持 480p / 720p / 1080p，节点选的是 {res}（4k 暂未开放）")
        meta["resolution"] = res
    ratio = str(st.get("ratio") or "").lower()
    if ratio and not follow_source:
        if ratio not in RATIOS:
            raise Fail(f"画面比例 {ratio} 不支持，可选 {' / '.join(RATIOS)}")
        meta["ratio"] = ratio
    dur = st.get("duration")
    if dur not in (None, "") and not follow_source:
        if isinstance(dur, str) and dur.strip().lower() in ("auto", "自动", "智能"):
            dur = -1
        else:
            dur = parse_int(dur, "时长")
        if dur <= 0:
            dur = -1  # LibTV 的「Auto」= Seedance 智能时长
        elif spec and not spec["dmin"] <= dur <= spec["dmax"]:
            raise Fail(f"{spec['label']} 时长是 {spec['dmin']}–{spec['dmax']} 秒，节点设的是 {dur} 秒")
        meta["duration"] = dur
    snd = st.get("enableSound")
    if isinstance(snd, bool):
        meta["generate_audio"] = snd
    elif isinstance(snd, str):
        s = snd.strip().lower()
        if s in ("on", "true", "1", "开启"):
            meta["generate_audio"] = True
        elif s in ("off", "false", "0", "关闭"):
            meta["generate_audio"] = False
    meta["watermark"] = False

    content = []
    for kind, url, role, what in roles:
        u = media_url(xs, url, kind, what) if resolve_media else url
        content.append({"type": f"{kind}_url", f"{kind}_url": {"url": u}, "role": role})
    if content:
        meta["content"] = content
    count = parse_int(p.get("count"), "生成条数", 1)
    if count not in (1, 2, 4):
        raise Fail(f"生成条数只支持 1 / 2 / 4 条，节点里设的是 {count}；请改节点设置（不会自动截断）")
    ref_videos = [r for r in roles if r[2] == "reference_video"]
    secs = list(video_secs or [])[:len(ref_videos)]
    secs += [None] * (len(ref_videos) - len(secs))
    est = estimate(model, meta, secs)
    return {"model": model, "prompt": prompt, "metadata": meta}, count, est


def estimate(model, meta, video_secs):
    """按 Seedance 计 token 的方式估价：出片像素 × (秒×24+1)/1024；参考视频的时长也计 token（按出片尺寸估）。"""
    spec = SPECS.get(model)
    if not spec:
        return None
    res = meta.get("resolution", "720p")
    table = PIXELS.get(res, PIXELS["720p"])
    if model == MODEL_25 and res == "480p":
        table = dict(table, **{"16:9": 854 * 480, "9:16": 480 * 854})  # 2.5 的 480p 出片是 854×480
    px = table.get(meta.get("ratio", "16:9"), table["16:9"])  # adaptive 按 16:9 估
    secs = meta.get("duration", 5)
    if not isinstance(secs, (int, float)):
        secs = 5
    if secs <= 0:
        secs = spec["dmax"]  # Auto（-1）= 模型自选，按最长时长估，防止绕过费用上限
    tokens = px * (secs * 24 + 1) / 1024
    ref_secs = 0.0
    for v in video_secs:
        try:
            ref_secs += float(v) if v else secs
        except (TypeError, ValueError):
            ref_secs += secs
    tokens += ref_secs * 24 * px / 1024
    price = spec["price"][(2 if video_secs else 0) + (1 if res == "1080p" else 0)]
    return tokens * price / 1e6


def ref_video_secs(lt, node):
    """参考视频的时长（LibTV 上传的资源节点里有 durationSec），拿不到就返回 None。"""
    out = []
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    params = data.get("params") if isinstance(data.get("params"), dict) else {}
    for item in params.get("videoList") or []:
        if not isinstance(item, dict):
            out.append(None)
            continue
        nid = item.get("nodeId")
        if not nid:
            out.append(None)
            continue
        sec = None
        try:
            node_data = lt.node(str(nid)).get("data") or {}
            meta = node_data.get("resourceMeta") if isinstance(node_data.get("resourceMeta"), dict) else {}
            items = meta.get("items")
            if isinstance(items, list) and items and isinstance(items[0], dict):
                sec = items[0].get("durationSec")
            if sec is not None:
                sec = float(sec)
        except (Fail, TypeError, ValueError):
            sec = None
        out.append(sec)
    return out


# ---------------------------------------------------------------- 出片 + 写回画布

def safe_name(s):
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f\s]+', "_", str(s or "")).strip("._")[:40]
    return s or "video"


LOG_FILE = STATE_DIR / "xishu-tasks.jsonl"
_LOCK_HANDLE = None
_LOCK_PATH = None


def acquire_instance_lock(what="守候/出片"):
    """run / watch 的单实例锁：STATE_DIR/xishu.lock，非阻塞独占。

    第二个进程（或同进程的第二个线程）会立刻失败并提示，避免两个 watch
    同时处理同一批节点、重复扣费。
    """
    global _LOCK_HANDLE, _LOCK_PATH
    if _LOCK_HANDLE is not None:
        raise Fail(f"已有一个{what}进程在运行（锁文件 {_LOCK_PATH}）；"
                   "关掉原来的终端窗口（或等它结束）再试，避免重复出片、重复扣费")
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        path = STATE_DIR / "xishu.lock"
        f = open(str(path), "a+b")
    except OSError as e:
        raise Fail(f"无法创建锁文件（{e}）：检查 {STATE_DIR} 是否可写")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0, os.SEEK_END)
            if f.tell() == 0:
                f.write(b"0")
                f.flush()
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, IOError):
        f.close()
        raise Fail(f"已有一个{what}进程在运行（锁文件 {path}）；"
                   "关掉原来的终端窗口（或等它结束）再试，避免重复出片、重复扣费")
    _LOCK_HANDLE, _LOCK_PATH = f, path
    return f


def release_instance_lock():
    global _LOCK_HANDLE, _LOCK_PATH
    if _LOCK_HANDLE is None:
        return
    try:
        if os.name == "nt":
            import msvcrt
            _LOCK_HANDLE.seek(0)
            msvcrt.locking(_LOCK_HANDLE.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(_LOCK_HANDLE.fileno(), fcntl.LOCK_UN)
    except (OSError, IOError):
        pass
    try:
        _LOCK_HANDLE.close()
    except OSError:
        pass
    _LOCK_HANDLE = None
    _LOCK_PATH = None


def node_urls(node):
    """节点 data.url 统一成列表（正常是 string[]，老数据可能是字符串）。"""
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    u = data.get("url")
    if isinstance(u, str):
        return [u]
    return [x for x in u if isinstance(x, str)] if isinstance(u, list) else []


def node_key_of(node):
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    key = node.get("nodeKey") or data.get("nodeKey")
    if not key:
        raise Fail("LibTV 返回的节点没有 nodeKey，无法写回；请升级 LibTV CLI")
    return key


def node_name_of(node, fallback=""):
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    return data.get("name") or fallback


def append_log(row):
    path = LOG_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def download(url, path):
    if not is_public_http(url):
        raise Fail(f"成片地址不是公网 http(s)：{str(url)[:120]}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with _OPENER.open(req, timeout=600) as r, tmp.open("wb") as f:
            shutil.copyfileobj(r, f)
        tmp.replace(path)
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as e:
        raise Fail(f"下载成片失败（{e}）：{str(url)[:160]}")
    return path


def write_back(lt, node_key, node_name, files, keep_upload, log):
    """成片上传到 LibTV，地址写进原视频节点（新的在前，保留以前的结果）。

    先全部上传并 set_urls，再 best-effort 清理上传产生的临时节点：
    单个上传失败只警告，成功的那几条照常写回；清理失败不影响成片。
    """
    new_urls, temps, failed = [], [], []
    for i, f in enumerate(files):
        try:
            up = lt.upload(f"{node_name}·西枢成片{'' if len(files) == 1 else i + 1}", f)
            cdn = up.get("cdnUrl") if isinstance(up, dict) else None
            if not cdn:
                raise Fail("没有返回地址")
            new_urls.append(cdn)
            temp = up.get("nodeKey")
            if temp:
                temps.append(temp)
        except Exception as e:  # noqa: BLE001 — 一条上传失败不能丢掉其它已上传/已出片的结果
            failed.append(f"{f.name}：{e}")
    if not new_urls:
        raise Fail("上传回 LibTV 全部失败：" + "；".join(failed))
    if failed:
        log(f"警告：{len(failed)} 条没有上传回 LibTV（成片仍在 xishu-out/）：" + "；".join(failed))
    old = node_urls(lt.node(node_key))
    urls = new_urls + [u for u in old if u not in new_urls]
    lt.set_urls(node_key, urls[:10])
    append_log({"time": now(), "event": "written", "node": node_name, "node_key": node_key, "cdn_urls": new_urls})
    if not keep_upload:
        for temp in temps:  # 只借上传拿 LibTV 地址；文件仍在 LibTV 存储里，删的是临时节点
            try:
                lt.delete(temp)
            except Fail as e:
                log(f"提示：清理上传临时节点失败（不影响成片，可到画布手动删）：{e}")
    try:
        if new_urls and new_urls[0] not in node_urls(lt.node(node_key)):
            log("提示：写回后没读到新地址（LibTV 可能还没同步），刷新画布确认；本机成片已保存在 xishu-out/")
    except Fail as e:
        log(f"提示：写回后回读节点失败（{e}），刷新画布确认；本机成片已保存在 xishu-out/")
    log(f"已写回画布节点「{node_name}」：{new_urls[0]}（刷新画布页面后可见）")
    return new_urls


def load_written():
    """节点 → 最近一次写回的 LibTV 成片地址（来自任务记录）。

    先读旧版当前目录 `.libtv/xishu-tasks.jsonl`（兼容），再读 STATE_DIR 里的新记录，
    新记录覆盖旧记录。
    """
    out = {}
    for path in (LEGACY_LOG_FILE, LOG_FILE):
        try:
            lines = path.read_text("utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            urls = row.get("cdn_urls")
            if row.get("event") == "written" and row.get("node_key") and isinstance(urls, list):
                out[row["node_key"]] = [u for u in urls if isinstance(u, str)]
    return out


def restore_urls(lt, node_key, prev):
    """把记录里的成片放回节点（网页旧状态盖掉成片时用），返回是否有改动。"""
    cur = node_urls(lt.node(node_key))
    if all(u in cur for u in prev):
        return False
    lt.set_urls(node_key, (prev + [u for u in cur if u not in prev])[:10])
    return True


def generate(xs, lt, ref, args, log_prefix=""):
    node = lt.node(ref)
    key, name = node_key_of(node), node_name_of(node, ref)

    def log(msg):
        say(f"{log_prefix}[{name}] {msg}")

    body, count, est = build_request(xs, node, args.model, resolve_media=not args.dry_run,
                                     video_secs=ref_video_secs(lt, node))
    m = body["metadata"]
    auto_note = ""
    if m.get("duration") == -1 and body["model"] in SPECS:
        auto_note = f"（Auto 按最长 {SPECS[body['model']]['dmax']} 秒估）"
    log(f"{body['model']} {m.get('resolution', '默认720p')} {m.get('ratio', '默认比例')} "
        f"{m.get('duration', '默认')}s ×{count} 条" + (f"，预计约 ¥{est * count:.2f}（按标准价估算）{auto_note}" if est else ""))
    check_cost(est, count, args, name)
    if args.dry_run:
        shown = json.loads(json.dumps(body))
        for c in shown["metadata"].get("content", []):
            for v in c.values():
                if isinstance(v, dict) and str(v.get("url", "")).startswith("data:"):
                    v["url"] = v["url"][:40] + "…"
        log("试运行，不提交：\n" + json.dumps(shown, ensure_ascii=False, indent=2))
        return []

    tasks, err = submit_tasks(xs, body, count, key, name, log)
    if not tasks:
        raise err or Fail("没有提交任何任务")
    urls = finish(xs, lt, key, name, tasks, args, log)
    if err:
        log(f"警告：{count - len(tasks)} 条没有提交（{err}）；已提交的 {len(tasks)} 条已处理")
    return urls


def submit_tasks(xs, body, count, key, name, log):
    """提交 count 条；部分失败时保留已提交的，避免重复扣费。

    提交前先写一条 event="submitting" 记录（client_id / 时间 / 模型 / 节点，不含提示词与 Key）。
    网络中断或 5xx 时请求可能已被上游受理，提示先到控制台任务日志确认，不自动重试。
    """
    tasks, err = [], None
    for _ in range(count):
        if STOP.is_set():
            err = Fail("已中断，剩余条数不再提交")
            break
        client_id = uuid.uuid4().hex
        append_log({"time": now(), "event": "submitting", "client_id": client_id,
                    "node": name, "node_key": key, "model": body["model"]})
        try:
            tid, up = xs.submit(body)
        except Fail as e:
            if e.status == 0 or (e.status or 0) >= 500:
                err = Fail(f"{e}\n提交请求可能已被受理（网络中断或网关错误，响应丢失）。"
                           f"先到西枢控制台「任务日志」按时间和模型确认有没有这条任务（本机 client_id {client_id}），"
                           "再决定是否重试；直接重试可能重复扣费。")
            else:
                err = e
            break
        log(f"已提交任务 {tid}{' / ' + up if up else ''}（client_id {client_id}）")
        append_log({"time": now(), "node": name, "node_key": key, "task_id": tid, "upstream_task_id": up, "model": body["model"]})
        tasks.append(tid)
    return tasks, err


def finish(xs, lt, key, name, tasks, args, log):
    out_dir = Path(args.out)
    done, errors = [], []
    if tasks:
        ex = concurrent.futures.ThreadPoolExecutor(max_workers=len(tasks))
        futs = {ex.submit(xs.wait, t, log): t for t in tasks}
        try:
            for fut in concurrent.futures.as_completed(futs):
                tid = futs[fut]
                try:
                    url, up = fut.result()
                    done.append((tid, url, up))
                except Exception as e:  # noqa: BLE001 — 一条失败不能丢掉其它已出片、已扣费的结果
                    errors.append(f"任务 {tid}：{e}")
        finally:
            ex.shutdown(wait=True)
    files = []
    for tid, url, up in done:
        try:
            f = download(url, out_dir / f"{safe_name(name)}-{safe_name(up or tid)}.mp4")
            log(f"已下载 {f}")
            files.append(f)
        except Fail as e:
            errors.append(f"任务 {tid}：{e}")
    urls = []
    if files:
        try:
            urls = write_back(lt, key, name, files, args.keep_upload, log)
        except Fail as e:
            errors.append(f"写回画布失败：{e}（成片已保存在 {out_dir}/）")
    if errors:
        msg = f"{len(errors)} 条没有完成：\n  " + "\n  ".join(errors)
        if urls:
            log(f"警告：{msg}\n已成功的 {len(urls)} 条已写回画布")
            return urls
        raise Fail(msg)
    return urls


def check_cost(est, count, args, name):
    if est and est * count > args.max_cost:
        extra = "（watch 模式要重启命令才生效）" if getattr(args, "watch_mode", False) else ""
        raise Fail(f"节点「{name}」预计约 ¥{est * count:.2f}，超过单节点上限 ¥{args.max_cost:g}（防止误设 1080p / 长时长 / 多条）。"
                   f"确认无误请加 --max-cost {int(est * count) + 1}{extra}")


def now():
    return datetime.datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------- 子命令

def make(args):
    key, base = load_config(args)
    return Xishu(base, key), Libtv(args.project or default_project(), getattr(args, "group", None))


def cmd_run(args):
    acquire_instance_lock("守候/出片")
    xs, lt = make(args)
    refs, names = list(dict.fromkeys(args.nodes)), {}
    if args.group and not refs:
        vids = [n for n in lt.nodes(args.group) if isinstance(n, dict) and n.get("type") == "video" and n.get("id")]
        refs, names = [n["id"] for n in vids], {n["id"]: n.get("name") or n["id"] for n in vids}
        if not refs:
            raise Fail(f"分组「{args.group}」里没有视频节点")
    if not refs:
        raise Fail("请写要出片的视频节点名（或 -g 分组名）")
    failed = 0
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.parallel))
    futs = {}
    try:
        for r in refs:
            futs[ex.submit(generate, xs, lt, r, args)] = r
        for fut in concurrent.futures.as_completed(futs):
            try:
                fut.result()
            except Exception as e:  # noqa: BLE001 — 一个节点失败不影响其它节点
                failed += 1
                say(f"[{names.get(futs[fut], futs[fut])}] 失败：{e}")
    except KeyboardInterrupt:
        STOP.set()
        say(f"\n已中断：已提交的任务仍在西枢后台，ID 见 {LOG_FILE}；用 fetch 取回，不会重复扣费")
        return 130
    finally:
        for f in futs:
            f.cancel()
        ex.shutdown(wait=True)
    if failed:
        raise Fail(f"{failed} 个节点没出片，见上面的原因")


def cmd_fetch(args):
    xs, lt = make(args)
    node = lt.node(args.node)
    key = node_key_of(node)
    name = node_name_of(node, args.node)
    finish(xs, lt, key, name, [args.task_id], args, lambda m: say(f"[{name}] {m}"))
    if name.endswith("（西枢生成中）"):
        new = name[:-len("（西枢生成中）")].rstrip() + "（西枢）"
        lt.rename(key, new)
        say(f"[{name}] 已改名「{new}」")


def cmd_restore(args):
    lt = Libtv(args.project or default_project(), args.group)
    node = lt.node(args.node)
    key, name = node_key_of(node), node_name_of(node, args.node)
    prev = load_written().get(key)
    if not prev:
        raise Fail(f"任务记录 {LOG_FILE}（以及旧版 ./.libtv/xishu-tasks.jsonl）里没有节点「{name}」的成片")
    if restore_urls(lt, key, prev):
        say(f"[{name}] 已放回 {len(prev)} 条成片，刷新画布页面即可看到")
    else:
        say(f"[{name}] 成片都在节点上，无需恢复；看不到请刷新画布页面")


def cmd_watch(args):
    acquire_instance_lock("守候/出片")
    xs, lt = make(args)
    if args.interval < 1:
        raise Fail("--interval 至少 1 秒")
    busy, lock = set(), threading.Lock()
    written = load_written()
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.parallel))

    try:
        first = [n for n in lt.nodes(args.group) if isinstance(n, dict)
                 and n.get("type") == "video" and WATCH_PREFIX.match(n.get("name") or "")]
    except Fail as e:
        raise Fail(f"读取画布失败：{e}")
    if first and not args.yes:
        say("画布里已有这些带「西枢」前缀的视频节点，启动后会立即开始出片：")
        for n in first:
            say(f"  · {n.get('name')}")
        if not sys.stdin.isatty():
            raise Fail("非交互运行请加 --yes 确认，或先把这些节点改名去掉「西枢」前缀")
        try:
            input("回车开始，Ctrl+C 取消：")
        except (EOFError, KeyboardInterrupt):
            say("已取消")
            return
    say(f"守候中：把视频节点改名为「西枢 + 名字」（如「西枢 镜头3」）就会自动出片；每 {args.interval} 秒检查一次，Ctrl+C 退出")

    def job(nid, base):
        def log(m):
            say(f"[{base}] {m}")
        try:
            node = lt.node(nid)
            body, count, est = build_request(xs, node, args.model, video_secs=ref_video_secs(lt, node))
            check_cost(est, count, args, base)
            log("开始出片" + (f"，预计约 ¥{est * count:.2f}（按标准价估算）" if est else ""))
            tasks, err = submit_tasks(xs, body, count, nid, base, log)
            if not tasks:
                raise err or Fail("没有提交任何任务")
            urls = finish(xs, lt, nid, base, tasks, args, log)
            if err:
                log(f"警告：{count - len(tasks)} 条没有提交（{err}）")
            with lock:
                written[nid] = urls
            lt.rename(nid, f"{base}（西枢）")
        except Exception as e:  # noqa: BLE001 — 守候不能因为一个节点退出
            log(f"失败：{e}")
            try:
                lt.rename(nid, f"{base}（西枢失败）")
            except Exception:  # noqa: BLE001
                pass
        finally:
            with lock:
                busy.discard(nid)

    while True:
        try:
            for n in lt.nodes(args.group):
                if not isinstance(n, dict):
                    continue
                name, nid = n.get("name") or "", n.get("id")
                if not nid or n.get("type") != "video" or not WATCH_PREFIX.match(name):
                    continue
                with lock:  # 只有主线程往 busy 里加，任务线程只删
                    if nid in busy:
                        continue
                    prev = written.get(nid)
                base = STATUS_SUFFIX.sub("", WATCH_PREFIX.sub("", name)).strip() or "镜头"
                try:
                    # 网页没刷新时编辑节点，会把成片和名字一起盖回旧状态（名字又带「西枢」）。
                    # 节点上没有上次写回的成片 = 被旧页面覆盖，不是要重新生成：放回成片，不扣费。
                    if prev and restore_urls(lt, nid, prev):
                        lt.rename(nid, f"{base}（西枢）")
                        say(f"[{base}] 没刷新的画布页面把成片盖掉了，已放回（没有重新生成）。请刷新画布页面再编辑；"
                            f"要重新生成，刷新后再改名为「西枢 {base}」")
                        continue
                    lt.rename(nid, f"{base}（西枢生成中）")
                except Fail as e:
                    say(f"[{base}] 跳过本轮：{e}")
                    continue
                with lock:
                    busy.add(nid)
                say(f"[{base}] 开始出片")
                pool.submit(job, nid, base)
            time.sleep(args.interval)
        except Fail as e:
            say(f"读取画布失败（稍后重试）：{e}")
            time.sleep(args.interval)
        except KeyboardInterrupt:
            with lock:
                left = len(busy)
            if not left:
                say("已退出")
                return
            say(f"还有 {left} 个节点在出片，等它们写回画布后退出；再按一次 Ctrl+C 立即退出（之后用 fetch 取回，不会重复扣费）")
            try:
                pool.shutdown(wait=True)
            except KeyboardInterrupt:
                os._exit(130)
            return


def cmd_doctor(args):
    ok = True
    try:
        lt = Libtv(args.project or default_project())
        say(f"✓ LibTV CLI：{lt.bin}（{lt.run('--version', scope=False).get('raw', '')}）")
        info = lt.run("account", "info", scope=False)
        acc = info.get("activeAccount") if isinstance(info.get("activeAccount"), dict) else {}
        member = acc.get("memberAccount") if isinstance(acc.get("memberAccount"), dict) else {}
        user = info.get("user") if isinstance(info.get("user"), dict) else {}
        say(f"✓ LibTV 已登录：{user.get('nickname', '')}（{member.get('memberName', '')}）")
        proj = args.project or local_project() or configured_project()
        if not proj and Path(".libtv/project.json").exists():
            try:
                cfg = json.loads(Path(".libtv/project.json").read_text("utf-8"))
                proj = cfg.get("projectUuid") if isinstance(cfg, dict) else None
            except (ValueError, OSError):
                proj = None
        if proj:
            say(f"✓ 画布项目：{proj}，{len(lt.nodes())} 个节点")
        else:
            ok = False
            say("✗ 当前目录没绑定画布：先 libtv project use <项目UUID>，或命令加 -p <项目UUID>")
    except Fail as e:
        ok = False
        say(f"✗ {e}")
    try:
        key, base = load_config(args)
        bal = Xishu(base, key).balance()
        say(f"✓ 西枢词元：{base}，Key …{key[-4:]}，余额 ¥{bal:.2f}")
    except Fail as e:
        ok = False
        say(f"✗ {e}")
    if not ok:
        raise Fail("检查没通过，按上面的提示处理")


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # Windows 重定向到文件时避免 ✓/中文编码崩
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(prog="libtv_xishu.py", description="用西枢词元 Seedance 给 LibTV 画布的视频节点出片")
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(sp, group=True):
        sp.add_argument("-p", "--project", help="LibTV 画布项目 UUID（默认读当前目录 .libtv/project.json）")
        if group:
            sp.add_argument("-g", "--group", help="限定在某个分组里找节点")
        sp.add_argument("--base-url", help=f"西枢接口地址（默认 {DEFAULT_BASE_URL}；经销商站点改成该站域名）")

    def gen(sp):
        sp.add_argument("--model", help="覆盖节点模型：2.0 / 2.5 / 2.5-draft，或西枢模型名")
        sp.add_argument("--out", default="xishu-out", help="成片保存目录（默认 ./xishu-out）")
        sp.add_argument("--keep-upload", action="store_true", help="保留上传时生成的资源节点（默认删掉，只把成片写进原节点）")
        sp.add_argument("--parallel", type=int, default=3, help="同时处理的节点数（默认 3）")
        sp.add_argument("--max-cost", type=float, default=20, help="单个节点预计费用上限（元，默认 20），超过就不提交")

    s = sub.add_parser("login", help="保存西枢词元 API Key")
    s.add_argument("--key", help="直接给 Key（会留在 shell 历史和进程列表里，建议省略后交互输入）")
    s.add_argument("--base-url")
    s.set_defaults(func=cmd_login)

    s = sub.add_parser("doctor", help="检查 LibTV 与西枢配置")
    common(s, group=False)
    s.set_defaults(func=cmd_doctor)

    s = sub.add_parser("run", help="给指定视频节点出片")
    s.add_argument("nodes", nargs="*", help="视频节点名或 id")
    common(s)
    gen(s)
    s.add_argument("--dry-run", action="store_true", help="只打印将要提交的请求，不扣费")
    s.set_defaults(func=cmd_run, watch_mode=False)

    s = sub.add_parser("watch", help="守候画布：节点改名为「西枢 xxx」就自动出片")
    common(s)
    gen(s)
    s.add_argument("--interval", type=int, default=15, help="检查间隔秒数（默认 15）")
    s.add_argument("--yes", action="store_true", help="画布里已有「西枢…」节点时不再询问，直接开始")
    s.set_defaults(func=cmd_watch, dry_run=False, watch_mode=True)

    s = sub.add_parser("restore", help="成片被没刷新的网页盖掉时，按任务记录放回节点（不扣费）")
    s.add_argument("-n", "--node", required=True, help="视频节点名或 id")
    common(s)
    s.set_defaults(func=cmd_restore)

    s = sub.add_parser("fetch", help="按任务 ID 取回成片并写进节点")
    s.add_argument("task_id")
    s.add_argument("-n", "--node", required=True, help="写回的视频节点名或 id")
    common(s)
    gen(s)
    s.set_defaults(func=cmd_fetch)

    args = ap.parse_args(argv)
    try:
        return args.func(args) or 0
    except Fail as e:
        say(f"错误：{e}")
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
