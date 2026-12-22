package main

// 图片生成结果暂存 / 取回（2026-12-17）。
//
// 背景：/v1/images/generations 是同步接口。客户用 response_format=b64_json 时响应有 4–10MB，
// 慢网络下客户端容易超时/断连；平台原来不保存图片结果，丢了只能重新生成。
//
// 做法：
//   - 闸门在 /v1/images/generations 成功响应的 ModifyResponse 里读一遍响应体（原样放行，不改内容）：
//     b64_json 解码后存 monitor 的 /internal/blob（/files/<id>，72 小时自动清理）；
//     url 格式直接记下上游地址（约 24 小时有效）。
//     以 new-api 请求 ID（X-Oneapi-Request-Id，与控制台使用日志一致）为键，POST 到 monitor 的 /internal/image-result。
//   - 客户可用同一个账号的 API Key 调 GET /v1/images/generations/{请求 ID} 取回下载地址（闸门校验归属）。
//     过载（并发占满）或超长响应时跳过暂存，不影响正常转发。

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"io"
	"log"
	"net/http"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"time"
)

const (
	imageGenPath        = "/v1/images/generations"
	imageResultMaxBody  = 24 << 20 // 单次图片响应最大缓冲（4K 单张 b64 约 8–10MB，3 张 2K 约 10MB）
	imageResultMaxItems = 8
)

var (
	imageResultRidRe = regexp.MustCompile(`^[A-Za-z0-9_-]{8,80}$`)
	imageResultCli   = &http.Client{Timeout: 20 * time.Second}
)

// imageResultRid：GET /v1/images/generations/{request_id} → request_id。
func imageResultRid(r *http.Request) (string, bool) {
	if r == nil || r.Method != http.MethodGet || !strings.HasPrefix(r.URL.Path, imageGenPath+"/") {
		return "", false
	}
	rid := strings.TrimPrefix(r.URL.Path, imageGenPath+"/")
	if !imageResultRidRe.MatchString(rid) {
		return "", false
	}
	return rid, true
}

// imageResultDocData 是响应里单张图需要的字段。
type imageResultDocData struct {
	URL          string `json:"url,omitempty"`
	B64JSON      string `json:"b64_json,omitempty"`
	Size         string `json:"size,omitempty"`
	OutputFormat string `json:"output_format,omitempty"`
}

// imageResultDoc 是 /v1/images/generations 响应里需要的字段（只解析，不改写原响应）。
type imageResultDoc struct {
	Created int64                `json:"created"`
	Model   string               `json:"model"`
	Data    []imageResultDocData `json:"data"`
}

func imageMime(format string) string {
	switch strings.ToLower(strings.TrimSpace(format)) {
	case "png":
		return "image/png"
	case "jpeg", "jpg":
		return "image/jpeg"
	case "webp":
		return "image/webp"
	}
	return ""
}

func decodeImageB64(s string) ([]byte, bool) {
	s = strings.TrimSpace(s)
	if strings.HasPrefix(s, "data:") {
		if i := strings.IndexByte(s, ','); i >= 0 {
			s = s[i+1:]
		}
	}
	if raw, err := base64.StdEncoding.DecodeString(s); err == nil && len(raw) > 0 {
		return raw, true
	}
	if raw, err := base64.RawStdEncoding.DecodeString(strings.TrimRight(s, "=")); err == nil && len(raw) > 0 {
		return raw, true
	}
	return nil, false
}

// storeImageItems 把响应里的每张图变成可下载地址：b64_json 存 /files/，url 原样记下。
func (g *gate) storeImageItems(data []imageResultDocData) []map[string]any {
	out := make([]map[string]any, 0, len(data))
	for _, it := range data {
		if len(out) >= imageResultMaxItems {
			break
		}
		if strings.TrimSpace(it.B64JSON) != "" {
			if g.imgBlob == nil {
				continue
			}
			raw, ok := decodeImageB64(it.B64JSON)
			if !ok {
				log.Printf("image result: bad b64_json (%d chars)", len(it.B64JSON))
				continue
			}
			ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
			u, err := g.imgBlob(ctx, raw, imageMime(it.OutputFormat))
			cancel()
			if err != nil || !strings.HasPrefix(u, "http") {
				log.Printf("image result: blob store failed: %v", err)
				continue
			}
			rec := map[string]any{"url": u, "bytes": len(raw)}
			if it.Size != "" {
				rec["size"] = it.Size
			}
			if it.OutputFormat != "" {
				rec["output_format"] = it.OutputFormat
			}
			out = append(out, rec)
			continue
		}
		if strings.HasPrefix(it.URL, "http://") || strings.HasPrefix(it.URL, "https://") {
			rec := map[string]any{"url": it.URL}
			if it.Size != "" {
				rec["size"] = it.Size
			}
			if it.OutputFormat != "" {
				rec["output_format"] = it.OutputFormat
			}
			out = append(out, rec)
		}
	}
	return out
}

// cacheImageResult 是反向代理的 ModifyResponse 的一部分：暂存图片结果索引，不改响应内容。
// 任何异常都放行（最多不暂存）。
func (g *gate) cacheImageResult(resp *http.Response) {
	if resp == nil || resp.Request == nil || resp.Request.Method != http.MethodPost ||
		resp.Request.URL.Path != imageGenPath || resp.StatusCode != http.StatusOK ||
		resp.Header.Get("Content-Encoding") != "" || !strings.Contains(resp.Header.Get("Content-Type"), "json") {
		return
	}
	rid := strings.TrimSpace(resp.Header.Get("X-Oneapi-Request-Id"))
	if !imageResultRidRe.MatchString(rid) || g.imageResultURL == "" || g.imgSem == nil {
		return
	}
	if resp.ContentLength > imageResultMaxBody {
		return
	}
	select {
	case g.imgSem <- struct{}{}:
		defer func() { <-g.imgSem }()
	default:
		log.Printf("image result: busy, skip rid=%s", rid)
		return
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, imageResultMaxBody+1))
	if err != nil || len(body) > imageResultMaxBody {
		// 读不完 / 太大：读过的部分接回去，原样转发
		resp.Body = struct {
			io.Reader
			io.Closer
		}{io.MultiReader(bytes.NewReader(body), resp.Body), resp.Body}
		return
	}
	resp.Body.Close()
	resp.Body = io.NopCloser(bytes.NewReader(body))
	resp.ContentLength = int64(len(body))
	resp.Header.Set("Content-Length", strconv.Itoa(len(body)))

	var doc imageResultDoc
	if json.Unmarshal(body, &doc) != nil || len(doc.Data) == 0 {
		return
	}
	key := apiKey(resp.Request)
	if key == "" {
		return
	}
	uid := g.imageResultUserID(key)
	if uid <= 0 {
		return
	}
	items := g.storeImageItems(doc.Data)
	if len(items) == 0 {
		return
	}
	payload, err := json.Marshal(map[string]any{
		"request_id": rid,
		"user_id":    uid,
		"model":      doc.Model,
		"created":    doc.Created,
		"items":      items,
		"aliases":    g.imageResultAliases(resp, rid),
	})
	if err != nil {
		return
	}
	ctx2, cancel2 := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel2()
	req, err := http.NewRequestWithContext(ctx2, http.MethodPost, g.imageResultURL, bytes.NewReader(payload))
	if err != nil {
		return
	}
	req.Header.Set("Content-Type", "application/json")
	r2, err := imageResultCli.Do(req)
	if err != nil {
		log.Printf("image result: save failed rid=%s err=%v", rid, err)
		return
	}
	io.Copy(io.Discard, io.LimitReader(r2.Body, 64<<10))
	r2.Body.Close()
}

// imageResultDocData 是响应里单张图的别名（已在上面定义，此处保留注释位置）。
// imageResultUserID 取这把 Key 所属账户：先看 ServeHTTP 刚查过的缓存（过期的也认，只有 userID），
// 缓存里没有才查库。不因 ModifyResponse 里多查一次库而触发闸门降级。
func (g *gate) imageResultUserID(key string) int64 {
	k := strings.TrimPrefix(key, "sk-")
	if v, hit := g.keys.Load(k); hit {
		if info := v.(keyInfo); info.found && info.userID > 0 {
			return info.userID
		}
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	info, ok := g.lookup(ctx, key)
	if !ok {
		return 0
	}
	return info.userID
}

// imageResultAliases 返回这次请求对外可见的其它请求 ID，允许客户拿它们取回结果：
// 上游透传的 X-Request-Id（如 tsk_…，和 new-api 请求 ID 不同）与 nginx 传给后端的 X-Request-Id。
func (g *gate) imageResultAliases(resp *http.Response, rid string) []string {
	out := make([]string, 0, 2)
	add := func(v string) {
		v = strings.TrimSpace(v)
		if v == "" || v == rid || !imageResultRidRe.MatchString(v) {
			return
		}
		for _, x := range out {
			if x == v {
				return
			}
		}
		out = append(out, v)
	}
	if resp != nil {
		for _, v := range resp.Header.Values("X-Request-Id") {
			add(v)
		}
		if resp.Request != nil {
			add(resp.Request.Header.Get("X-Request-Id"))
		}
	}
	return out
}

// serveImageResult 处理 GET /v1/images/generations/{request_id}：校验 API Key 归属后从 monitor 取回结果，
// 返回与 OpenAI 图片接口同形的 JSON（data[].url 为可下载地址，b64_json 的结果已转存成本站 /files/ 链接）。
func (g *gate) serveImageResult(w http.ResponseWriter, r *http.Request, rid string) {
	key := apiKey(r)
	if key == "" {
		writeAPIError(w, r, http.StatusUnauthorized, "missing_api_key", "", "缺少 API Key：请求头加 Authorization: Bearer sk-你的令牌", nil)
		return
	}
	info, ok := g.lookup(r.Context(), key)
	if !ok {
		writeAPIError(w, r, http.StatusUnauthorized, "invalid_api_key", "", "API Key 无效", nil)
		return
	}
	notFound := func() {
		writeAPIError(w, r, http.StatusNotFound, "image_result_not_found", "",
			"没有找到这个请求的图片结果：请求 ID 不对、已超过 72 小时，或不属于当前账号", nil)
	}
	if g.imageResultURL == "" {
		notFound()
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 5*time.Second)
	defer cancel()
	u := g.imageResultURL + "?rid=" + url.QueryEscape(rid)
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
	if err != nil {
		notFound()
		return
	}
	resp, err := imageResultCli.Do(req)
	if err != nil {
		writeAPIError(w, r, http.StatusServiceUnavailable, "image_result_unavailable", "", "图片结果暂存服务暂时不可用，请稍后重试", nil)
		return
	}
	defer resp.Body.Close()
	if resp.StatusCode == http.StatusNotFound {
		notFound()
		return
	}
	var rec struct {
		RequestID string `json:"request_id"`
		UserID    int64  `json:"user_id"`
		Model     string `json:"model"`
		Created   int64  `json:"created"`
		ExpiresAt int64  `json:"expires_at"`
		Items     []struct {
			URL          string `json:"url"`
			Size         string `json:"size"`
			OutputFormat string `json:"output_format"`
		} `json:"items"`
	}
	if resp.StatusCode != http.StatusOK || json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&rec) != nil ||
		rec.UserID != info.userID {
		notFound()
		return
	}
	data := make([]map[string]any, 0, len(rec.Items))
	for _, it := range rec.Items {
		if !strings.HasPrefix(it.URL, "http://") && !strings.HasPrefix(it.URL, "https://") {
			continue
		}
		row := map[string]any{"url": it.URL}
		if it.Size != "" {
			row["size"] = it.Size
		}
		if it.OutputFormat != "" {
			row["output_format"] = it.OutputFormat
		}
		data = append(data, row)
	}
	if len(data) == 0 {
		notFound()
		return
	}
	out := map[string]any{
		"id":         rid,
		"object":     "image.generation",
		"created":    rec.Created,
		"model":      rec.Model,
		"data":       data,
		"recovered":  true,
		"expires_at": rec.ExpiresAt,
	}
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.Header().Set("Cache-Control", "private, no-store")
	w.WriteHeader(http.StatusOK)
	_ = json.NewEncoder(w).Encode(out)
}
