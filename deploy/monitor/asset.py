"""素材库接口 + 火山原生视频任务路径（2026-11-18）。

对客户的地址与火山方舟官方写法一致（只把域名换成本站，用客户自己的 sk- 令牌）：
  · POST /v1/api/asset?Action=<Action>&Version=2024-01-01   素材库（nginx 转到 monitor 的 /public/asset）
  · POST /api/v3/contents/generations/tasks                  原生格式提交视频任务（转到 /public/vtask）
  · GET  /api/v3/contents/generations/tasks/{task_id}        原生格式查询（转到 /public/vtask/{id}）

素材库透传给上游（运营商专线背后是火山方舟素材库），上游地址与上游 key 只在服务端，回包里出现的上游域名一律抹掉。
本站素材在火山侧按上游 key 隔离；多 key 后闸门把 asset:// 换成 /internal/asset-urls 取到的签名 URL，任意 key 的渠道都能下载，所以每个素材组 / 素材 / 真人认证会话都记在本地 SQLite 里归属到用户，
客户只能查、改、删、用自己的东西；列表接口按归属过滤。素材接口不计费。
原生视频任务不另走上游：翻译成本站 /v1/video/generations 请求经闸门（gate）提交，计费、限并发与普通请求完全一样。
"""
from __future__ import annotations

import datetime
import hashlib
import http.client
import ipaddress
import json
import os
import re
import shutil
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
import uuid

A = None   # app 模块（psql）
X = None   # ext 模块（_conn / _rows / _exec）
UP = os.environ.get("ASSET_UPSTREAM", "").rstrip("/")
# 2026-12-15：视频已切 t 组，素材库默认也走 t 组（火山原生素材库）；旧的 p 组 key 只用来继续服务此前建在
# p 组名下的素材 / 素材组（上游按 key 隔离），不再用于新建。
SLOT_DEFAULT = "t"
SLOT_LEGACY = "p"
UP_KEY = os.environ.get("ASSET_UPSTREAM_KEY", "").strip()
UP_KEY_LEGACY = os.environ.get("ASSET_UPSTREAM_KEY_LEGACY", "").strip()
UP_KEYS = {SLOT_DEFAULT: UP_KEY, SLOT_LEGACY: UP_KEY_LEGACY}
GATE = os.environ.get("VTASK_GATE", "http://gate:8080").rstrip("/")
VERSION = "2024-01-01"

CANCEL_CHANNELS = {int(x) for x in os.environ.get("VTASK_CANCEL_CHANNELS", "268,269,273,274,501,502,503,504,505,506,507,508,509,727,728,733,734,735,736,739,740").split(",") if x.strip().isdigit()}
UPLOAD_DIR = os.path.join(os.environ.get("MONITOR_DATA", "/data"), "uploads")
PUBLIC_BASE = os.environ.get("ASSET_PUBLIC_BASE", "").rstrip("/")   # 不填就用请求的 Host（nginx 传 Host 与 X-Forwarded-Proto）
UPLOAD_MAX = int(os.environ.get("ASSET_UPLOAD_MAX", str(30 << 20)))           # 单个文件上限
UPLOAD_TTL = int(os.environ.get("ASSET_UPLOAD_TTL", str(72 * 3600)))          # 公网地址有效期
UPLOAD_USER_DAY_FILES = int(os.environ.get("ASSET_UPLOAD_USER_DAY_FILES", "200"))
UPLOAD_USER_DAY_BYTES = int(os.environ.get("ASSET_UPLOAD_USER_DAY_BYTES", str(2 << 30)))
UPLOAD_LIVE_BYTES = int(os.environ.get("ASSET_UPLOAD_LIVE_BYTES", str(10 << 30)))  # 全站上传文件合计上限，超了先删最旧的
UPLOAD_MIN_FREE = int(os.environ.get("ASSET_UPLOAD_MIN_FREE", str(5 << 30)))      # 磁盘剩余低于它也先删最旧的
UPLOAD_KEEP_MIN = 3600                       # 腾空间时不删 1 小时内的新文件（火山可能还没拉完）
FETCH_TIMEOUT = 120                          # 按链接转存时，整次下载的时间上限（秒）
# 上游素材库（火山方舟，经运营商专线）登记时的限制，2026-11-19 实测：音频超过 15MiB（15,728,640 字节）CreateAsset 当场被拒
# （15,728,596 字节通过、15,729,996 字节被拒），报错只有一句 upstream returned no Result；视频 150MB（15 秒 1080p）、
# 音频 20 秒都能登记成 ACTIVE。图片按火山官方文档是 30MB 以内（没单独测上限）。
AUDIO_ASSET_MAX = 15 << 20
# 真人认证会话：H5 链接约 120 秒内要打开；认证中查结果，运营商网关一律回 400 upstream_empty_result。
# 本站把它报成 Result.state=PENDING（继续轮询），建会话超过这个秒数还没结果就报 EXPIRED（请重新建会话）
VALIDATE_PENDING_TTL = int(os.environ.get("ASSET_VALIDATE_PENDING_TTL", "600"))
# UpdateAsset 撞上素材还在处理（PROCESSING）：运营商网关回 400 upstream_empty_result（2026-11-19 实测，火山原生是 C400999）。
# 本站先等素材变 ACTIVE（最多这么多秒）再改一次；等不到回 C400999「素材状态正在同步中」+ 当前状态
UPDATE_WAIT = int(os.environ.get("ASSET_UPDATE_WAIT", "15"))
# 火山原生写法与官方的两处差异（2026-11-25 对拍官方文档后补）：
#  · 官方 content 里的文字可选，宿主 /v1/video/generations 却要求 prompt 非空 → 没有文字时给宿主这个占位 prompt，
#    闸门的上游转接（gate/inline.go 的 noTextPrompt，两边必须一字不差）发给上游前删掉。只对经上游转接的运营商线路用。
#  · 官方请求体上限 64MB（单图 < 30MB），运营商网关只收约 1MB → content 里的 base64 素材超过 INLINE_MAX 时存成本站
#    72 小时有效的 /files/ 地址再提交（与 /v1/api/asset/upload 同一个存储，按过期时间自动清理）。
NO_TEXT_PROMPT = "[relay:no-text-prompt]"
INLINE_MAX = int(os.environ.get("VTASK_INLINE_MAX", "900000"))
INLINE_MIN_ITEM = 4 << 10
VTASK_BODY_MAX = 64 << 20
# 经闸门上游转接（gate:8081）的运营商线路模型：官方 model-id、旧名 *-s1-nd，及 /yys、/dx 写法
SHIM_MODELS = ("doubao-seedance-2-0-260128", "doubao-seedance-2-5-260628", "doubao-seedance-2-0-s1-nd", "doubao-seedance-2-5-s1-nd")


def is_shim_model(model):
    """运营商线路的 Seedance 模型（2026-12-29 起按前缀判定：doubao-seedance-* 全部，
    含 2.0-mini / 2.0-fast / 2.5-flash 与接入点名 *-ndyjy4 / *-s1-nd，/yys 与 ~agent 写法同样适用）。
    这些模型允许 content 里不写文字（由占位 prompt 顶替，闸门上游转接会删掉）。"""
    base = str(model or "").split("/")[0].split("~")[0]
    return base in SHIM_MODELS or base.startswith("doubao-seedance-")

SCHEMA = """
CREATE TABLE IF NOT EXISTS uploads (id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, ext TEXT, ctype TEXT, bytes INTEGER,
  name TEXT DEFAULT '', created_at INTEGER, expires_at INTEGER);
CREATE INDEX IF NOT EXISTS uploads_user ON uploads(user_id, created_at);
CREATE TABLE IF NOT EXISTS vtask_hidden (task_id TEXT PRIMARY KEY, user_id INTEGER, hidden_at INTEGER);
CREATE TABLE IF NOT EXISTS asset_owner (kind TEXT NOT NULL, id TEXT NOT NULL, user_id INTEGER NOT NULL, group_id TEXT DEFAULT '',
  name TEXT DEFAULT '', created_at INTEGER, provider TEXT DEFAULT '', url TEXT DEFAULT '', upkey TEXT DEFAULT '', PRIMARY KEY (kind, id));
CREATE INDEX IF NOT EXISTS asset_owner_user ON asset_owner(user_id, kind);
CREATE TABLE IF NOT EXISTS vtask_callback (task_id TEXT PRIMARY KEY, user_id INTEGER, url TEXT, last_status TEXT DEFAULT '',
  tries INTEGER DEFAULT 0, created_at INTEGER, done INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS asset_group_shadow (old_id TEXT PRIMARY KEY, new_id TEXT NOT NULL, user_id INTEGER,
  name TEXT DEFAULT '', created_at INTEGER);
CREATE TABLE IF NOT EXISTS image_results (request_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, model TEXT DEFAULT '',
  created INTEGER DEFAULT 0, stored_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, items TEXT NOT NULL);
"""
# 允许的 Action → 鉴别资源归属用的字段（None = 新建 / 列表类，单独处理）
ACTIONS = {
    "CreateAssetGroup": None, "ListAssetGroups": None, "GetAssetGroup": "group", "UpdateAssetGroup": "group", "DeleteAssetGroup": "group",
    "CreateAsset": None, "ListAssets": None, "GetAsset": "asset", "UpdateAsset": "asset", "DeleteAsset": "asset",
    "CreateVisualValidateSession": None, "GetVisualValidateResult": "validate",
}
KEY_RE = re.compile(r"^(?:sk-)?([A-Za-z0-9]{16,128})$")
ID_RE = re.compile(r"^[A-Za-z0-9._:\-]{1,160}$")
_HIDE = re.compile(r"https?://[^\s\"'<>]*(?:telecomjs|aigw)[^\s\"'<>]*|aigw\.telecomjs\.com|telecomjs", re.I)
_auth_cache = {}
_auth_lock = threading.Lock()
_ctx = threading.local()      # 当前请求的 Request ID（nginx 生成，经 X-Request-Id 传进来；同一个值也在响应头和访问日志里）
_RID_RE = re.compile(r"^[A-Za-z0-9\-]{1,64}$")


def bind_request(headers):
    """每个请求进来先调一次：记下 nginx 传来的 X-Request-Id，回包的 RequestId 用它，便于按 ID 查访问日志。"""
    rid = (headers.get("X-Request-Id") or "").strip() if headers else ""
    _ctx.rid = rid if _RID_RE.match(rid) else str(uuid.uuid4())
    return _ctx.rid


def request_id():
    return getattr(_ctx, "rid", None) or str(uuid.uuid4())


def init(app, ext):
    global A, X
    A, X = app, ext
    with X._conn() as c:
        c.executescript(SCHEMA)
        # 2026-11-23：素材通道（天翼云默认 / 火山 volcengine）要跟着素材走，老库补列
        if "provider" not in {r[1] for r in c.execute("PRAGMA table_info(asset_owner)")}:
            c.execute("ALTER TABLE asset_owner ADD COLUMN provider TEXT DEFAULT ''")
        # 2026-12-10：记下每个素材的源地址，素材处理失败后能查是哪个地址（只存 URL，不存文件内容）
        if "url" not in {r[1] for r in c.execute("PRAGMA table_info(asset_owner)")}:
            c.execute("ALTER TABLE asset_owner ADD COLUMN url TEXT DEFAULT ''")
        # 2026-12-15：记下每个素材组 / 素材建在哪个上游 key 名下（t = 新的 t 组；p = 旧 p 组，老记录都算 p）。
        # 补列与回填分开、回填每次都跑（幂等）：SQLite 的 ADD COLUMN 会立即落盘，若上次在 ADD 之后、UPDATE
        # 提交之前中断，下次启动列已存在，光靠 if 会跳过回填、把全部历史 p 素材错路由到 t key。
        if "upkey" not in {r[1] for r in c.execute("PRAGMA table_info(asset_owner)")}:
            c.execute("ALTER TABLE asset_owner ADD COLUMN upkey TEXT DEFAULT ''")
        c.execute("UPDATE asset_owner SET upkey = ? WHERE upkey IS NULL OR upkey = ''", (SLOT_LEGACY,))
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    threading.Thread(target=_cleanup_loop, daemon=True).start()
    threading.Thread(target=_callback_loop, daemon=True).start()


# ------------------------------------------------------------------ 公共
def _meta(action, err=None, rid=None):
    m = {"RequestId": rid or request_id(), "Action": action, "Version": VERSION, "Service": "ark", "Region": "cn-beijing"}
    if err:
        m["Error"] = {"Code": err[0], "Message": err[1]}
    return m


def _log_err(action, status, code, extra=""):
    """只记 ID 与错误码（无正文），客户报 Request ID 时按它在 docker logs 里查。"""
    print("asset rid=%s action=%s status=%s code=%s %s" % (request_id(), action, status, code, extra), flush=True)


def _fail(status, action, code, msg):
    _log_err(action, status, code)
    return status, {"ResponseMetadata": _meta(action, (code, msg))}, "private"


def _own_meta(d, action):
    """上游回包的 ResponseMetadata：RequestId 换成本站的（与响应头 X-Request-Id、访问日志一致），上游原来的放 UpstreamRequestId。"""
    if isinstance(d, dict) and isinstance(d.get("ResponseMetadata"), dict):
        rm = d["ResponseMetadata"]
        up = rm.get("RequestId")
        rm["RequestId"] = request_id()
        if up and up != rm["RequestId"]:
            rm["UpstreamRequestId"] = up
        if isinstance(rm.get("Error"), dict):
            _log_err(action, "-", rm["Error"].get("Code"), "up=%s" % (rm.get("UpstreamRequestId") or up or ""))
    return d


def _scrub(o):
    """回包里抹掉上游网关域名（客户只看到本站）。"""
    if isinstance(o, dict):
        return {k: _scrub(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_scrub(v) for v in o]
    if isinstance(o, str):
        s = _HIDE.sub("", o)
        for _k in UP_KEYS.values():          # 纵深防御：上游报错若回显了 key，也抹掉
            if _k and _k in s:
                s = s.replace(_k, "[key]")
        return s
    return o


def _extract_key(headers):
    """从请求头取 API Key，返回 (key, 失败原因, 来源)。标准写法 Authorization: Bearer sk-xxx；
    也兼容少写 Bearer（Authorization: sk-xxx）和部分客户端用的 X-Api-Key / Api-Key / X-Authorization。"""
    src = "bearer"
    auth = (headers.get("Authorization") or "").strip()
    if not auth:
        for h in ("X-Api-Key", "Api-Key", "X-Authorization"):
            v = (headers.get(h) or "").strip()
            if v:
                auth, src = v, h.lower()
                break
    if not auth:
        return None, "no_auth_header", ""
    if auth.lower().startswith("bearer "):
        raw = auth[7:].strip()
    else:
        raw = auth
        if src == "bearer":
            src = "authorization_no_bearer"
    m = KEY_RE.match(raw)
    if not m:
        return None, "bad_key_format", src
    return m.group(1), "", src


def _keyfp(key):
    """日志里只记 Key 的短指纹（sha256 前 10 位，不可反推），不记明文。"""
    return hashlib.sha256(key.encode()).hexdigest()[:10]


# 401 时按 token_user 记下的失败原因给具体提示（客户照提示就能自己改对，不用来回猜）
_AUTH_HINT = {
    "no_auth_header": "请求未带 Authorization 请求头：请在请求头加 Authorization: Bearer sk-你的令牌",
    "bad_key_format": "Authorization 请求头格式不对：应为 Authorization: Bearer sk-你的令牌（Bearer 后有一个空格，令牌以 sk- 开头、由字母数字组成）",
    "token_not_found": "令牌无效：请确认使用的是本站「令牌管理」里的完整令牌（sk- 开头，不要有多余字符）",
    "token_disabled": "令牌已被禁用：请到控制台「令牌管理」确认",
    "token_expired": "令牌已过期：请到控制台「令牌管理」确认",
    "user_disabled": "账号已停用或封禁",
    "db_error": "服务器暂时无法校验令牌，请稍后重试",
}
_AUTH_FALLBACK = "令牌无效或已禁用（或请求未带 Authorization 请求头）：请求头需为 Authorization: Bearer sk-你的令牌"


def _auth_why():
    return getattr(_ctx, "auth_why", "") or ""


def _auth_detail():
    return _AUTH_HINT.get(_auth_why(), _AUTH_FALLBACK)


def _asset_auth_fail(action):
    """素材接口（InvalidToken 格式）的鉴权失败：db_error 用 503，其余 401 + 具体原因。"""
    if _auth_why() == "db_error":
        return _fail(503, action, "ServiceUnavailable", _auth_detail())
    return _fail(401, action, "InvalidToken", _auth_detail())


def token_user(headers):
    """Bearer sk-xxx → 用户 id（令牌启用、未过期、未删除，用户未封禁）；无效返回 None。缓存 60 秒。
    2026-12-18：鉴权失败打一行 `auth fail rid=… reason=… keyfp=…`，失败原因放线程上下文 `_ctx.auth_why` 供 401 文案用；
    非标准写法（没写 Bearer / X-Api-Key 等）鉴权成功时打一行 `auth ok rid=… via=… uid=…` 便于以后提醒客户改标准写法；
    psql 瞬时失败不再当成「令牌无效」缓存 60 秒（会把有效 Key 连续 401 一分钟），重试一次、不缓存。"""
    key, why, src = _extract_key(headers)
    _ctx.auth_why = why
    if key is None:
        print("auth fail rid=%s reason=%s" % (request_id(), why), flush=True)
        return None
    now = time.time()
    with _auth_lock:
        hit = _auth_cache.get(key)
        if hit and hit[0] > now:
            _ctx.auth_why = hit[2]
            return hit[1]
    sql = ("SELECT t.user_id, t.status, t.expired_time, u.status FROM tokens t JOIN users u ON u.id = t.user_id "
           "WHERE t.key = '%s' AND t.deleted_at IS NULL LIMIT 1" % key)   # key 已过 [A-Za-z0-9] 正则
    rows = A.psql(sql)
    if rows is None:
        rows = A.psql(sql)
        if rows is None:
            _ctx.auth_why = "db_error"
            print("auth fail rid=%s reason=db_error keyfp=%s" % (request_id(), _keyfp(key)), flush=True)
            return None
    uid = None
    why = "token_not_found"
    if rows:
        r = rows[0]
        exp = int(r[2] or -1)
        if r[1] != "1":
            why = "token_disabled"
        elif r[3] != "1":
            why = "user_disabled"
        elif exp != -1 and exp <= now:
            why = "token_expired"
        else:
            uid = int(r[0])
            why = ""
    if uid is None:
        print("auth fail rid=%s reason=%s keyfp=%s" % (request_id(), why, _keyfp(key)), flush=True)
    elif src != "bearer":
        print("auth ok rid=%s via=%s uid=%s" % (request_id(), src, uid), flush=True)
    _ctx.auth_why = why if uid is None else ""
    with _auth_lock:
        if len(_auth_cache) > 2000:
            _auth_cache.clear()
        _auth_cache[key] = (now + 60, uid, why if uid is None else "")
    return uid


def _owned(kind, rid, uid):
    if not rid or not ID_RE.match(str(rid)):
        return False
    rows = X._rows("SELECT user_id FROM asset_owner WHERE kind = ? AND id = ?", (kind, str(rid)))
    return bool(rows) and int(rows[0]["user_id"]) == uid


def _own(kind, rid, uid, group_id="", name="", provider="", url="", upkey=SLOT_DEFAULT):
    if rid and ID_RE.match(str(rid)):
        X._exec("INSERT OR REPLACE INTO asset_owner (kind, id, user_id, group_id, name, created_at, provider, url, upkey) VALUES (?,?,?,?,?,?,?,?,?)",
                (kind, str(rid), uid, str(group_id or ""), str(name or "")[:120], int(time.time()), str(provider or ""), str(url or "")[:600], str(upkey or SLOT_DEFAULT)))


def _slot_of(kind, rid):
    """这个素材组 / 素材建在哪个上游 key 名下：t = 现在的 t 组，p = 旧 p 组。
    查到的记录 upkey 为空（迁移中断 / 手写脏数据）时按旧 p 组处理——历史记录原本都在 p 组；只有查不到记录才回落默认。"""
    rows = X._rows("SELECT upkey FROM asset_owner WHERE kind = ? AND id = ?", (kind, str(rid)))
    if not rows:
        return SLOT_DEFAULT
    s = (rows[0].get("upkey") or "").strip().lower()
    return s or SLOT_LEGACY


# ------------------------------------------------------------------ 2026-12-17 旧 p 组素材库 404 兜底
# 2026-12-17 03:00 UTC 左右起（与 p 组 key /v1/models 突然多出 ndyjy4/happywan 模型同一时间），电信旧 p 组 key 的
# 素材库「详情类」请求全部 404：GetAsset → NotFound "asset is not found"、CreateAsset → NotFound "asset group is not found"；
# ListAssets / ListAssetGroups / GetAssetGroup 仍 200（网关缓存）。影响所有旧 p 组素材（465 个）和往旧 p 组建素材的客户。
# 兜底：① CreateAsset 撞 group not found 时在 t 组自动建同名「影子组」承接新建素材（本地仍记在旧组名下，客户端无感）；
#       ② GetAsset 404 时用 ListAssets 的条目兜底（状态/名称可用）；internal_urls 优先用本地记录的源 URL。
def _shadow_of(gid):
    rows = X._rows("SELECT new_id FROM asset_group_shadow WHERE old_id = ?", (str(gid),))
    return (rows[0].get("new_id") or "") if rows else ""


def _old_group_of_shadow(new_id):
    rows = X._rows("SELECT old_id FROM asset_group_shadow WHERE new_id = ?", (str(new_id),))
    return (rows[0].get("old_id") or "") if rows else ""


def _upstream_group_missing(code, d):
    """上游明确说素材组不存在（p 组 2026-12-17 起 CreateAsset 回 404 asset group is not found）。"""
    if code != 404:
        return False
    err = ((d or {}).get("ResponseMetadata") or {}).get("Error") or {}
    s = (str(err.get("Message") or "") + " " + str(err.get("Code") or "")).lower()
    return "group" in s or "素材组" in s


def _shadow_group(gid, uid):
    """为旧 p 组在 t 组创建/复用同名影子组；返回 (t 组 id, 错误 code, 错误 d)。"""
    have = _shadow_of(gid)
    if have:
        return have, 0, None
    name, desc = "shadow-" + str(gid)[-8:], "旧素材组 %s 的自动迁移组" % gid
    code, d = _upstream_any("GetAssetGroup", {"Id": gid}, "group", gid, slot=SLOT_LEGACY)
    if code == 200:
        r = _result(d)
        name = str(r.get("Name") or name)[:120]
        if r.get("Description"):
            desc = str(r.get("Description"))[:200]
    code, d = _upstream("CreateAssetGroup", {"GroupType": "AIGC", "ProjectName": "default", "Name": name, "Description": desc}, SLOT_DEFAULT)
    ng = _result(d).get("Id") or _result(d).get("GroupId")
    if code != 200 or not ng:
        return "", code, d
    X._exec("INSERT OR REPLACE INTO asset_group_shadow (old_id, new_id, user_id, name, created_at) VALUES (?,?,?,?,?)",
            (str(gid), str(ng), int(uid), name, int(time.time())))
    print("asset group shadow old=%s new=%s user=%s" % (gid, ng, uid), flush=True)
    return str(ng), 0, None


def _asset_via_list(aid, slot):
    """GetAsset 上游 404 时用 ListAssets（网关缓存能列出）兜底找同一条素材，找不到返回 None。"""
    gid = _group_of_asset(aid)
    if not gid:
        return None
    items, err = _list_from_slot("ListAssets", {}, [gid], slot)
    if err is not None:
        return None
    for it in items or []:
        if str(it.get("Id") or it.get("AssetId") or "") == str(aid):
            return it
    return None


def _source_url(rid):
    rows = X._rows("SELECT url FROM asset_owner WHERE kind = 'asset' AND id = ?", (str(rid),))
    return (rows[0].get("url") or "") if rows else ""


def _get_asset_fallback(aid):
    """素材详情：先正常调上游 GetAsset，p 组 404 时用 ListAssets 条目兜底。返回 (code, d)。"""
    slot = _slot_of("asset", aid)
    prov = _provider_of("asset", aid) or _provider_of("group", _group_of_asset(aid))
    code, d = _upstream_any("GetAsset", _with_provider({"Id": aid}, prov), "asset", aid, slot=slot)
    if code == 404 and slot == SLOT_LEGACY:
        it = _asset_via_list(aid, slot)
        if it:
            print("asset get fallback rid=%s id=%s (p upstream 404, from ListAssets)" % (request_id(), aid), flush=True)
            return 200, {"ResponseMetadata": _meta("GetAsset"), "Result": it}
    return code, d


# 素材状态的中文说明（GetAsset / ListAssets 附带；Status 原值保持不变，兼容按原值判断的客户端）
_STATUS_TEXT = {
    "processing": "处理中：素材还在转存 / 审核，请继续轮询 GetAsset",
    "active": "可用：生成视频时在 content 里写 asset://素材ID",
    "failed": "处理失败：素材没有入库、不能使用；具体原因见 Error",
}
_ASSET_HINTS = {
    "DownloadFailed": "上游下载素材源地址失败。请确认创建素材时的 URL 是公网直链：不用登录、不跳网页、不受防盗链限制、非内网地址、源站能稳定下载（用 GET 验证，例如 curl -sS -L -r 0-0 -o /dev/null -D - \"URL\"；预签名链接可能只签 GET，HEAD 返回 403 不代表不可下载），或先用 POST /v1/api/asset/upload（JSON {\"URL\":\"...\"}）验证链接后再登记。",
    "FormatUndetectable": "上游无法识别文件格式：地址返回的可能是网页 / HTML、文件损坏或格式异常。请确认 URL 直接指向图片（jpg/png/webp/gif/bmp/tiff/heic）、视频（mp4/mov/webm）或音频（mp3/wav/m4a/aac/ogg/flac）文件。",
    "TypeMismatch": "文件实际类型与 AssetType 声明不一致（例如声明 Video 但地址是图片）。请修改 AssetType 或更换素材。",
}


def _decorate_asset(res):
    """给单个素材结果补 StatusText 与 Error.Hint（中文、可操作），不改 Status 原值。"""
    if not isinstance(res, dict):
        return res
    txt = _STATUS_TEXT.get(str(res.get("Status") or "").lower())
    if txt:
        res["StatusText"] = txt
    err = res.get("Error")
    if isinstance(err, dict) and err.get("Code"):
        hint = _ASSET_HINTS.get(str(err.get("Code")))
        if hint:
            err["Hint"] = hint
    return res


def _provider(v):
    """AssetProvider 只认 volcengine（火山原生素材库）；不传 / 其他值 = 默认天翼云通道。"""
    return "volcengine" if str(v or "").strip().lower() == "volcengine" else ""


def _provider_of(kind, rid):
    """素材 / 素材组创建时用的通道。查、改、删都要带同一个 AssetProvider，否则上游 409。"""
    rows = X._rows("SELECT provider FROM asset_owner WHERE kind = ? AND id = ?", (kind, str(rid)))
    return (rows[0].get("provider") or "") if rows else ""


def _group_of_asset(rid):
    rows = X._rows("SELECT group_id FROM asset_owner WHERE kind = 'asset' AND id = ?", (str(rid),))
    return (rows[0].get("group_id") or "") if rows else ""


def _with_provider(body, prov):
    if prov and not body.get("AssetProvider"):
        body = dict(body)
        body["AssetProvider"] = prov
    return body


def _set_provider(kind, rid, prov):
    if rid and ID_RE.match(str(rid)):
        X._exec("UPDATE asset_owner SET provider = ? WHERE kind = ? AND id = ?", (str(prov or ""), kind, str(rid)))


def _provider_mismatch(code, d):
    err = ((d or {}).get("ResponseMetadata") or {}).get("Error") or {}
    return code == 409 or str(err.get("Code") or "") == "AssetProviderMismatch" or "AssetProvider" in str(err.get("Message") or "")


def _upstream_any(action, body, kind=None, rid=None, slot=None):
    """按 slot（默认 = t 组；旧 p 组的素材按本地记录走 p key）调上游。
    旧 p 组有两条通道（天翼云 / 火山），来源不匹配（409 AssetProviderMismatch）时换另一个通道重试并记下来；
    t 组素材库只有火山原生素材库一条通道，不切 provider。"""
    if slot is None:
        slot = _slot_of(kind, rid) if (kind and rid) else SLOT_DEFAULT
    if slot == SLOT_LEGACY:
        prov = _provider(body.get("AssetProvider"))
        code, d = _upstream(action, body, slot)
        if _provider_mismatch(code, d):
            other = "" if prov == "volcengine" else "volcengine"
            b2 = dict(body)
            if other:
                b2["AssetProvider"] = other
            else:
                b2.pop("AssetProvider", None)
            c2, d2 = _upstream(action, b2, slot)
            if c2 < 300:
                if kind and rid:
                    _set_provider(kind, rid, other)
                print("asset provider fixed action=%s id=%s provider=%s slot=%s" % (action, rid, other or "default", slot), flush=True)
                return c2, d2
            if not _provider_mismatch(c2, d2):     # 重试返回了别的错误（如素材还在同步）时把真实错误给客户
                return c2, d2
            return code, d
        if code < 300 and prov and kind and rid:
            _set_provider(kind, rid, prov)
        return code, d
    return _upstream(action, body, slot)


def _claim(o, uid, depth=0, upkey=SLOT_DEFAULT):
    """遍历返回结果，把出现的 group-… / asset-… ID 记到 uid 名下（已归属别人的不改）。"""
    if depth > 4:
        return
    if isinstance(o, dict):
        for v in o.values():
            _claim(v, uid, depth + 1, upkey)
    elif isinstance(o, list):
        for v in o[:200]:
            _claim(v, uid, depth + 1, upkey)
    elif isinstance(o, str) and ID_RE.match(o):
        kind = "group" if o.startswith("group-") else "asset" if o.startswith("asset-") else None
        if kind and not X._rows("SELECT 1 FROM asset_owner WHERE kind = ? AND id = ?", (kind, o)):
            _own(kind, o, uid, upkey=upkey)


def _owned_ids(kind, uid, slot=None):
    if slot:
        return [r["id"] for r in X._rows("SELECT id FROM asset_owner WHERE kind = ? AND user_id = ? AND upkey = ? ORDER BY created_at DESC", (kind, uid, slot))]
    return [r["id"] for r in X._rows("SELECT id FROM asset_owner WHERE kind = ? AND user_id = ? ORDER BY created_at DESC", (kind, uid))]


def _key_for(slot):
    return UP_KEYS.get(slot or SLOT_DEFAULT, "")


def _upstream(action, body, slot=None):
    """调上游素材库（按 slot 选上游 key：t = 现在的 t 组；p = 旧 p 组，只服务之前建在它名下的素材）。返回 (HTTP 状态, JSON 对象)。"""
    slot = slot or SLOT_DEFAULT
    key = _key_for(slot)
    if not UP or not key:
        return 503, {"ResponseMetadata": _meta(action, ("ServiceUnavailable", "素材库暂未开通" if not UP else "该素材所在的上游通道未配置"))}
    if slot != SLOT_LEGACY and isinstance(body, dict) and "AssetProvider" in body:
        # t 组的素材库就是火山原生素材库（上游只在 channel 1 支持 AssetProvider 字段）；兼容老客户端传 volcengine：忽略
        body = {k: v for k, v in body.items() if k != "AssetProvider"}
    req = urllib.request.Request("%s/v1/api/asset?Action=%s&Version=%s" % (UP, action, VERSION),
                                 data=json.dumps(body, ensure_ascii=False).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read(4 << 20) or b"{}")
    except urllib.error.HTTPError as e:
        try:
            d = json.loads(e.read(1 << 20) or b"{}")
        except ValueError:
            d = {}
        if "ResponseMetadata" not in d:      # 网关自己的报错格式，统一成火山的；网关原错误码放 Error.UpstreamCode
            err = d.get("error") if isinstance(d.get("error"), dict) else {}
            msg = err.get("message") or "上游服务异常"
            if e.code == 429:
                code = "TooManyRequests"
                msg = "素材请求过于频繁（当前素材库 300 RPM 并发 / 频率有限；批量 / 高并发请直接用公网 URL 传入生成请求的 content，不经过素材库、没有素材并发限制）：" + msg
            else:
                code = "UpstreamError" if e.code >= 500 else "InvalidParameter"
            d = {"ResponseMetadata": _meta(action, (code, msg))}
            if err.get("code"):
                d["ResponseMetadata"]["Error"]["UpstreamCode"] = str(err.get("code"))
        return e.code, d
    except Exception:  # noqa: BLE001
        return 502, {"ResponseMetadata": _meta(action, ("UpstreamError", "上游服务暂时不可用，请稍后重试"))}


def _result(d):
    return d.get("Result") if isinstance(d, dict) and isinstance(d.get("Result"), dict) else {}


def _empty_result(code, d):
    """运营商网关「上游没返回 Result」：400 + upstream_empty_result（认证未完成、素材被拒都是这一句）。"""
    err = ((d or {}).get("ResponseMetadata") or {}).get("Error") or {}
    return code == 400 and (err.get("UpstreamCode") == "upstream_empty_result" or "no Result" in str(err.get("Message") or ""))


def _delete_group_stuck(code, d):
    """2026-11-24 上游异常：个别火山素材组删除永久回 503 asset group deletion could not be registered
    （重试、先登记素材都无效；同一 key 新建的空组删得掉）。这些组来自 2026-11-24 10:32 前后的上游故障窗口。"""
    err = ((d or {}).get("ResponseMetadata") or {}).get("Error") or {}
    return code == 503 and "could not be registered" in str(err.get("Message") or "")


def _not_ready(code, d):
    """UpdateAsset 因素材还在同步被拒：网关的 upstream_empty_result，或火山原生 C400999「素材状态正在同步中」。"""
    err = ((d or {}).get("ResponseMetadata") or {}).get("Error") or {}
    return code == 400 and (_empty_result(code, d) or str(err.get("Code")) == "C400999" or "同步中" in str(err.get("Message") or ""))


def _asset_status(aid):
    c, g = _get_asset_fallback(aid)
    return _result(g).get("Status") if c == 200 else None


def _update_when_ready(aid, body, code, d):
    """UpdateAsset 撞上素材还在处理：等到 ACTIVE（最多 UPDATE_WAIT 秒）再改一次。
    等不到回 400 C400999 + AssetStatus；素材已失败等其他状态回 InvalidParameter.AssetStatus；查不到状态就原样返回。"""
    t0 = time.time()
    deadline = t0 + UPDATE_WAIT
    st = _asset_status(aid)
    while st == "PROCESSING" and time.time() < deadline:
        time.sleep(1)
        st = _asset_status(aid)
    print("asset rid=%s action=UpdateAsset not-ready upstream=%s status=%s waited=%.1fs" % (
        request_id(), (((d or {}).get("ResponseMetadata") or {}).get("Error") or {}).get("Code"), st, time.time() - t0), flush=True)
    if st == "ACTIVE":
        code, d = _upstream("UpdateAsset", body, _slot_of("asset", aid))
        if not _not_ready(code, d):
            return code, d
    if st is None:
        return code, d
    up = ((d or {}).get("ResponseMetadata") or {})
    if st in ("PROCESSING", "ACTIVE"):
        err = ("C400999", "素材状态正在同步中，请稍后再尝试修改（已等待 %d 秒，素材仍是 %s；请先轮询 GetAsset 到 ACTIVE 再调用 UpdateAsset）"
               % (UPDATE_WAIT, st))
    else:
        err = ("InvalidParameter.AssetStatus", "素材当前状态为 %s，不能修改" % st)
    out = {"ResponseMetadata": _meta("UpdateAsset", err)}
    out["ResponseMetadata"]["Error"]["AssetStatus"] = st
    if (up.get("Error") or {}).get("Code"):
        out["ResponseMetadata"]["Error"]["UpstreamCode"] = str(up["Error"]["Code"])
    if up.get("RequestId"):
        out["ResponseMetadata"]["UpstreamRequestId"] = up["RequestId"]
    return 400, out


def _validate_pending(token):
    """真人认证还没完成：报成独立状态，客户端据 Result.state 决定继续轮询（PENDING）还是重新建会话（EXPIRED）。"""
    rows = X._rows("SELECT created_at FROM asset_owner WHERE kind = 'validate' AND id = ?", (str(token),))
    created = int(rows[0]["created_at"] or 0) if rows else 0
    age = max(0, int(time.time()) - created) if created else 0
    if created and age > VALIDATE_PENDING_TTL:
        res = {"state": "EXPIRED", "ElapsedSeconds": age,
               "Message": "会话已过期：创建后 %d 分钟内没有完成真人认证。请停止轮询，重新调用 CreateVisualValidateSession 获取新链接" % (VALIDATE_PENDING_TTL // 60)}
    else:
        res = {"state": "PENDING", "ElapsedSeconds": age, "RetryAfter": 3, "ExpiresAt": created + VALIDATE_PENDING_TTL if created else None,
               "Message": "等待用户扫码完成真人认证（H5 链接需在创建后约 120 秒内打开），请每 3 秒查询一次"}
    return 200, {"ResponseMetadata": _meta("GetVisualValidateResult"), "Result": res}, "private"


def _audio_too_big(n):
    return ("音频 %s 字节，超过素材库上限 15MB（15,728,640 字节），登记会被拒。请压缩或截短后再传（参考音频建议 2–15 秒的 mp3 / wav）"
            % format(n, ","))


def _reject_reason(atype, info):
    size = "该地址文件 %s 字节、类型 %s；" % (format(info[0], ","), info[1] or "未知") if info and info[0] else ""
    return ("上游素材库拒绝登记，没有返回素材 ID。%s常见原因：① 音频超过 15MB（15,728,640 字节）；"
            "② 文件格式不对（视频 mp4 / mov，音频 mp3 / wav / m4a，图片 jpeg / png / webp / bmp / tiff / gif / heic）；"
            "③ URL 不能公网直接下载（要登录、已过期、跳转到网页）。" % size)


def _safe_target(u):
    """HTTP 请求行里的 path+query：非 ASCII 做 percent-encode；已有的 ASCII 与 %xx 原样保留（不破坏预签名 URL）。"""
    from urllib.parse import quote
    p = quote(u.path or "/", safe="/:@!$&'()*+,;=-._~%")
    if u.query:
        p += "?" + quote(u.query, safe="=&?/:@!$'()*+,;-._~%[]")
    return p


def _nonmedia_ctype(ct):
    """明确不是媒体文件的 Content-Type（网页 / JSON / XML 等）。空值、octet-stream、application/* 不确定的一律 False（交给 GET 嗅探或上游）。"""
    if not ct:
        return False
    if ct.startswith(("image/", "video/", "audio/")):
        return False
    if ct.startswith("text/"):
        return True
    return ct in ("application/json", "application/xml", "application/xhtml+xml",
                  "application/javascript", "application/x-javascript", "application/pdf",
                  "application/zip") or ct.endswith("+json") or ct.endswith("+xml")


def _type_mismatch(atype, kind, where, ct):
    """声明类型与识别结果是否不一致；明确不一致返回 (Code, Message)，一致或容器不确定（音频可能被嗅成 mp4）返回 None。"""
    if atype not in ("image", "video", "audio") or kind == atype:
        return None
    if atype == "audio" and ct in ("video/mp4", "video/quicktime", "video/webm"):
        return None          # m4a 常见 isom/mp42 brand，会被嗅成 video/mp4；是不是带音轨交给上游判断
    return ("InvalidParameter.TypeMismatch",
            "素材地址的内容是 %s（%s），与 AssetType=%s 不一致。请修改 AssetType 或更换素材" % (kind, where, atype.title()))


def _probe_url_head(url):
    """创建素材前探一次地址：返回 ("reject", code, msg) / ("body", 前 64KB, Content-Type, 最终 URL) / None（不确定，放行）。
    与 fetch_url 同一套防护：只连公网 IP、最多跟 3 次跳转。Range 不被支持时（400/416/501）去掉 Range 再试一次普通 GET；
    429 / 5xx 等瞬时错误不当成「明确不可访问」，返回 None 交给上游。"""
    from urllib.parse import urljoin, urlsplit
    for _ in range(4):
        u = urlsplit(url)
        try:
            port = u.port or (443 if u.scheme == "https" else 80)
        except ValueError:
            return None
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
            return None
        ip, _err = _public_ip(u.hostname, port)
        if not ip:
            return None
        cls = _PinHTTPS if u.scheme == "https" else _PinHTTP
        conn = cls(u.hostname, port, ip, timeout=6)
        try:
            target = _safe_target(u)
            conn.request("GET", target,
                         headers={"User-Agent": "Mozilla/5.0 (asset-fetch)", "Range": "bytes=0-65535", "Accept": "*/*"})
            r = conn.getresponse()
            if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
                url = urljoin(url, r.getheader("Location"))
                continue
            if r.status in (400, 416, 501):          # 有的源站不支持 Range：去掉 Range 再试一次普通 GET
                conn.close()
                conn = cls(u.hostname, port, ip, timeout=6)
                conn.request("GET", target, headers={"User-Agent": "Mozilla/5.0 (asset-fetch)", "Accept": "*/*"})
                r = conn.getresponse()
                if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
                    url = urljoin(url, r.getheader("Location"))
                    continue
            if r.status >= 400:
                if r.status in (408, 425, 429) or r.status >= 500:
                    return None                      # 瞬时错误 / 源站异常：拿不准，交给上游
                return ("reject", "InvalidParameter.URL",
                        "素材地址不可访问：对方返回 HTTP %d。请确认为公网直链（不用登录、不过期、不限制下载）" % r.status)
            return ("body", r.read(65536), (r.getheader("Content-Type") or "").split(";")[0].strip().lower(), url)
        except (OSError, http.client.HTTPException, ssl.SSLError, ValueError, UnicodeError):
            return None
        finally:
            conn.close()
    return None


def _probe_head(url):
    """HEAD 探地址：返回 (status, Content-Type, 最终 URL) / None（网络异常、不支持 HEAD 等）。只连公网 IP、最多跟 3 次跳转。"""
    from urllib.parse import urljoin, urlsplit
    for _ in range(4):
        u = urlsplit(url)
        try:
            port = u.port or (443 if u.scheme == "https" else 80)
        except ValueError:
            return None
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
            return None
        ip, _err = _public_ip(u.hostname, port)
        if not ip:
            return None
        cls = _PinHTTPS if u.scheme == "https" else _PinHTTP
        conn = cls(u.hostname, port, ip, timeout=5)
        try:
            conn.request("HEAD", _safe_target(u), headers={"User-Agent": "Mozilla/5.0 (asset-fetch)"})
            r = conn.getresponse()
            if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
                url = urljoin(url, r.getheader("Location"))
                continue
            return (r.status, (r.getheader("Content-Type") or "").split(";")[0].strip().lower(), url)
        except (OSError, http.client.HTTPException, ssl.SSLError, ValueError, UnicodeError):
            return None
        finally:
            conn.close()
    return None


def _with_budget(fn, secs):
    box = []
    t = threading.Thread(target=lambda: box.append(fn()), daemon=True)
    t.start()
    t.join(secs)
    return box[0] if box else None


def _precheck_asset_url(url, atype="", headers=None):
    """CreateAsset 前预检素材地址（2026-12-10 加）：只拦「明确错误」，网络异常 / 超时 / 拿不准一律放行交给上游。
    返回 None = 放行；(Code, 中文原因) = 直接 400 拒绝，客户不用等上游几分钟才看到 DownloadFailed / FormatUndetectable。
    先 HEAD（快）：Content-Type 明确不是媒体或与 AssetType 不符 → 拒绝；
    HEAD 不可用 / HEAD 返回 4xx（例如只对 GET 签名的预签名地址，HEAD 固定 403）、或 Content-Type 不明
    （octet-stream 等）→ 再 GET 前 64KB 嗅探文件头；GET 也明确失败才拒绝，仍拿不准就放行。"""
    if not url or not url.lower().startswith(("http://", "https://")):
        return None
    # 本站临时上传文件：确认是本站域名后再查库（避免外部 CDN 的 /files/<32位hex> 路径被误判）；
    # 存在且未过期就直接用库里记录的 Content-Type 判定，不再绕公网 HEAD 一圈
    base = (PUBLIC_BASE or (_public_base(headers) if headers else "")).rstrip("/")
    m = re.search(r"/files/([a-f0-9]{32}\.[a-z0-9]{2,5})(?:[?#]|$)", url)
    if m and base and url.startswith(base + "/files/"):
        row = X._rows("SELECT expires_at, ctype FROM uploads WHERE id = ?", (m.group(1),))
        if not row or int(row[0]["expires_at"] or 0) < time.time():
            return ("InvalidParameter.URL", "素材地址是本站的临时上传文件，已过期或不存在（有效期 72 小时），请重新上传")
        ctype = (row[0]["ctype"] or "").split(";")[0].strip().lower()
        if ctype.startswith(("image/", "video/", "audio/")):
            return _type_mismatch(atype, ctype.split("/")[0], "Content-Type: %s" % ctype, ctype)
        return None
    head = _with_budget(lambda: _probe_head(url), 4)
    if head:
        status, ctype, _final = head
        # 2026-12-14：HEAD 返回 4xx/5xx 时不能直接判死。方舟 Seedance 输出的 TOS 预签名地址
        # 只对 GET 签名，HEAD 会固定回 403，而 GET 完全正常（实测 2026-12-14）。这类地址
        # 先交给下面 GET 前 64KB 复核，GET 也失败（_probe_url_head 返回 reject）才拒绝。
        if status < 400:
            if ctype.startswith(("image/", "video/", "audio/")):
                bad = _type_mismatch(atype, ctype.split("/")[0], "Content-Type: %s" % ctype, ctype)
                if bad:
                    return bad
                return None
            if _nonmedia_ctype(ctype):
                return ("InvalidParameter.Format",
                        "素材地址返回的不是图片 / 视频 / 音频（Content-Type: %s）。请确认 URL 直接指向媒体文件，而不是网页或下载页" % ctype)
            # 其他 Content-Type（application/mp4、application/x-download、octet-stream、空等）→ 继续 GET 嗅探
    got = _with_budget(lambda: _probe_url_head(url), 5)
    if not got:
        return None                      # 超时 / 网络异常：不确定，交给上游
    if got[0] == "reject":
        return (got[1], got[2])
    _, body, ctype, _final = got
    ext, ct = _sniff(body[:64] or b"")
    if not ext:
        if _nonmedia_ctype(ctype):
            return ("InvalidParameter.Format",
                    "素材地址返回的不是图片 / 视频 / 音频（Content-Type: %s，内容也识别不出格式）。请确认 URL 直接指向媒体文件，而不是网页或下载页" % ctype)
        return None
    return _type_mismatch(atype, ct.split("/")[0], ct, ct)


def _url_info(url, headers):
    """素材地址的 (字节数, Content-Type)：本站 /files/ 地址查库，别处的地址发一次 HEAD（失败再用 GET Range 查）；查不到返回 None。"""
    m = re.search(r"/files/([a-f0-9]{32}\.[a-z0-9]{2,5})(?:[?#]|$)", url)
    base = (PUBLIC_BASE or (_public_base(headers) if headers else "")).rstrip("/")
    if m and base and url.startswith(base + "/files/"):
        r = X._rows("SELECT bytes, ctype FROM uploads WHERE id = ?", (m.group(1),))
        if r:
            return int(r[0]["bytes"] or 0), r[0]["ctype"]
    try:
        return head_url(url)
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------ 素材库
def _sort_by_create_time(items):
    """把两个上游 key 的列表合并后按创建时间升序（与单 key 时上游的顺序一致）。老数据时间格式不统一：
    带 Z 的是 UTC，不带时区的是北京时间；解析失败的排最后。"""
    def key(it):
        iid = str(it.get("Id") or it.get("AssetId") or it.get("GroupId") or "")
        s = str(it.get("CreateTime") or "").strip()
        if not s:
            return (1, 0.0, iid)
        try:
            if s.endswith("Z"):
                dt = datetime.datetime.fromisoformat(s[:-1] + "+00:00")
            else:
                dt = datetime.datetime.fromisoformat(s.replace(" ", "T"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
            return (0, dt.timestamp(), iid)
        except Exception:  # noqa: BLE001
            return (1, 0.0, iid)
    return sorted(items, key=key)


def _list_from_slot(action, body, gids, slot):
    """把某个上游 key 下这些素材组相关的列表全部取回（上游每页最多 100，按 TotalCount / 不足一页停）。
    返回 (items, err)：err 非 None 时是 (code, d)。"""
    b = dict(body)
    b.pop("GroupId", None)
    f = dict(b.get("Filter") or {})
    f["GroupIds"] = gids
    ps = 100
    out = []
    for pg in range(1, 51):
        b.update({"Filter": f, "PageNumber": pg, "PageSize": ps})
        code, d = _upstream(action, b, slot)
        if code != 200:
            return None, (code, d)
        res = _result(d)
        items = res.get("Items") if isinstance(res.get("Items"), list) else []
        if not items:
            break
        out.extend(items)
        total = res.get("TotalCount")
        if isinstance(total, int):
            if len(out) >= total:
                break
            # 上游单页上限若比请求的 100 小（返回条数 < ps），只要还没到 TotalCount 也继续下一页，不能提前停
        elif len(items) < ps:
            break
    return out, None


def asset_api(query, body, headers):
    action = (query.get("Action") or query.get("action") or "").strip()
    version = (query.get("Version") or query.get("version") or VERSION).strip()
    uid = token_user(headers)
    if uid is None:
        return _asset_auth_fail(action or "Unknown")
    if action not in ACTIONS:
        return _fail(400, action or "Unknown", "InvalidAction",
                     "不支持的 Action，可用：" + "、".join(ACTIONS))
    if version != VERSION:
        return _fail(400, action, "InvalidVersion", "Version 只支持 " + VERSION)
    body = dict(body or {})
    kind = ACTIONS[action]
    prov = _provider(body.get("AssetProvider"))                  # 客户传了就用；没传会在下面按素材组 / 本地记录补

    if kind:                                                     # 查 / 改 / 删 单个资源：先验归属
        field = "BytedToken" if kind == "validate" else "Id"
        rid = body.get(field)
        if not rid:
            return _fail(400, action, "MissingParameter." + field, "缺少参数 " + field)
        if not _owned(kind, rid, uid):
            return _fail(404, action, "NotFound", "资源不存在或不属于当前账号")
        slot = _slot_of(kind, rid)
        if kind == "asset":
            gid = _group_of_asset(rid)
            body = _with_provider(body, _provider_of("group", gid) if gid else "")
        body = _with_provider(body, _provider_of(kind, rid))
        if action == "GetAsset" and kind == "asset":
            code, d = _get_asset_fallback(rid)                     # p 组 404 时用 ListAssets 兜底（2026-12-17）
        else:
            code, d = _upstream_any(action, body, kind, rid, slot=slot)
        if code == 200 and action == "GetAsset":
            _r = _result(d)
            _og = _old_group_of_shadow(_r.get("GroupId") or "")
            if _og:
                _r["GroupId"] = _og                              # 影子组 id 对客户端不可见，改回它认得的旧组 id
            _decorate_asset(_r)                                  # 2026-12-10：补 StatusText / Error.Hint，状态更具体
        if code == 200 and action == "GetVisualValidateResult":
            _claim(_result(d), uid, upkey=slot)                  # 认证通过后上游若给出素材组 / 素材，记到本人名下
        elif action == "GetVisualValidateResult" and _empty_result(code, d):
            return _validate_pending(rid)
        elif action == "UpdateAsset" and _not_ready(code, d):
            code, d = _update_when_ready(rid, body, code, d)
        if code == 200 and action == "DeleteAssetGroup":
            X._exec("DELETE FROM asset_owner WHERE (kind = 'group' AND id = ?) OR (kind = 'asset' AND group_id = ?)", (str(rid), str(rid)))
        elif code == 200 and action == "DeleteAsset":
            X._exec("DELETE FROM asset_owner WHERE kind = 'asset' AND id = ?", (str(rid),))
        elif action == "DeleteAssetGroup" and _delete_group_stuck(code, d):
            # 上游对个别火山组永久回 503 asset group deletion could not be registered（重试、先登记素材都无效，
            # 正常组删得掉）。从本地归属表移除并返回 200 + Warning，避免客户永远删不掉；上游残留对本站不可见
            # （列表、查询、引用都按本地归属判断）。
            X._exec("DELETE FROM asset_owner WHERE (kind = 'group' AND id = ?) OR (kind = 'asset' AND group_id = ?)", (str(rid), str(rid)))
            rm = (d or {}).get("ResponseMetadata") or {}
            up = rm.get("UpstreamRequestId") or rm.get("RequestId") or ""
            print("asset delete group fallback id=%s up=%s" % (rid, up), flush=True)
            code = 200
            d = {"ResponseMetadata": _meta(action), "Result": {
                "Id": str(rid),
                "Warning": "上游未能登记删除（asset group deletion could not be registered）；本站已从当前账号移除该组，上游残留不影响使用",
            }}
        return code, _scrub(_own_meta(d, action)), "private"

    if action == "CreateAssetGroup":
        body.setdefault("GroupType", "AIGC")
        body.setdefault("ProjectName", "default")
        slot = SLOT_DEFAULT
        code, d = _upstream(action, body, slot)
        gid = _result(d).get("Id") or _result(d).get("GroupId")
        if code == 200 and gid:
            _own("group", gid, uid, name=body.get("Name") or "", provider="", upkey=slot)
        return code, _scrub(_own_meta(d, action)), "private"

    if action == "CreateAsset":
        gid = body.get("GroupId")
        if not gid:
            return _fail(400, action, "MissingParameter.GroupId", "缺少参数 GroupId（先 CreateAssetGroup 建素材组）")
        if not _owned("group", gid, uid):
            print("asset group denied rid=%s uid=%s group=%s action=CreateAsset" % (request_id(), uid, gid), flush=True)
            return _fail(404, action, "NotFound", "素材组不存在或不属于当前账号（GroupId 须为当前账号通过 CreateAssetGroup 创建的素材组；不同账号 / 令牌之间素材库按账号隔离）")
        slot = _slot_of("group", gid)
        gprov = _provider_of("group", gid)
        if not prov:                                             # 同组的素材通道与素材组一致
            prov = gprov
            body = _with_provider(body, prov)
        url = str(body.get("URL") or "").strip()
        info = None
        if str(body.get("AssetType") or "").lower() == "audio" and url:
            info = _url_info(url, headers)                       # 音频超 15MB 上游当场拒、还只回一句 no Result：先自己查大小
            if info and info[0] and info[0] > AUDIO_ASSET_MAX:
                return _fail(400, action, "InvalidParameter.FileSize", _audio_too_big(info[0]))
        bad = _precheck_asset_url(url, str(body.get("AssetType") or "").strip().lower(), headers) if url else None
        if bad:                                                  # 地址明显不可用 / 内容不是声明类型：立刻回明确错误，不让客户等上游
            return _fail(400, action, bad[0], bad[1])
        code, d = _upstream_any(action, body, "group", gid, slot=slot)
        if _upstream_group_missing(code, d) and slot == SLOT_LEGACY:
            # 2026-12-17 电信 p 组素材库 CreateAsset 全 404 asset group is not found：在 t 组自动建同名影子组承接新建素材
            ng, _ec, _ed = _shadow_group(gid, uid)
            if ng:
                b2 = {k: v for k, v in body.items() if k != "AssetProvider"}
                b2["GroupId"] = ng
                c2, d2 = _upstream(action, b2, SLOT_DEFAULT)
                if c2 < 300:
                    code, d, slot = c2, d2, SLOT_DEFAULT
                    print("asset create shadowed rid=%s group=%s shadow=%s user=%s" % (request_id(), gid, ng, uid), flush=True)
                else:
                    code, d = c2, d2
        aid = _result(d).get("Id") or _result(d).get("AssetId")
        if code == 200 and aid:
            # 旧 p 组可能 409 自愈换了 provider（_upstream_any 会回写组记录），以组记录为准
            _own("asset", aid, uid, group_id=gid, name=body.get("Name") or "",
                 provider=_provider_of("group", gid) if slot == SLOT_LEGACY else "", url=url, upkey=slot)
        elif _empty_result(code, d):
            if info is None and url:
                info = _url_info(url, headers)
            d["ResponseMetadata"]["Error"]["Message"] = _reject_reason(body.get("AssetType"), info)
        return code, _scrub(_own_meta(d, action)), "private"

    if action == "CreateVisualValidateSession":
        body.setdefault("ProjectName", "default")
        slot = SLOT_DEFAULT
        code, d = _upstream(action, body, slot)
        tok = _result(d).get("BytedToken")
        if code == 200 and tok:
            _own("validate", tok, uid, upkey=slot)
        return code, _scrub(_own_meta(d, action)), "private"

    # 列表：只给自己的。素材库跨两个上游 key（旧 p 组 + 新 t 组）：按各自 key 分别查全部再合并、本地排序分页；
    # 上游按 Filter 过滤后本地仍按归属筛一遍（防上游忽略过滤条件时把别人的带出来）
    try:
        page = max(1, int(body.get("PageNumber") or 1))
        size = min(100, max(1, int(body.get("PageSize") or 20)))
    except (TypeError, ValueError):
        return _fail(400, action, "InvalidParameter", "PageNumber / PageSize 须为正整数")
    if action == "ListAssetGroups":
        mine = set(_owned_ids("group", uid))
        mine_groups = set()
        filt = dict(body.get("Filter") or {})
        want = [g for g in (filt.get("GroupIds") or list(mine)) if g in mine]
    else:
        mine_groups = set(_owned_ids("group", uid))
        mine = set(_owned_ids("asset", uid))
        filt = dict(body.get("Filter") or {})
        want = [g for g in (filt.get("GroupIds") or ([body["GroupId"]] if body.get("GroupId") else list(mine_groups))) if g in mine_groups]
    if not want:
        return 200, {"ResponseMetadata": _meta(action), "Result": {"Items": [], "PageNumber": page, "PageSize": size, "TotalCount": 0}}, "private"
    by_slot = {}
    for g in want:
        by_slot.setdefault(_slot_of("group", g), []).append(g)
    merged = []
    for slot, gids in by_slot.items():
        items, err = _list_from_slot(action, body, gids, slot)
        if err is not None:
            code, d = err
            return code, _scrub(_own_meta(d, action)), "private"
        merged.extend(items)
    if action == "ListAssets":
        # 旧 p 组的影子组（2026-12-17 起建在 t 组、本地记在旧组名下）：把影子组的素材也列出来，GroupId 改回旧组 id
        shadow_map = {}
        for g in want:
            ng = _shadow_of(g)
            if ng:
                shadow_map[ng] = g
        if shadow_map:
            sitems, serr = _list_from_slot(action, body, list(shadow_map), SLOT_DEFAULT)
            if serr is None:
                for it in sitems or []:
                    if it.get("GroupId") in shadow_map:
                        it = dict(it)
                        it["GroupId"] = shadow_map[it["GroupId"]]
                    merged.append(it)
    want_set = set(want)
    if action == "ListAssetGroups":
        keep = [it for it in merged if (it.get("Id") or it.get("GroupId")) in want_set]
    else:
        keep = [it for it in merged if it.get("GroupId") in want_set
                or (not it.get("GroupId") and (it.get("Id") or it.get("AssetId")) in mine)]
        for it in keep:
            _decorate_asset(it)                              # 2026-12-10：列表里的素材同样带 StatusText / Error.Hint
    keep = _sort_by_create_time(keep)
    total = len(keep)
    start = (page - 1) * size
    out = {"ResponseMetadata": _meta(action), "Result": {"Items": keep[start:start + size], "PageNumber": page, "PageSize": size, "TotalCount": total}}
    return 200, _scrub(out), "private"


# ------------------------------------------------------------------ 原生视频任务（火山 Contents API 写法）
_STATUS = {"SUCCESS": "succeeded", "FAILURE": "failed", "IN_PROGRESS": "running", "QUEUED": "queued", "SUBMITTED": "queued", "NOT_START": "queued"}

# 视频任务状态的中文说明（2026-12-10：客户只看 status 太模糊，查询 / 列表都带 status_text 和失败原因提示）
_TASK_STATUS_TEXT = {
    "queued": "排队中：任务已提交，等待上游开始生成，请继续轮询",
    "running": "生成中：上游正在生成视频，请继续轮询（一般 1–3 分钟）",
    "succeeded": "已完成：视频可下载（见 content.video_url / result_url）",
    "failed": "失败：视频没有生成，原因见 error；预扣费用会按实际退还",
    "cancelled": "已取消：任务已取消，预扣费用会按实际退还",
    "expired": "已过期：任务过期未完成，预扣费用会按实际退还",
}


def _task_error_hint(code, msg):
    """把常见的视频任务失败原因翻成可操作的中文提示（附在 error.hint）。"""
    s = ("%s %s" % (code or "", msg or "")).lower()
    if ("sensitivecontent" in s or "policyviolation" in s or "sensitive information" in s or "sensitive content" in s
            or "色情词" in s or "不允许生成" in s or "违禁" in s or "审核未通过" in s):
        return "内容安全审核未通过（提示词 / 图片 / 视频），本次预扣会全退；请修改内容后重试（可用 Prompt 合规助手获取合规改写）"
    if "tasktypeconstraint" in s:
        return "该任务类型与参数组合不被支持（例如视频编辑要求比例 / 时长跟随原视频），请调整参数"
    if "unsupportedresolution" in s or ("resolution" in s and ("not support" in s or "unsupported" in s)):
        return "分辨率不支持，请改用 480p / 720p / 1080p / 4k"
    if "dimensions are too small" in s:
        return "参考图尺寸太小（最小 14 像素），请换分辨率更高的图片"
    if "draft_task" in s or "draft task" in s:
        return "样片 / 成片参数不符合要求（成片只能带 draft_task、必须 1080p），请对照文档样片模式一节"
    if "copyright" in s:
        return "输出视频可能涉及版权限制，本次预扣会全退；请更换提示词 / 素材"
    if "ratelimit" in s or "rpm" in s or "too many" in s:
        return "上游限流（并发 / 频率），请稍后重试"
    if "timeout" in s or "timed out" in s:
        return "上游处理超时，请稍后重试；预扣费用按实际退还"
    if "upstream task not found" in s or "task not exist" in s:
        return "上游找不到该任务（可能任务已过期或被上游清理）；如有预扣，费用会按实际退回"
    return ""


def _gate(method, path, headers, body=None):
    h = {"Authorization": (headers.get("Authorization") or "").strip(), "Content-Type": "application/json", "Accept": "application/json",
         "X-Request-Id": request_id()}
    for k in ("X-Real-IP", "X-Forwarded-For"):
        if headers.get(k):
            h[k] = headers.get(k)
    req = urllib.request.Request(GATE + path, data=json.dumps(body, ensure_ascii=False).encode() if body is not None else None,
                                 method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read(8 << 20) or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read(1 << 20) or b"{}")
        except ValueError:
            return e.code, {}
    except Exception:  # noqa: BLE001
        return 502, {}


# 火山方舟官方错误码表（docs/82379/1299023）：401 AuthenticationError / Unauthorized、404 … / NotFound，其余 BadRequest
_VTYPE = {"AuthenticationError": "Unauthorized", "TaskNotFound": "NotFound", "InvalidEndpointOrModel.NotFound": "NotFound",
          "ServiceUnavailable": "ServiceUnavailable"}
def _vtask_auth_fail():
    """火山原生接口鉴权失败：按 token_user 记下的原因给具体提示；db_error 用 503。"""
    if _auth_why() == "db_error":
        return 503, _verr("ServiceUnavailable", _auth_detail()), "private"
    return 401, _verr("AuthenticationError", "The API key in the request is missing or invalid（%s）" % _auth_detail()), "private"


def _verr(code, msg, param=""):
    """火山原生写法接口自己的报错（与 _err_obj 同结构）。"""
    if code in ("InvalidParameter", "MissingParameter") and not param:
        m = re.match(r"(page_num|page_size|filter\.\w+|model|content)", msg)
        param = m.group(1) if m else ""
    _log_err("vtask", "-", code, "param=%s" % param)
    return {"error": {"code": code, "message": msg, "param": param, "type": _VTYPE.get(code, "BadRequest"), "request_id": request_id()}}


def _err_obj(d, default):
    """火山原生写法的错误：{"error": {code, message, param, type, request_id}}（闸门已统一成结构化错误，这里只换成火山字段）。"""
    e = d.get("error") if isinstance(d.get("error"), dict) else {}
    code = e.get("code") or (d.get("code") if isinstance(d.get("code"), str) else None) or "InvalidParameter"
    msg = e.get("message") or d.get("message") or default
    # request_id 用本站这次请求的（与响应头 X-Request-Id、访问日志一致）；闸门 / 宿主那一跳的请求 ID 另放 upstream_request_id
    out = {"code": str(code), "message": _HIDE.sub("", str(msg)), "param": str(e.get("param") or ""), "type": "BadRequest",
           "request_id": request_id()}
    if e.get("request_id") and e["request_id"] != out["request_id"]:
        out["upstream_request_id"] = e["request_id"]
    if e.get("upstream_code"):
        out["upstream_code"] = e["upstream_code"]
    # 2026-12-30：把闸门补的合规提示（compliance / suggested_prompt）透传给火山原生写法客户端
    for k in ("compliance", "suggested_prompt", "hint"):
        if e.get(k) is not None:
            out[k] = e[k]
    _log_err("vtask", "-", out["code"], "param=%s" % out["param"])
    return {"error": out}


def vtask_create(body, headers):
    """火山原生请求体 → 本站 /v1/video/generations：text 进 prompt，其余素材进 metadata.content，其余字段原样进 metadata。"""
    # 官方 SDK（volcengine-python-sdk 5.0.x）把没传的参数都发成 null（"duration": null …），官方按「没写」处理；这里同样去掉，
    # 否则样片转成片会被当成「又传了 duration / ratio / seed」拒掉（2026-11-25 用官方 SDK 实测发现）
    body = {k: v for k, v in body.items() if v is not None}
    model = (body.get("model") or "").strip() if isinstance(body.get("model"), str) else ""
    content = body.get("content")
    if not model:
        return 400, _verr("MissingParameter", "The request failed because it is missing `model` parameter（缺少 model）", "model"), "private"
    if not isinstance(content, list) or not content:
        return 400, _verr("MissingParameter", "The request failed because it is missing `content` parameter（缺少 content，或不是非空数组）", "content"), "private"
    uid = token_user(headers)
    if uid is None:
        return _vtask_auth_fail()
    for ref in set(re.findall(r"asset://([A-Za-z0-9._:\-]{1,160})", json.dumps(content, ensure_ascii=False))):
        if not _owned("asset", ref, uid):                      # 素材 ID 只能用自己登记的
            return 404, _verr("NotFound", "素材 asset://%s 不存在或不属于当前账号（asset:// 后只能填素材库 CreateAsset 返回的素材 ID，形如 asset-2026…；未登记素材请直接在 content 里传公网图片 URL 或 data:image/...;base64）" % ref), "private"
    if any(isinstance(c, dict) and c.get("type") == "draft_task" for c in content) and len(content) != 1:
        # 样片转成片：上游只收这一项（其余规则、样片归属与状态由闸门 draft.go 检查）
        return 400, _verr("InvalidParameter", "使用 draft_task 时 content 里只能有这一项：成片会沿用样片的提示词和素材，"
                          "不能再带文字、图片、视频或音频（要改请重新生成样片）", "content"), "private"
    texts = [c.get("text") for c in content if isinstance(c, dict) and c.get("type") == "text" and isinstance(c.get("text"), str)]
    media = [c for c in content if isinstance(c, dict) and c.get("type") != "text"]
    n_inline, err = offload_inline(media, uid, _public_base(headers))
    if err:
        return 400, _verr("InvalidParameter", "base64 素材转存失败（请求体超过约 1MB 时本站会把 base64 素材换成临时地址再提交）：%s。"
                          "也可以改用公网 URL、素材库 asset://，或先用 /v1/api/asset/upload 上传" % err, "content"), "private"
    if n_inline:
        print("asset inline stored count=%d user=%s via=vtask" % (n_inline, uid), flush=True)
    cb = body.get("callback_url")
    if cb is not None:
        cb_err = _check_callback_url(cb)
        if cb_err:
            return 400, _verr("InvalidParameter", cb_err, "callback_url"), "private"
    # callback_url 由本站按任务状态代发（见 _callback_loop），不发给上游
    meta = {k: v for k, v in body.items() if k not in ("model", "content", "callback_url")}
    if media:
        meta["content"] = media
    prompt = "\n".join(t for t in texts if t.strip())
    if not prompt.strip() and media and not any(isinstance(c, dict) and c.get("type") == "draft_task" for c in media):
        # 官方允许只传素材不写文字；宿主要求 prompt 非空 → 给占位 prompt，运营商线路的上游转接会删掉它
        if not is_shim_model(model):
            return 400, _verr("MissingParameter", "这条线路需要文字提示词：content 里请加一项 {\"type\":\"text\",\"text\":\"…\"}"
                              "（运营商线路 doubao-seedance-* 模型可以只传素材）", "content"), "private"
        prompt = NO_TEXT_PROMPT
    req = {"model": model, "prompt": prompt, "metadata": meta}
    # 可灵 3.0 系（Kling-3.0 / Kling-3.0-Omni / Kling-O1，上游腾讯云 VOD 风格）不认 metadata.resolution/duration：
    # 火山原生写法转过来的 resolution/duration 要再补成它认的 size + seconds（不然上游回 missing_output_config；
    # 2026-12-16 全模型最便宜冒烟测试发现）。metadata 保留，generate_audio 等字段仍由其透传。
    _mbase = model.split("/")[0].split("~")[0]
    if _mbase in ("Kling-3.0", "Kling-3.0-Omni", "Kling-O1"):
        _res = str(meta.get("resolution") or "").strip().lower()
        _dur = meta.get("duration")
        _sizes = {"480p": "854x480", "720p": "1280x720", "768p": "1366x768", "1080p": "1920x1080",
                  "2k": "2560x1440", "1440p": "2560x1440", "4k": "3840x2160"}
        _size = _sizes.get(_res) or (_res if re.match(r"^\d{3,4}x\d{3,4}$", _res) else "")
        if _size and _dur not in (None, ""):
            # 上游（腾讯云 VOD 风格）对「带 metadata 但不含 OutputConfig」的请求直接回 missing_output_config；
            # 补 metadata.OutputConfig（Resolution/Duration[/AspectRatio]）后才认；顶层 seconds/size 用来让插件正确预扣。
            try:
                _dint = int(_dur)
            except (TypeError, ValueError):
                _dint = _dur
            _oc = {"Resolution": _res, "Duration": _dint}
            # 实测：metadata 里同时有 resolution/duration 时，OutputConfig 必须带 AspectRatio，否则仍回 missing_output_config
            _ratio = meta.get("ratio") or meta.get("aspect_ratio") or "16:9"
            _oc["AspectRatio"] = str(_ratio)
            meta = dict(meta, OutputConfig=_oc)
            req = {"model": model, "prompt": prompt, "seconds": str(_dur), "size": _size, "metadata": meta}
    code, d = _gate("POST", "/v1/video/generations", headers, req)
    e = d.get("error") if isinstance(d.get("error"), dict) else {}
    tid = d.get("task_id") or d.get("id")
    if code == 503 and (e.get("code") or d.get("code")) == "model_not_found" and not tid:
        # 任务插件模型（upstream-video 认领的 type 61 渠道，如 magi-2 / Kling / MiniMax-H3 / wan3.0-video）在
        # /v1/video/generations 上认领不到插件（该路径不在宿主协议表 → PinTaskPluginEndpoint 不 pin → distributor
        # 挂空任务插件过滤，type 61 渠道全被排除 → 503 model_not_found）；同一请求改走 /v1/videos（openai_video 协议）
        # 才能 pin 到插件、选到 type 61 渠道（2026-12-16 客户用火山原生接口调 magi-2 报 404 的根因）。
        code, d = _gate("POST", "/v1/videos", headers, req)
        e = d.get("error") if isinstance(d.get("error"), dict) else {}
        tid = d.get("task_id") or d.get("id")
    if code == 200 and tid:
        # 与火山 / 运营商一致：id、task_id 直接给官方任务 ID（cgt-…）；本站任务 ID 放 site_task_id
        cgt = None
        for i in range(3):
            rows = _task_rows("user_id = %d AND task_id = '%s'" % (uid, tid)) or []
            cgt = rows[0].get("upstream_task_id") if rows else None
            if cgt or i == 2:
                break
            time.sleep(0.5)
        cgt = cgt if cgt and CGT_RE.match(cgt) else None
        out = {"id": cgt or tid, "task_id": cgt or tid, "site_task_id": tid,
               "status": "queued", "status_text": _TASK_STATUS_TEXT["queued"]}
        if cgt:
            out["upstream_task_id"] = cgt
        if cb:
            X._exec("INSERT OR REPLACE INTO vtask_callback (task_id, user_id, url, created_at) VALUES (?,?,?,?)", (tid, uid, cb, int(time.time())))
        return 200, out, "private"
    e = d.get("error") if isinstance(d.get("error"), dict) else {}
    if code == 503 and (e.get("code") or d.get("code")) == "model_not_found":
        # 宿主对没有可用渠道的模型名回 503 model_not_found；官方对不存在 / 无权访问的模型回 404
        return 404, _verr("InvalidEndpointOrModel.NotFound", "The model or endpoint %s does not exist or you do not have access to it"
                          "（模型不存在或当前令牌无权使用；可用模型见 GET /v1/models）" % model, "model"), "private"
    return (code if code >= 400 else 502), _err_obj(d, "提交失败"), "private"


def _compliance_meta():
    """2026-12-29：内容审核 / 版权类失败时，在 error 里附 Prompt 合规助手（见 monitor/compliance.py）。"""
    return {"tool": "https://api.xibuchantou.com/market/compliance.html",
            "api": "POST https://api.xibuchantou.com/public/compliance/check",
            "message": "把提示词贴到 Prompt 合规助手（免费）可得到合规的最小改动改写建议"}


_SENSITIVE_WORDS = ("sensitive information", "sensitivecontent", "sensitive content", "policyviolation",
                    "copyright", "content safety", "内容审核", "敏感", "版权", "色情", "不允许生成", "违禁", "审核未通过")


def _attach_compliance_hint(out):
    e = out.get("error")
    if isinstance(e, dict) and "compliance" not in e:
        s = (str(e.get("code") or "") + " " + str(e.get("message") or "")).lower()
        if any(w in s for w in _SENSITIVE_WORDS):
            e["compliance"] = _compliance_meta()
    return out


def _task_error(data, fail_reason):
    """失败任务的 error：上游应答里有 error.code（如 OutputVideoSensitiveContentDetected.PolicyViolation）就照给，没有才是 TaskFailed。"""
    up = data.get("error") if isinstance(data.get("error"), dict) else {}
    code = str(up.get("code") or "").strip() or "TaskFailed"
    msg = str(up.get("message") or "").strip() or (fail_reason or "生成失败")
    return {"code": code, "message": _HIDE.sub("", msg)}


def _hidden(task_id):
    return bool(X._rows("SELECT 1 FROM vtask_hidden WHERE task_id = ?", (task_id,)))


def vtask_get(task_id, headers):
    if not ID_RE.match(task_id or ""):
        return 404, _verr("TaskNotFound", "任务不存在"), "private"
    uid = token_user(headers)
    row = None
    if task_id.startswith("cgt-"):
        # 允许直接用上游官方任务 ID 查询（供应商/客户对账用）
        if uid is None:
            return _vtask_auth_fail()
        rows = _task_rows("user_id = %d AND upstream_task_id = '%s'" % (uid, task_id)) or []
        if not rows:
            return 404, _verr("TaskNotFound", "任务不存在"), "private"
        row = rows[0]
        task_id = row["task_id"]
    if _hidden(task_id):
        return 404, _verr("TaskNotFound", "任务不存在"), "private"
    if row is None and uid is not None:
        rows = _task_rows("user_id = %d AND task_id = '%s'" % (uid, task_id)) or []
        row = rows[0] if rows else None
    if uid is None:
        return _vtask_auth_fail()
    code, d = _gate("GET", "/v1/video/generations/" + task_id, headers)
    t = d.get("data") if isinstance(d.get("data"), dict) else None
    if code != 200 or not t:
        if code in (400, 404) and "task_not_exist" in json.dumps(d):
            return 404, _verr("TaskNotFound", "任务不存在"), "private"
        return (code if code >= 400 else 404), _err_obj(d, "任务不存在"), "private"
    out = dict(t.get("data") or {}) if isinstance(t.get("data"), dict) else {}
    cgt = row.get("upstream_task_id") if row and CGT_RE.match(row.get("upstream_task_id") or "") else None
    out.update({"id": cgt or task_id, "task_id": cgt or task_id, "site_task_id": task_id,
                "status": _STATUS.get(t.get("status"), out.get("status") or "queued")})
    if cgt:
        out["upstream_task_id"] = cgt
    # 模型名用客户提交时写的（任务记录里的），不用上游应答里的：运营商线路上游回的是接入点真名（*-s1-nd），
    # 2026-11-20 起对外名是火山官方 model-id；代理的记录带「~agent」后缀，去掉
    origin = (row or {}).get("model") or (t.get("properties") or {}).get("origin_model_name")
    if origin:
        out["model"] = origin
    out["model"] = _public_model(out.get("model"))
    if t.get("status") == "FAILURE":
        reason = (t.get("fail_reason") or "").strip().lower()
        if reason in ("cancelled", "expired"):
            out["status"] = reason
        else:
            out["error"] = _task_error(out, t.get("fail_reason"))
    out["status_text"] = _TASK_STATUS_TEXT.get(out.get("status"), "")
    if isinstance(out.get("error"), dict):
        hint = _task_error_hint(out["error"].get("code"), out["error"].get("message"))
        out["error"]["hint"] = hint or ("失败原因：%s；如有预扣，费用会按实际退回" % (out["error"].get("message") or out["error"].get("code") or "未知"))
        _attach_compliance_hint(out)
    # 任务插件（upstream-video，如 magi-2 / Kling / MiniMax-H3）的任务对象 data 里只有 output.video_url（下面会被 pop 掉），
    # 成片地址在顶层 result_url：补成火山格式的 content.video_url（与 _volc_task 列表一致，2026-12-16）
    if t.get("status") == "SUCCESS" and t.get("result_url"):
        if isinstance(out.get("content"), dict):
            out["content"].setdefault("video_url", t["result_url"])
        else:
            out["content"] = {"video_url": t["result_url"]}
    out.pop("output", None)
    return 200, _scrub(out), "private"


# ------------------------------------------------------------------ 任务列表 / 取消（火山 Contents API 写法）
_NEW = {"queued": "('NOT_START','SUBMITTED','QUEUED')", "running": "('IN_PROGRESS')", "succeeded": "('SUCCESS')",
        "failed": "('FAILURE')", "cancelled": "('FAILURE')", "expired": "('FAILURE')"}
TID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
CGT_RE = re.compile(r"^cgt-[A-Za-z0-9\-]{1,64}$")
MODEL_RE = re.compile(r"^[A-Za-z0-9._:/\- ~]{1,100}$")


# 代理价（2026-11-20）：代理的任务记录里模型名带「~agent」后缀（闸门换的名，按代理价计），给客户看时去掉
AGENT_SUFFIX = "~agent"
# 运营商线路改名（2026-11-20 *-s1-nd → 火山官方 model-id）：按模型筛任务列表时新旧名都算
_RENAMED = {"doubao-seedance-2-0-s1-nd": "doubao-seedance-2-0-260128", "doubao-seedance-2-5-s1-nd": "doubao-seedance-2-5-260628"}


def _public_model(m):
    return m[:-len(AGENT_SUFFIX)] if isinstance(m, str) and m.endswith(AGENT_SUFFIX) else m


def _model_aliases(model):
    """filter.model 的等价名：本名、代理价名、改名前后的名字（含 /yys、/dx 写法）"""
    base = _public_model(model)
    tail = ""
    for t in ("/yys", "/dx"):
        if base.endswith(t):
            base, tail = base[:-len(t)], t
    olds = {old for old, new in _RENAMED.items() if base in (old, new)} | {_RENAMED.get(base, base)}
    names = set()
    for b in olds | {base}:
        for t in {tail, "/yys", "/dx"} if tail else {""}:
            names.update({b + t, b + t + AGENT_SUFFIX})
    return sorted(n for n in names if MODEL_RE.match(n))


def _task_rows(where, order_limit=""):
    """查 vt_user_tasks（staff_ro 只读视图）。where 里只拼过了正则的值。返回 dict 列表。"""
    sql = ("SELECT coalesce(jsonb_agg(t), '[]'::jsonb)::text FROM (SELECT task_id, user_id, channel_id, status, fail_reason, created_at, "
           "updated_at, model, upstream_task_id, result_url, data::jsonb AS data FROM vt_user_tasks WHERE %s %s) t" % (where, order_limit))
    rows = A.psql(sql, timeout=20)
    if rows is None:
        return None
    try:
        return json.loads("\t".join(rows[0]) if rows else "[]")
    except ValueError:
        return None


def _volc_task(t):
    out = dict(t.get("data") or {}) if isinstance(t.get("data"), dict) else {}
    st = _STATUS.get(t.get("status"), "queued")
    if t.get("status") == "FAILURE" and (t.get("fail_reason") or "").strip().lower() in ("cancelled", "expired"):
        st = (t.get("fail_reason") or "").strip().lower()
    cgt = t.get("upstream_task_id") if CGT_RE.match(t.get("upstream_task_id") or "") else None
    out.update({"id": cgt or t["task_id"], "task_id": cgt or t["task_id"], "site_task_id": t["task_id"], "status": st,
                "model": _public_model(t.get("model") or out.get("model")), "created_at": t.get("created_at"), "updated_at": t.get("updated_at")})
    if cgt:
        out["upstream_task_id"] = cgt
    if st == "succeeded" and t.get("result_url"):
        out.setdefault("content", {}).setdefault("video_url", t["result_url"])
    if st == "failed":
        out["error"] = _task_error(out, t.get("fail_reason"))
    out["status_text"] = _TASK_STATUS_TEXT.get(st, "")
    if isinstance(out.get("error"), dict):
        hint = _task_error_hint(out["error"].get("code"), out["error"].get("message"))
        out["error"]["hint"] = hint or ("失败原因：%s；如有预扣，费用会按实际退回" % (out["error"].get("message") or out["error"].get("code") or "未知"))
        _attach_compliance_hint(out)
    out.pop("output", None)
    return _scrub(out)


def vtask_list(query, headers):
    uid = token_user(headers)
    if uid is None:
        return _vtask_auth_fail()
    q = query or {}
    first = lambda k, d=None: (q.get(k) or [d])[0] if isinstance(q.get(k), list) else (q.get(k) if q.get(k) is not None else d)
    try:   # 官方：page_num / page_size 取值 [1, 500]，page_size 默认 20；越界回 400
        page, size = int(first("page_num", 1)), int(first("page_size", 20))
    except (TypeError, ValueError):
        return 400, _verr("InvalidParameter", "page_num / page_size 须为 1–500 的整数"), "private"
    if not 1 <= page <= 500:
        return 400, _verr("InvalidParameter", "The specified parameter `page_num` is invalid（取值 1–500）", "page_num"), "private"
    if not 1 <= size <= 500:
        return 400, _verr("InvalidParameter", "The specified parameter `page_size` is invalid（取值 1–500）", "page_size"), "private"
    # 火山原生任务列表：运营商线路（platform 45）+ 任务插件模型（upstream-video，如 magi-2）都要列出来
    where = ["user_id = %d" % uid, "platform IN ('45', 'upstream-video', 'doubao')"]
    st = first("filter.status")
    if st:
        if st not in _NEW:    # 未知状态：官方 / 上游都回空列表，不报错
            return 200, {"items": [], "total": 0}, "private"
        where.append("status IN %s" % _NEW[st])
        if st in ("cancelled", "expired"):
            where.append("lower(fail_reason) = '%s'" % st)
        elif st == "failed":
            where.append("lower(coalesce(fail_reason, '')) NOT IN ('cancelled', 'expired')")
    ids = [x for v in (q.get("filter.task_ids") or []) for x in str(v).split(",") if x.strip()] if isinstance(q.get("filter.task_ids"), list) \
        else [x for x in str(q.get("filter.task_ids") or "").split(",") if x.strip()]
    if ids:
        if len(ids) > 500 or not all(TID_RE.match(x.strip()) for x in ids):
            return 400, _verr("InvalidParameter", "filter.task_ids 格式不对"), "private"
        lst = ",".join("'%s'" % x.strip() for x in ids)
        where.append("(task_id IN (%s) OR upstream_task_id IN (%s))" % (lst, lst))     # 本站 ID、官方 ID 都认
    model = first("filter.model")
    if model:
        if not MODEL_RE.match(model):
            return 400, _verr("InvalidParameter", "filter.model 格式不对"), "private"
        names = _model_aliases(model)
        where.append("model IN (%s)" % ",".join("'%s'" % n for n in names))   # 代理价名、改名前的旧名都算同一个模型
    hidden = [r["task_id"] for r in X._rows("SELECT task_id FROM vtask_hidden WHERE user_id = ?", (uid,))]
    hidden = [h for h in hidden if TID_RE.match(h)]
    if hidden:
        where.append("task_id NOT IN (%s)" % ",".join("'%s'" % h for h in hidden))
    w = " AND ".join(where)
    cnt = A.psql("SELECT count(*) FROM vt_user_tasks WHERE " + w, timeout=20)
    rows = _task_rows(w, "ORDER BY id DESC LIMIT %d OFFSET %d" % (size, (page - 1) * size))
    if rows is None or cnt is None:
        return 503, _verr("ServiceUnavailable", "暂时查不到任务列表，请稍后重试"), "private"
    return 200, {"items": [_volc_task(t) for t in rows], "total": int(cnt[0][0]) if cnt else 0}, "private"


def _upstream_cancel(cgt, key):
    req = urllib.request.Request("%s/api/v3/contents/generations/tasks/%s" % (UP, cgt), method="DELETE",
                                 headers={"Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, {}
    except urllib.error.HTTPError as e:
        try:
            d = json.loads(e.read(1 << 20) or b"{}")
        except ValueError:
            d = {}
        return e.code, d
    except Exception:  # noqa: BLE001
        return 502, {}


def vtask_delete(task_id, headers):
    """火山语义：排队中 → 取消（上游取消后本站按失败退款）；已结束 → 删除记录（列表与查询不再返回）；运行中不能取消。"""
    uid = token_user(headers)
    if uid is None:
        return _vtask_auth_fail()
    if not TID_RE.match(task_id or ""):
        return 404, _verr("TaskNotFound", "任务不存在"), "private"
    col = "upstream_task_id" if task_id.startswith("cgt-") else "task_id"          # 本站 ID、官方 ID 都认
    rows = _task_rows("user_id = %d AND %s = '%s'" % (uid, col, task_id))
    if rows:
        task_id = rows[0]["task_id"]
    if _hidden(task_id):
        return 404, _verr("TaskNotFound", "任务不存在"), "private"
    if rows is None:
        return 503, _verr("ServiceUnavailable", "暂时查不到任务，请稍后重试"), "private"
    if not rows:
        return 404, _verr("TaskNotFound", "任务不存在"), "private"
    t = rows[0]
    st = t.get("status")
    if st in ("SUCCESS", "FAILURE"):
        X._exec("INSERT OR REPLACE INTO vtask_hidden (task_id, user_id, hidden_at) VALUES (?,?,?)", (task_id, uid, int(time.time())))
        return 200, {}, "private"
    if st == "IN_PROGRESS":
        return 409, _verr("InvalidAction.TaskRunning", "任务已在生成中，不能取消，请等它结束"), "private"
    cid = int(t.get("channel_id") or 0)
    key = ""
    if cid and t.get("upstream_task_id"):
        kr = A.psql("SELECT relay_channel_key(%d)" % cid)
        if kr and kr[0] and kr[0][0]:
            key = kr[0][0]
    if cid not in CANCEL_CHANNELS or not t.get("upstream_task_id") or not key:
        return 409, _verr("Unsupported", "该线路暂不支持取消排队中的任务"), "private"
    for i in range(4):                       # 刚提交的任务上游可能还在建，会回「at the moment ... retry later」，隔 2 秒重试
        code, d = _upstream_cancel(t["upstream_task_id"], key)
        m = str(((d.get("error") or {}).get("message") if isinstance(d.get("error"), dict) else "") or "")
        if code in (200, 204) or "at the moment" not in m:
            break
        time.sleep(2)
    if code in (200, 204):
        return 200, {}, "private"
    msg = ((d.get("error") or {}).get("message") if isinstance(d.get("error"), dict) else None) or "取消失败"
    if "running" in msg.lower():
        return 409, _verr("InvalidAction.TaskRunning", "任务已在生成中，不能取消，请等它结束"), "private"
    return (code if code >= 400 else 502), _verr("CancelFailed", _HIDE.sub("", msg)), "private"


# ------------------------------------------------------------------ 任务状态回调（callback_url）
# 火山官方：创建任务时填 callback_url，任务状态变化（queued / running / succeeded / failed / expired）时向它 POST 与查询接口
# 相同的任务对象；succeeded / failed 5 秒内没收到成功应答会再回调，共 3 次。运营商网关不回调（2026-11-25 实测：直连上游带
# callback_url 的任务成功后一次回调都没有），所以由本站按任务状态变化代发，callback_url 不再发给上游。
# 只连公网 IP（解析一次、按 IP 连接），72 小时后不再回调；客户删除（DELETE）的任务停止回调。
CALLBACK_TRIES = 3
CALLBACK_MAX_AGE = 72 * 3600
CALLBACK_EVERY = 5
_TERMINAL = ("succeeded", "failed", "expired", "cancelled")


def _check_callback_url(u):
    from urllib.parse import urlsplit
    if not isinstance(u, str) or not u.strip() or len(u) > 1024:
        return "callback_url 须为 http / https 地址（不超过 1024 字符）"
    try:
        p = urlsplit(u.strip())
        port = p.port
    except ValueError:
        return "callback_url 格式不对"
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
        return "callback_url 须为 http / https 公网地址"
    return None


def _post_callback(url, data):
    """POST 回调（5 秒超时，最多跟 3 次 301/302/303/307/308 重定向，保留 POST 与请求体）。
    返回 (HTTP 状态码, 错误说明)；连不上返回 (0, 原因)。"""
    from urllib.parse import urljoin, urlsplit
    cur, last = url, (0, "")
    for _ in range(4):
        u = urlsplit(cur)
        try:
            port = u.port or (443 if u.scheme == "https" else 80)
        except ValueError:
            return 0, "bad_port"
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
            return 0, "bad_url"
        ip, err = _public_ip(u.hostname, port)
        if not ip:
            return 0, err
        conn = (_PinHTTPS if u.scheme == "https" else _PinHTTP)(u.hostname, port, ip, timeout=5)
        try:
            conn.request("POST", _safe_target(u), body=data,
                         headers={"Content-Type": "application/json", "User-Agent": "relay-callback/1.0"})
            r = conn.getresponse()
            r.read(64 << 10)
            if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
                cur = urljoin(cur, r.getheader("Location"))
                last = (r.status, "")
                continue
            return r.status, ""
        except (OSError, http.client.HTTPException, ssl.SSLError, ValueError, UnicodeError) as e:
            return 0, type(e).__name__
        except Exception as e:  # noqa: BLE001
            return 0, type(e).__name__
        finally:
            conn.close()
    return last


def callback_tick():
    rows = X._rows("SELECT task_id, url, last_status, tries, created_at FROM vtask_callback WHERE done = 0 ORDER BY created_at LIMIT 200")
    rows = [r for r in rows if TID_RE.match(r["task_id"] or "")]
    if not rows:
        return 0
    now, sent = int(time.time()), 0
    tasks = {t["task_id"]: t for t in (_task_rows("task_id IN (%s)" % ",".join("'%s'" % r["task_id"] for r in rows)) or [])}
    for r in rows:
        tid = r["task_id"]
        try:
            if now - (r["created_at"] or now) > CALLBACK_MAX_AGE or _hidden(tid):
                X._exec("UPDATE vtask_callback SET done = 1 WHERE task_id = ?", (tid,))
                continue
            t = tasks.get(tid)
            if not t:
                continue
            obj = _volc_task(t)
            st = obj.get("status")
            if st == r["last_status"]:
                continue
            code, err = _post_callback(r["url"], json.dumps(obj, ensure_ascii=False).encode())
            sent += 1
            ok = 200 <= code < 300
            print("vtask callback task=%s status=%s http=%s %s" % (tid, st, code, err), flush=True)
            if st in _TERMINAL:
                tries = (r["tries"] or 0) + 1
                if ok or tries >= CALLBACK_TRIES:
                    X._exec("UPDATE vtask_callback SET last_status = ?, tries = ?, done = 1 WHERE task_id = ?", (st, tries, tid))
                else:                                       # 没收到成功应答：下一轮（约 5 秒后）再发，共 3 次
                    X._exec("UPDATE vtask_callback SET tries = ? WHERE task_id = ?", (tries, tid))
            elif ok:
                X._exec("UPDATE vtask_callback SET last_status = ? WHERE task_id = ?", (st, tid))
            # 非终态没发成功：不更新 last_status，下一轮重试，避免 running 事件永久丢失
        except Exception as e:  # noqa: BLE001
            print("vtask callback row error task=%s %r" % (tid, e), flush=True)
            continue
    return sent


def _callback_loop():
    time.sleep(10)
    while True:
        try:
            callback_tick()
        except Exception as e:  # noqa: BLE001
            print("vtask callback loop error %r" % e, flush=True)
        time.sleep(CALLBACK_EVERY)


# ------------------------------------------------------------------ 素材归属（给闸门查，/internal/ 只在容器网络里可达）
def internal_owned(query):
    q = {k: (v[0] if isinstance(v, list) else v) for k, v in (query or {}).items()}
    try:
        uid = int(q.get("uid") or "")
    except ValueError:
        return {"ok": False, "missing": []}
    ids = [x for x in (q.get("ids") or "").split(",") if x][:50]
    miss = [x for x in ids if not _owned("asset", x, uid)]
    return {"ok": not miss and bool(ids), "missing": miss}

def internal_urls(query):
    """内网接口：把本人名下 ACTIVE 素材换成上游当前签发的公网 URL。

    多上游 key 后，asset://ID 在不同 key 下是隔离的；视频请求换渠道时上游会报
    asset owned by another API key。这里用持有素材的 UP_KEY 现取签名 URL，闸门把
    asset://ID 替换成 URL，上游就能直接下载，不再受 key 归属限制。
    """
    q = {k: (v[0] if isinstance(v, list) else v) for k, v in (query or {}).items()}
    try:
        uid = int(q.get("uid") or "")
    except ValueError:
        return {"assets": {}}
    ids = [x for x in (q.get("ids") or "").split(",") if x][:50]
    out = {}
    for rid in ids:
        if not _owned("asset", rid, uid):
            out[rid] = {"error": "not_found"}
            continue
        slot = _slot_of("asset", rid)
        st, obj = _upstream_any("GetAsset", _with_provider({"Id": rid}, _provider_of("asset", rid) or _provider_of("group", _group_of_asset(rid))), "asset", rid, slot=slot)
        used_list = False
        if st == 404 and slot == SLOT_LEGACY:
            it = _asset_via_list(rid, slot)                    # 2026-12-17 p 组 GetAsset 404 兜底
            if it:
                st, obj, used_list = 200, {"Result": it}, True
        res = (obj.get("Result") if isinstance(obj, dict) else None) or (obj if isinstance(obj, dict) else None)
        if st == 200 and isinstance(res, dict):
            url = str(res.get("URL") or res.get("Url") or "")
            if used_list:
                # ListAssets 里的 URL 是网关缓存里的旧签名（可能已过期），优先用建素材时记下的源 URL
                src = _source_url(rid)
                if src.startswith(("http://", "https://")):
                    url = src
            status = str(res.get("Status") or "")
            atype = str(res.get("AssetType") or res.get("Type") or "")
            out[rid] = {"url": url, "status": status, "type": atype} if url and status.upper() == "ACTIVE" else {"error": "not_ready", "status": status}
        else:
            out[rid] = {"error": "upstream", "status": st}
    return {"assets": out}


# ------------------------------------------------------------------ 上传文件换公网地址（给素材库 CreateAsset 或直接放进 content 用）
_SNIFF = [  # (前缀判断, 扩展名, Content-Type)
    (lambda b: b[:3] == b"\xff\xd8\xff", "jpg", "image/jpeg"),
    (lambda b: b[:8] == b"\x89PNG\r\n\x1a\n", "png", "image/png"),
    (lambda b: b[:4] == b"RIFF" and b[8:12] == b"WEBP", "webp", "image/webp"),
    (lambda b: b[:6] in (b"GIF87a", b"GIF89a"), "gif", "image/gif"),
    (lambda b: b[:2] == b"BM", "bmp", "image/bmp"),
    (lambda b: b[:4] in (b"II*\x00", b"MM\x00*"), "tiff", "image/tiff"),
    (lambda b: b[4:8] == b"ftyp" and b[8:12] in (b"heic", b"heix", b"mif1", b"msf1"), "heic", "image/heic"),
    (lambda b: b[4:8] == b"ftyp" and b[8:11] == b"qt ", "mov", "video/quicktime"),
    (lambda b: b[4:8] == b"ftyp" and b[8:12] in (b"M4A ", b"M4B "), "m4a", "audio/mp4"),
    (lambda b: b[4:8] == b"ftyp", "mp4", "video/mp4"),
    (lambda b: b[:4] == b"\x1aE\xdf\xa3", "webm", "video/webm"),
    (lambda b: b[:4] == b"RIFF" and b[8:12] == b"WAVE", "wav", "audio/wav"),
    (lambda b: b[:3] == b"ID3" or b[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"), "mp3", "audio/mpeg"),
    (lambda b: b[:2] in (b"\xff\xf1", b"\xff\xf9"), "aac", "audio/aac"),
    (lambda b: b[:4] == b"OggS", "ogg", "audio/ogg"),
    (lambda b: b[:4] == b"fLaC", "flac", "audio/flac"),
]
UP_ID_RE = re.compile(r"^[a-f0-9]{32}\.(jpg|png|webp|gif|bmp|tiff|heic|mov|m4a|mp4|webm|wav|mp3|aac|ogg|flac)$")
_up_lock = threading.Lock()


def _sniff(b):
    for f, ext, ct in _SNIFF:
        try:
            if f(b):
                return ext, ct
        except Exception:  # noqa: BLE001
            pass
    return None, None


def _multipart_file(ctype, raw):
    """从 multipart/form-data 里取第一个文件字段，返回 (文件名, 字节)。"""
    from email.parser import BytesParser
    from email import policy
    msg = BytesParser(policy=policy.HTTP).parsebytes(b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + raw)
    for part in msg.iter_parts():
        if part.get_filename() is not None or part.get_param("name", header="content-disposition") in ("file", "File"):
            return part.get_filename() or "", part.get_payload(decode=True) or b""
    return "", b""


def too_large_msg():
    return ("文件超过 %dMB：本站上传 / 转存接口单个文件最大 %dMB。更大的文件（如 150MB 的视频）请放到你自己的公网地址"
            "（对象存储 / CDN，能直接下载、不用登录），然后直接调 CreateAsset 登记 URL" % (UPLOAD_MAX >> 20, UPLOAD_MAX >> 20))


def upload(query, ctype, raw, headers):
    """POST /v1/api/asset/upload：请求体是文件本身、multipart 的 file 字段，或 JSON {"URL": 公网地址}（服务端下载转存）。
    可选 GroupId / AssetType / Name（URL 查询串或 JSON 里）顺手登记成素材。"""
    act = "Upload"
    uid = token_user(headers)
    if uid is None:
        return _asset_auth_fail(act)
    q = {k: (v[0] if isinstance(v, list) else v) for k, v in (query or {}).items()}
    if (ctype or "").lower().startswith("application/json"):     # 按链接转存：{"URL": "https://…", "GroupId": …}
        try:
            jb = json.loads(raw or b"{}")
        except ValueError:
            return _fail(400, act, "InvalidParameter", "JSON 格式不对")
        if not isinstance(jb, dict) or not isinstance(jb.get("URL"), str) or not jb["URL"].strip():
            return _fail(400, act, "MissingParameter.URL", "按链接转存时请求体写 {\"URL\": \"https://…\"}")
        for k in ("GroupId", "AssetType", "Name", "AssetProvider"):
            if jb.get(k) and not q.get(k):
                q[k] = str(jb[k])
        if q.get("GroupId") and not _owned("group", q.get("GroupId"), uid):
            print("asset group denied rid=%s uid=%s group=%s action=Upload" % (request_id(), uid, q.get("GroupId")), flush=True)
            return _fail(404, "CreateAsset", "NotFound", "素材组不存在或不属于当前账号（GroupId 须为当前账号通过 CreateAssetGroup 创建的素材组；不同账号 / 令牌之间素材库按账号隔离）")
        raw, fname, err = fetch_url(jb["URL"].strip())
        if raw is None:
            return _fail(400, act, "FetchFailed", err)
        q.setdefault("Name", fname)
    name = str(q.get("Name") or "")[:120]
    if (ctype or "").lower().startswith("multipart/form-data"):
        try:
            fname, raw = _multipart_file(ctype, raw)
        except Exception:  # noqa: BLE001
            return _fail(400, act, "InvalidParameter", "multipart 解析失败，文件字段名请用 file")
        name = name or fname[:120]
    if not raw:
        return _fail(400, act, "MissingParameter.File", "请求体为空：直接把文件作为请求体，或用 multipart 的 file 字段")
    if len(raw) > UPLOAD_MAX:
        return _fail(413, act, "FileTooLarge", too_large_msg())
    if q.get("GroupId") and not _owned("group", q.get("GroupId"), uid):
        print("asset group denied rid=%s uid=%s group=%s action=Upload" % (request_id(), uid, q.get("GroupId")), flush=True)
        return _fail(404, "CreateAsset", "NotFound", "素材组不存在或不属于当前账号（GroupId 须为当前账号通过 CreateAssetGroup 创建的素材组；不同账号 / 令牌之间素材库按账号隔离）")
    ext, ct = _sniff(raw[:64])
    if not ext:
        return _fail(400, act, "UnsupportedFileType", "只支持图片（jpg/png/webp/gif/bmp/tiff/heic）、视频（mp4/mov/webm）、音频（mp3/wav/m4a/aac/ogg/flac）")
    if ct == "video/mp4" and (str(q.get("AssetType") or "").lower() == "audio"
                              or name.lower().endswith((".m4a", ".m4b"))):
        ext, ct = "m4a", "audio/mp4"          # isom/mp42 brand 的 m4a 会被嗅成 mp4 容器
    atype = q.get("AssetType") or {"image": "Image", "video": "Video", "audio": "Audio"}[ct.split("/")[0]]
    warnings = []
    if atype.lower() == "audio" and len(raw) > AUDIO_ASSET_MAX:
        if q.get("GroupId"):          # 要登记成素材：上游一定拒，直接说清楚，不存文件
            return _fail(400, act, "InvalidParameter.FileSize", _audio_too_big(len(raw)))
        warnings.append(_audio_too_big(len(raw)).replace("登记会被拒", "这个地址拿去登记素材（CreateAsset）会被拒"))
    now = int(time.time())
    day = now - 86400
    with _up_lock:
        st = X._rows("SELECT count(*) AS n, coalesce(sum(bytes), 0) AS b FROM uploads WHERE user_id = ? AND created_at > ?", (uid, day))[0]
        if st["n"] >= UPLOAD_USER_DAY_FILES or st["b"] + len(raw) > UPLOAD_USER_DAY_BYTES:
            return _fail(429, act, "QuotaExceeded", "24 小时内上传数量或大小已达上限（%d 个 / %dGB）" % (UPLOAD_USER_DAY_FILES, UPLOAD_USER_DAY_BYTES >> 30))
        fid = _save_file(raw, ext, ct, uid, name, now)
        if not fid:
            return _fail(503, act, "StorageFull", "上传空间暂时不足，请稍后重试")
    url = "%s/files/%s" % (_public_base(headers), fid)
    res = {"URL": url, "Bytes": len(raw), "ContentType": ct, "ExpiresAt": now + UPLOAD_TTL}
    gid = q.get("GroupId")
    if gid:                                              # 顺手登记成素材
        reg = {"GroupId": gid, "AssetType": atype, "URL": url, "Name": name or fid}
        if _provider(q.get("AssetProvider")):
            reg["AssetProvider"] = _provider(q.get("AssetProvider"))
        code, d, _ = asset_api({"Action": "CreateAsset", "Version": VERSION}, reg, headers)
        if code != 200:
            d.setdefault("Result", {}).update(res, Registered=False)
            return code, d, "private"
        res["AssetId"] = _result(d).get("Id") or _result(d).get("AssetId")
        res["GroupId"] = gid
        res["Registered"] = True
        res["AssetStatus"] = _wait_active(res["AssetId"], headers)   # 一般几秒 ACTIVE；没等到就是 PROCESSING，之后用 GetAsset 查
    else:
        res["Registered"] = False
        res["Hint"] = ("只换了公网地址，没有登记成素材（请求没带 GroupId）。可以直接把这个 URL 填进生成请求的 content"
                       "（URL 直传，不经过素材库，没有素材并发限制）；需要长期复用时再带 GroupId 重新上传，"
                       "或拿这个 URL 调 CreateAsset 登记成素材")
    if warnings:
        res["Warnings"] = warnings
    return 200, {"ResponseMetadata": _meta(act), "Result": res}, "private"


def _public_base(headers):
    host = re.sub(r"[^A-Za-z0-9.:\-]", "", (headers or {}).get("Host") or "")
    return PUBLIC_BASE or ("%s://%s" % ("http" if (headers or {}).get("X-Forwarded-Proto") == "http" else "https", host) if host else "")


def _save_file(raw, ext, ct, uid, name, now):
    """存进上传目录并登记（调用方持 _up_lock）；空间腾不出来返回 None。"""
    if not _make_room(len(raw)):
        return None
    fid = uuid.uuid4().hex + "." + ext
    sub = os.path.join(UPLOAD_DIR, time.strftime("%Y%m%d", time.gmtime(now)))
    os.makedirs(sub, exist_ok=True)
    tmp = os.path.join(sub, fid + ".part")
    with open(tmp, "wb") as f:
        f.write(raw)
    os.replace(tmp, os.path.join(sub, fid))
    X._exec("INSERT INTO uploads (id, user_id, ext, ctype, bytes, name, created_at, expires_at) VALUES (?,?,?,?,?,?,?,?)",
            (fid, uid, ext, ct, len(raw), name, now, now + UPLOAD_TTL))
    return fid


def store_blob(raw, uid, base, name="inline"):
    """把请求里的 base64 素材存成本站 72 小时有效的公网地址。返回 (url, 错误说明)。不计入用户的上传配额。"""
    if not base:
        return None, "未配置站点公网地址（ASSET_PUBLIC_BASE）"
    if not raw:
        return None, "素材为空"
    if len(raw) > UPLOAD_MAX:
        return None, "单个素材 %.1fMB，超过 %dMB" % (len(raw) / 1e6, UPLOAD_MAX >> 20)
    ext, ct = _sniff(raw[:64])
    if not ext:
        return None, "不是可识别的图片 / 视频 / 音频"
    with _up_lock:
        fid = _save_file(raw, ext, ct, uid, name, int(time.time()))
    if not fid:
        return None, "存储空间暂时不足"
    return "%s/files/%s" % (base, fid), None


def internal_blob(raw, headers):
    """POST /internal/blob（闸门的上游转接用，容器网络内）：请求体是素材字节，回 {"url": …}。"""
    url, err = store_blob(raw, 0, PUBLIC_BASE, "inline-v1")
    if err:
        return 400, {"error": err}
    print("asset inline stored bytes=%d via=upshim" % len(raw), flush=True)
    return 200, {"url": url}


# ------------------------------------------------------------------ 图片生成结果暂存（2026-12-17，闸门调用，容器网络内）
# /v1/images/generations 是同步接口，原来不保存结果：客户用 response_format=b64_json 时响应 4–10MB，
# 慢网络下客户端超时/断连就只能重新生成（客户 2543669366@qq.com 2026-12-17 的 2 张图）。
# 闸门（gate/imgres.go）读完响应体后把结果地址记到这里：b64_json 的字节已先存成 /files/<id>（72 小时自动清理），
# url 格式则记上游地址；客户用自己的 Key 调 GET /v1/images/generations/{请求 ID} 取回（闸门校验归属）。
IMG_RESULT_TTL = int(os.environ.get("IMAGE_RESULT_TTL", str(72 * 3600)))
IMG_RESULT_RID_RE = re.compile(r"^[A-Za-z0-9_-]{8,80}$")


def image_result_save(body):
    """POST /internal/image-result：保存一次成功图片请求的结果索引。返回 (状态码, JSON 对象)。"""
    rid = body.get("request_id")
    if not isinstance(rid, str) or not IMG_RESULT_RID_RE.match(rid):
        return 400, {"error": "request_id 不合法"}
    try:
        uid = int(body.get("user_id") or 0)
    except (TypeError, ValueError):
        uid = 0
    if uid <= 0:
        return 400, {"error": "user_id 不合法"}
    raw_items = body.get("items")
    if not isinstance(raw_items, list) or not raw_items or len(raw_items) > 16:
        return 400, {"error": "items 不合法"}
    items = []
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        u = it.get("url")
        if not isinstance(u, str) or not re.match(r"^https?://", u) or len(u) > 4096:
            continue
        row = {"url": u}
        for k in ("size", "output_format"):
            v = it.get(k)
            if isinstance(v, str) and v:
                row[k] = v[:32]
        try:
            b = int(it.get("bytes") or 0)
        except (TypeError, ValueError):
            b = 0
        if b > 0:
            row["bytes"] = b
        items.append(row)
    if not items:
        return 400, {"error": "没有可保存的图片结果"}
    try:
        created = int(body.get("created") or 0)
    except (TypeError, ValueError):
        created = 0
    now = int(time.time())
    expires = now + IMG_RESULT_TTL
    model = str(body.get("model") or "")[:100]
    items_json = json.dumps(items, ensure_ascii=False)
    # 别名 = 这次请求对外可见的其它请求 ID（上游透传的 X-Request-Id、nginx 的请求 ID），也能拿来取回
    ids = [rid]
    raw_aliases = body.get("aliases")
    if isinstance(raw_aliases, list):
        for a in raw_aliases[:4]:
            if isinstance(a, str) and IMG_RESULT_RID_RE.match(a) and a not in ids:
                ids.append(a)
    for rid_one in ids:
        X._exec("INSERT INTO image_results (request_id, user_id, model, created, stored_at, expires_at, items) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(request_id) DO UPDATE SET user_id=excluded.user_id, "
                "model=excluded.model, created=excluded.created, stored_at=excluded.stored_at, "
                "expires_at=excluded.expires_at, items=excluded.items",
                (rid_one, uid, model, created, now, expires, items_json))
    return 200, {"ok": True, "expires_at": expires, "items": len(items), "ids": len(ids)}


def image_result_get(rid):
    """GET /internal/image-result?rid=…：取一条暂存结果（过期视同不存在）。返回 (状态码, JSON 对象)。"""
    if not isinstance(rid, str) or not IMG_RESULT_RID_RE.match(rid):
        return 400, {"error": "request_id 不合法"}
    rows = X._rows("SELECT request_id, user_id, model, created, stored_at, expires_at, items FROM image_results WHERE request_id = ?", (rid,))
    if not rows or (rows[0].get("expires_at") or 0) <= int(time.time()):
        return 404, {"error": "not_found"}
    r = rows[0]
    try:
        items = json.loads(r.get("items") or "[]")
    except Exception:  # noqa: BLE001
        items = []
    return 200, {"request_id": r["request_id"], "user_id": r["user_id"], "model": r.get("model") or "",
                 "created": r.get("created") or 0, "stored_at": r.get("stored_at") or 0,
                 "expires_at": r.get("expires_at") or 0, "items": items}


def _data_uri(s):
    """data:<mime>;base64,<数据> → 字节；不是 base64 data URI 返回 None。"""
    if not isinstance(s, str) or not s.startswith("data:"):
        return None
    head, sep, payload = s.partition(",")
    if not sep or not head.lower().endswith(";base64"):
        return None
    try:
        import base64
        payload = re.sub(r"\s+", "", payload)
        return base64.b64decode(payload + "=" * (-len(payload) % 4), validate=True)
    except Exception:  # noqa: BLE001
        return None


def offload_inline(content, uid, base, limit=INLINE_MAX):
    """content 序列化后超过 limit 时，从大到小把 data: 素材换成本站地址，直到不超过。返回 (换了几个, 错误说明)。原地修改 content。"""
    size = len(json.dumps(content, ensure_ascii=False).encode())
    if size <= limit:
        return 0, None
    refs = []
    for i, it in enumerate(content):
        if not isinstance(it, dict):
            continue
        for k in ("image_url", "video_url", "audio_url"):
            obj = it.get(k)
            u = obj.get("url") if isinstance(obj, dict) else None
            if isinstance(u, str) and u.startswith("data:") and len(u) >= INLINE_MIN_ITEM:
                refs.append((len(u), i, k))
    n = 0
    for ln, i, k in sorted(refs, reverse=True):
        if size <= limit:
            break
        raw = _data_uri(content[i][k]["url"])
        if raw is None:
            return n, "content[%d].%s.url 不是合法的 base64 data URI" % (i, k)
        url, err = store_blob(raw, uid, base)
        if err:
            return n, "content[%d].%s 转存失败：%s" % (i, k, err)
        content[i][k]["url"] = url
        size -= ln - len(url)
        n += 1
    return n, None


def _wait_active(aid, headers, budget=8):
    """登记后等一会儿素材状态（ACTIVE / FAILED），最多 budget 秒；查不到返回 PROCESSING。"""
    deadline = time.time() + budget
    st = "PROCESSING"
    slot = _slot_of("asset", aid)
    while time.time() < deadline:
        time.sleep(2)
        code, d = _upstream_any("GetAsset", _with_provider({"Id": aid}, _provider_of("asset", aid) or _provider_of("group", _group_of_asset(aid))), "asset", aid, slot=slot)
        st = _result(d).get("Status") or st if code == 200 else st
        if st != "PROCESSING":
            break
    return st


def _upload_path(row):
    return os.path.join(UPLOAD_DIR, time.strftime("%Y%m%d", time.gmtime(row["created_at"])), row["id"])


def _drop_upload(row):
    """删掉一个上传文件（用户已授权：过期文件、空间不足时最旧的文件可以删）。"""
    try:
        os.remove(_upload_path(row))
    except FileNotFoundError:
        pass
    X._exec("DELETE FROM uploads WHERE id = ?", (row["id"],))


def cleanup_uploads():
    n = 0
    for row in X._rows("SELECT id, created_at FROM uploads WHERE expires_at < ? LIMIT 5000", (int(time.time()),)):
        _drop_upload(row)
        n += 1
    return n


def _cleanup_loop():
    time.sleep(60)
    while True:
        try:
            n = cleanup_uploads()
            if n:
                print("asset: 清理过期上传文件 %d 个" % n, flush=True)
        except Exception as e:  # noqa: BLE001
            print("asset: 清理过期上传失败 %r" % e, flush=True)
        time.sleep(1800)


def _make_room(need):
    """总量超上限或磁盘剩余不足时，从最旧的（1 小时以前的）开始删，直到放得下。放不下返回 False。"""
    cleanup_uploads()
    now = int(time.time())
    total = X._rows("SELECT coalesce(sum(bytes), 0) AS b FROM uploads")[0]["b"]
    free = shutil.disk_usage(UPLOAD_DIR).free
    if total + need <= UPLOAD_LIVE_BYTES and free - need >= UPLOAD_MIN_FREE:
        return True
    for row in X._rows("SELECT id, created_at, bytes FROM uploads WHERE created_at < ? ORDER BY created_at LIMIT 2000", (now - UPLOAD_KEEP_MIN,)):
        _drop_upload(row)
        total -= row["bytes"]
        free += row["bytes"]
        if total + need <= UPLOAD_LIVE_BYTES and free - need >= UPLOAD_MIN_FREE:
            return True
    return False


# 按链接转存：服务端去下载客户给的公网地址。只连公网 IP（解析一次、按 IP 连接，防 DNS 重绑定打内网），最多跟 3 次跳转
class _PinHTTP(http.client.HTTPConnection):
    def __init__(self, host, port, ip, timeout):
        super().__init__(host, port, timeout=timeout)
        self._ip = ip

    def connect(self):
        self.sock = socket.create_connection((self._ip, self.port), self.timeout)


class _PinHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, port, ip, timeout):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self._ip = ip

    def connect(self):
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _public_ip(host, port):
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError):
        return None, "域名解析失败"
    ips = [ipaddress.ip_address(i[4][0]) for i in infos]
    if not ips or any(not ip.is_global for ip in ips):
        return None, "只能转存公网地址"
    v4 = [ip for ip in ips if ip.version == 4]
    return str((v4 or ips)[0]), ""


def fetch_url(url):
    """返回 (字节, 文件名, 错误信息)。"""
    from urllib.parse import urljoin, urlsplit, unquote
    deadline = time.time() + FETCH_TIMEOUT
    for _ in range(4):
        u = urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
            return None, "", "URL 只支持 http / https 公网地址"
        try:
            port = u.port or (443 if u.scheme == "https" else 80)
        except ValueError:
            return None, "", "URL 端口不合法"
        ip, err = _public_ip(u.hostname, port)
        if not ip:
            return None, "", err
        cls = _PinHTTPS if u.scheme == "https" else _PinHTTP
        conn = cls(u.hostname, port, ip, timeout=30)
        try:
            conn.request("GET", _safe_target(u),
                         headers={"User-Agent": "Mozilla/5.0 (asset-fetch)", "Accept": "*/*"})
            r = conn.getresponse()
            if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
                url = urljoin(url, r.getheader("Location"))
                conn.close()
                continue
            if r.status != 200:
                return None, "", "下载失败：对方返回 HTTP %d" % r.status
            cl = r.getheader("Content-Length")
            if cl and cl.isdigit() and int(cl) > UPLOAD_MAX:
                return None, "", too_large_msg()
            buf = bytearray()
            while True:
                if time.time() > deadline:
                    return None, "", "下载超时（%d 秒）" % FETCH_TIMEOUT
                chunk = r.read(256 << 10)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > UPLOAD_MAX:
                    return None, "", too_large_msg()
            return bytes(buf), unquote(os.path.basename(u.path or ""))[:120], ""
        except (OSError, http.client.HTTPException, ssl.SSLError, ValueError, UnicodeError) as e:
            return None, "", "下载失败：%s" % type(e).__name__
        finally:
            conn.close()
    return None, "", "跳转次数过多"


def head_url(url, budget=12):
    """对公网地址查文件大小与 Content-Type：先 HEAD；HEAD 不可用（403/405/501、GET-only 预签名链接、无长度等）
    再用 GET Range: bytes=0-0 从 Content-Range 取总大小。返回 (字节数或 0, Content-Type)；查不到返回 None。
    同 fetch_url：只连公网 IP、最多跟 3 次跳转；整次最多 budget 秒（放后台线程，超时不等）。"""
    box = []
    t = threading.Thread(target=lambda: box.append(_head_url(url)), daemon=True)
    t.start()
    t.join(budget)
    return box[0] if box else None


def _head_url(url):
    from urllib.parse import urljoin, urlsplit
    cur = url
    for _ in range(4):
        u = urlsplit(cur)
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
            return None
        try:
            port = u.port or (443 if u.scheme == "https" else 80)
        except ValueError:
            return None
        ip, _err = _public_ip(u.hostname, port)
        if not ip:
            return None
        cls = _PinHTTPS if u.scheme == "https" else _PinHTTP
        conn = cls(u.hostname, port, ip, timeout=6)
        try:
            target = _safe_target(u)
            conn.request("HEAD", target, headers={"User-Agent": "Mozilla/5.0 (asset-fetch)"})
            r = conn.getresponse()
            if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
                cur = urljoin(cur, r.getheader("Location"))
                continue
            ctype = (r.getheader("Content-Type") or "").split(";")[0].strip().lower()
            if r.status == 200:
                cl = r.getheader("Content-Length") or ""
                if cl.isdigit() and int(cl) > 0:
                    return int(cl), ctype
            # HEAD 不可用或没给长度 → GET Range 0-0，从 Content-Range 的 /总长度 读（GET-only 预签名链接也能查）
            if r.status in (200, 400, 403, 405, 416, 501) or r.status >= 500:
                conn.close()
                conn = cls(u.hostname, port, ip, timeout=6)
                conn.request("GET", target, headers={"User-Agent": "Mozilla/5.0 (asset-fetch)",
                                                     "Range": "bytes=0-0", "Accept": "*/*"})
                r2 = conn.getresponse()
                if r2.status in (301, 302, 303, 307, 308) and r2.getheader("Location"):
                    cur = urljoin(cur, r2.getheader("Location"))
                    continue
                ct2 = (r2.getheader("Content-Type") or "").split(";")[0].strip().lower() or ctype
                m = re.match(r"bytes\s+\d+-\d+/(\d+)", r2.getheader("Content-Range") or "")
                if m:
                    return int(m.group(1)), ct2
                if r2.status == 200:
                    cl2 = r2.getheader("Content-Length") or ""
                    if cl2.isdigit():
                        return int(cl2), ct2
                return None
            return None
        except (OSError, http.client.HTTPException, ssl.SSLError, ValueError, UnicodeError):
            return None
        finally:
            conn.close()
    return None


def file_info(fid):
    """公网下载用：返回 (磁盘路径, Content-Type, 字节数)；不存在或过期返回 None。"""
    if not UP_ID_RE.match(fid or ""):
        return None
    r = X._rows("SELECT id, ctype, bytes, created_at, expires_at FROM uploads WHERE id = ?", (fid,))
    if not r or r[0]["expires_at"] < time.time():
        return None
    path = _upload_path(r[0])
    return (path, r[0]["ctype"], r[0]["bytes"]) if os.path.isfile(path) else None


def handle(method, path, query, body, headers):
    q = {k: (v[0] if isinstance(v, list) else v) for k, v in (query or {}).items()}
    if path == "/public/asset":
        if method != "POST":
            return _fail(405, q.get("Action") or "Unknown", "MethodNotAllowed", "请用 POST")
        r = asset_api(q, body, headers)
        # 2026-12-10：排障用访问日志（只记 action / 资源 ID / 状态码 / 响应字节，不记请求正文）
        try:
            act = str(q.get("Action") or q.get("action") or "?")
            code = r[0] if isinstance(r, tuple) else "-"
            eid = ""
            if isinstance(body, dict):
                for k in ("Id", "GroupId", "BytedToken"):
                    if body.get(k):
                        eid = " %s=%s" % (k, str(body.get(k))[:80])
                        break
            size = len(json.dumps(r[1], ensure_ascii=False).encode()) if isinstance(r, tuple) else 0
            err = ((r[1].get("ResponseMetadata") or {}).get("Error") or {}).get("Code") if isinstance(r, tuple) and isinstance(r[1], dict) else ""
            print("asset req rid=%s action=%s status=%s bytes=%d%s%s" % (request_id(), act, code, size, eid, (" code=" + err) if err else ""), flush=True)
        except Exception:  # noqa: BLE001
            pass
        return r
    if path == "/public/vtask":
        if method == "POST":
            return vtask_create(body or {}, headers)
        return vtask_list(query, headers)
    if path.startswith("/public/vtask/"):
        tid = path[len("/public/vtask/"):]
        if method == "GET":
            return vtask_get(tid, headers)
        if method == "DELETE":
            return vtask_delete(tid, headers)
    return None
