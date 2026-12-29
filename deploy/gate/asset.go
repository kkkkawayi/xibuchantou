package main

// 素材归属检查（2026-11-18；2026-11-21 多上游 key）：素材库（/v1/api/asset）由 monitor 透传上游。
// 素材在火山侧按上游 key 隔离；monitor 的 asset_owner 只解决客户间隔离，不能解决 key 间隔离。
// 多 key 后闸门把 asset://ID 换成 monitor 用持素材 key 取到的签名 URL（/internal/asset-urls），
// 任意渠道 key 都能直接下载，不再报 asset owned by another API key。视频请求体里出现 asset://素材ID 时，闸门先问 monitor 这些素材是不是本人的，
// 不是就直接拒绝，避免拿别人登记的素材生成视频。只检查 /v1/video* 的 POST；查不到归属（monitor 不通、
// 账务库不通）一律拒绝带 asset:// 的请求（其他请求不受影响）。
//
// 为了在转发前看到整个请求体，这类请求要整块读进内存。用一个全局字节预算兜住内存：
// 同时缓冲的请求体合计不超过 assetBudget，超了直接 429 让客户稍后重试。

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"log"
	"net/http"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"
	"unicode/utf8"
)

var assetRef = regexp.MustCompile(`asset://([A-Za-z0-9._:\-]{1,160})`)

const (
	assetMaxBody = 64 << 20  // 与 nginx /v1/ 的 client_max_body_size 一致
	assetBudget  = 128 << 20 // 同时缓冲的视频请求体合计上限
)

type byteBudget struct {
	mu   sync.Mutex
	used int64
}

func (b *byteBudget) take(n int64) bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.used+n > assetBudget {
		return false
	}
	b.used += n
	return true
}

func (b *byteBudget) give(n int64) {
	b.mu.Lock()
	b.used -= n
	b.mu.Unlock()
}

var videoBodies byteBudget

func assetError(w http.ResponseWriter, r *http.Request, status int, code, msg string) {
	writeAPIError(w, r, status, code, "", msg, nil)
}

// assetRefs 返回请求体里引用的素材 ID（去重，保持出现顺序）。
// 除了原始字节，还按 JSON 转义解开后再找：写成 \u0061sset:// 或 asset:\/\/ 的、藏在字符串形式 metadata 里（两层转义）的，
// 宿主都会解开后发给上游，这里不解开就会漏查（所有客户共用一个上游账号，漏查 = 能用别人的素材）。
// 逐字节流式解开，不另外分配和请求体一样大的内存。
func assetRefs(body []byte) []string {
	seen := map[string]bool{}
	var out []string
	add := func(id string) {
		if !seen[id] {
			seen[id] = true
			out = append(out, id)
		}
	}
	if bytes.Contains(body, []byte("asset://")) {
		for _, m := range assetRef.FindAllSubmatch(body, -1) {
			add(string(m[1]))
		}
	}
	if bytes.IndexByte(body, '\\') >= 0 {
		m := &assetMatcher{out: add}
		inner := &unescaper{next: m.put}
		outer := &unescaper{next: inner.put}
		for _, c := range body {
			outer.put(c)
		}
		m.put(0) // 收尾：结束最后一个素材 ID
	}
	return out
}

// unescaper 把 JSON 字符串转义（\uXXXX、\/、\\、\" 等）解开，逐字节交给 next。只用于查找，不追求完全还原（\n 等变成空格）。
type unescaper struct {
	next func(byte)
	st   int
	v    rune
	n    int
}

func (u *unescaper) put(c byte) {
	switch u.st {
	case 0:
		if c == '\\' {
			u.st = 1
			return
		}
		u.next(c)
	case 1:
		u.st = 0
		switch c {
		case 'u':
			u.st, u.v, u.n = 2, 0, 0
		case 'n', 't', 'r', 'b', 'f':
			u.next(' ')
		default:
			u.next(c)
		}
	case 2:
		d := rune(-1)
		switch {
		case c >= '0' && c <= '9':
			d = rune(c - '0')
		case c >= 'a' && c <= 'f':
			d = rune(c-'a') + 10
		case c >= 'A' && c <= 'F':
			d = rune(c-'A') + 10
		}
		if d < 0 {
			u.st = 0
			u.next(c)
			return
		}
		u.v, u.n = u.v<<4|d, u.n+1
		if u.n == 4 {
			u.st = 0
			var buf [4]byte
			for _, b := range buf[:utf8.EncodeRune(buf[:], u.v)] {
				u.next(b)
			}
		}
	}
}

// assetMatcher 在字节流里找 asset://素材ID（规则同 assetRef）。
type assetMatcher struct {
	last [8]byte
	inID bool
	id   []byte
	out  func(string)
}

func isAssetIDChar(c byte) bool {
	return c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '.' || c == '_' || c == ':' || c == '-'
}

func (m *assetMatcher) put(c byte) {
	if m.inID {
		if isAssetIDChar(c) && len(m.id) < 160 {
			m.id = append(m.id, c)
			return
		}
		if len(m.id) > 0 {
			m.out(string(m.id))
		}
		m.inID, m.id = false, m.id[:0]
	}
	copy(m.last[:], m.last[1:])
	m.last[7] = c
	if string(m.last[:]) == "asset://" {
		m.inID = true
	}
}

var assetClient = &http.Client{Timeout: 5 * time.Second}
var assetURLClient = &http.Client{Timeout: 20 * time.Second}

// assetOwned 问 monitor：这些素材是否都属于 uid。返回 (全部属于, 第一个不属于的 ID, 查询是否成功)。
func assetOwned(ctx context.Context, base string, uid int64, ids []string) (bool, string, bool) {
	q := url.Values{"uid": {strconv.FormatInt(uid, 10)}, "ids": {strings.Join(ids, ",")}}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, base+"?"+q.Encode(), nil)
	if err != nil {
		return false, "", false
	}
	resp, err := assetClient.Do(req)
	if err != nil {
		return false, "", false
	}
	defer resp.Body.Close()
	var d struct {
		OK      bool     `json:"ok"`
		Missing []string `json:"missing"`
	}
	if resp.StatusCode != http.StatusOK || json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&d) != nil {
		return false, "", false
	}
	if d.OK {
		return true, "", true
	}
	miss := ""
	if len(d.Missing) > 0 {
		miss = d.Missing[0]
	}
	return false, miss, true
}

// assetURLs 问 monitor：这些素材是否都属于 uid，并返回上游当前签发的 URL。
// 返回 (id→url, 查询是否成功, 第一个不可用的 id)。查询失败时 ok=false；素材未 ACTIVE/查不到时 ok=true、bad=id。
func assetURLs(ctx context.Context, base string, uid int64, ids []string) (map[string]string, bool, string) {
	q := url.Values{"uid": {strconv.FormatInt(uid, 10)}, "ids": {strings.Join(ids, ",")}}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, base+"?"+q.Encode(), nil)
	if err != nil {
		return nil, false, ""
	}
	resp, err := assetURLClient.Do(req)
	if err != nil {
		return nil, false, ""
	}
	defer resp.Body.Close()
	var d struct {
		Assets map[string]struct {
			URL    string `json:"url"`
			Status string `json:"status"`
			Error  string `json:"error"`
		} `json:"assets"`
	}
	if resp.StatusCode != http.StatusOK || json.NewDecoder(io.LimitReader(resp.Body, 2<<20)).Decode(&d) != nil {
		return nil, false, ""
	}
	out := make(map[string]string, len(ids))
	for _, id := range ids {
		a, has := d.Assets[id]
		if !has || a.Error != "" || !strings.EqualFold(a.Status, "ACTIVE") || a.URL == "" {
			return nil, true, id
		}
		out[id] = a.URL
	}
	return out, true, ""
}

// checkAssets 处理 /v1/video* 的 POST：缓冲请求体、检查 asset:// 归属。返回 false 表示已经回了错误，调用方直接结束。
// 返回 true 时 r.Body 已换成缓冲后的内容，release 必须在请求结束后调用；est > 0 时是这次请求的余额占用下限（样片转成片）。
func (g *gate) checkAssets(w http.ResponseWriter, r *http.Request, key string) (ok bool, release func(), est float64) {
	release = func() {}
	need := r.ContentLength
	if need < 0 || need > assetMaxBody {
		need = assetMaxBody
	}
	if !videoBodies.take(need) {
		reject(w, r, "视频请求过多，请稍后重试。")
		return false, release, 0
	}
	release = func() { videoBodies.give(need) }
	body, err := io.ReadAll(io.LimitReader(r.Body, assetMaxBody+1))
	if err != nil {
		release()
		assetError(w, r, http.StatusBadRequest, "invalid_body", "读取请求体失败")
		return false, func() {}, 0
	}
	if int64(len(body)) > assetMaxBody {
		release()
		assetError(w, r, http.StatusRequestEntityTooLarge, "body_too_large", "请求体超过 64MB")
		return false, func() {}, 0
	}
	// 按 token 计费的 Seedance：multipart 表单先换成 JSON，再把参数挪到豆包插件会转发的位置、校验分辨率（见 videoparams.go）
	if strings.HasPrefix(strings.ToLower(r.Header.Get("Content-Type")), "multipart/form-data") &&
		(r.URL.Path == "/v1/videos" || r.URL.Path == "/v1/video/generations") {
		if jb, ok := multipartVideoToJSON(r.Header.Get("Content-Type"), body, g.videoModel); ok {
			body = jb
			r.Header.Set("Content-Type", "application/json")
			log.Printf("video multipart converted to json path=%s", r.URL.Path)
		}
	}
	nb, changed, perr := normalizeVideoBody(r.URL.Path, body, g.videoModel)
	if perr != nil {
		release()
		log.Printf("video params rejected path=%s param=%s", r.URL.Path, perr.Param)
		writeAPIError(w, r, perr.Status, perr.Code, perr.Param, perr.Message, map[string]any{"allowed": perr.Allowed})
		return false, func() {}, 0
	}
	if changed != nil {
		log.Printf("video params normalized path=%s: %s", r.URL.Path, strings.Join(changed, "; "))
		body = nb
	}
	// 样片转成片（见 draft.go）：客户自己写的 relay_draft_task 直接拒；draft_task 先查样片归属与状态，再改写成能穿过宿主的形式
	if bytes.Contains(body, []byte(draftMarker)) {
		release()
		writeAPIError(w, r, http.StatusBadRequest, "InvalidParameter", "content", "content 里有不支持的类型 "+draftMarker, nil)
		return false, func() {}, 0
	}
	if r.URL.Path == "/v1/video/generations" {
		if model, id, isFinal := draftFinalRequest(body); isFinal {
			db, dest, derr := g.prepareDraftFinal(r, key, body, model, id)
			if derr != nil {
				release()
				log.Printf("draft final rejected param=%s code=%s", derr.Param, derr.Code)
				writeAPIError(w, r, derr.Status, derr.Code, derr.Param, derr.Message, nil)
				return false, func() {}, 0
			}
			body, est = db, dest
		}
	}
	setPromptContext(r, body) // 记下 prompt，供错误响应补合规改写建议（见 compliance.go）
	r.Body = io.NopCloser(bytes.NewReader(body))
	r.ContentLength = int64(len(body))
	r.Header.Set("Content-Length", strconv.Itoa(len(body)))
	ids := assetRefs(body)
	if len(ids) == 0 {
		return true, release, est
	}
	if len(ids) > 50 {
		release()
		assetError(w, r, http.StatusBadRequest, "too_many_assets", "一次请求最多引用 50 个素材")
		return false, func() {}, 0
	}
	info, found := g.lookup(r.Context(), key)
	if !found {
		release()
		if g.dbDown.Load() {
			assetError(w, r, http.StatusServiceUnavailable, "asset_check_unavailable", "暂时无法确认素材归属，请稍后重试")
		} else {
			assetError(w, r, http.StatusUnauthorized, "invalid_token", "令牌无效或已禁用")
		}
		return false, func() {}, 0
	}
	all, miss, queried := assetOwned(r.Context(), g.assetCheckURL, info.userID, ids)
	if !queried {
		release()
		assetError(w, r, http.StatusServiceUnavailable, "asset_check_unavailable", "暂时无法确认素材归属，请稍后重试")
		return false, func() {}, 0
	}
	if !all {
		release()
		writeAPIError(w, r, http.StatusNotFound, "asset_not_found", "content", "素材 asset://"+miss+" 不存在或不属于当前账号", nil)
		return false, func() {}, 0
	}
	// 所有客户共用一个上游素材账号，但多上游 key 后素材归属按 key 隔离：把 asset://ID 换成
	// 上游当前签发的公网 URL，任意 key 的渠道都能直接下载，不再报 asset owned by another API key。
	urls, queried, bad := assetURLs(r.Context(), g.assetURLsURL, info.userID, ids)
	if !queried {
		release()
		assetError(w, r, http.StatusServiceUnavailable, "asset_check_unavailable", "暂时无法确认素材归属，请稍后重试")
		return false, func() {}, 0
	}
	if bad != "" {
		release()
		writeAPIError(w, r, http.StatusConflict, "asset_not_ready", "content", "素材 asset://"+bad+" 还未就绪（不是 ACTIVE），请稍后重试", nil)
		return false, func() {}, 0
	}
	for id, u := range urls {
		body = bytes.ReplaceAll(body, []byte("asset://"+id), []byte(u))
		body = bytes.ReplaceAll(body, []byte(`asset:\/\/`+id), []byte(u)) // JSON 转义写法
	}
	if left := assetRefs(body); len(left) > 0 {
		release()
		writeAPIError(w, r, http.StatusBadRequest, "invalid_asset_ref", "content", "asset:// 请用明文写法，不要用 \\u 转义或字符串化 metadata（素材 "+left[0]+"）", nil)
		return false, func() {}, 0
	}
	setPromptContext(r, body) // 素材 URL 替换后的 body（prompt 里若含 asset:// 也已替换）
	r.Body = io.NopCloser(bytes.NewReader(body))
	r.ContentLength = int64(len(body))
	r.Header.Set("Content-Length", strconv.Itoa(len(body)))
	log.Printf("asset urls rewritten user=%d count=%d", info.userID, len(ids))
	return true, release, est
}
