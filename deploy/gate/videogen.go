package main

// 普通视频模型（upstream-video 任务插件：happywan / wan3.0 / happyhorse / magi-2 / Kling / MiniMax-H3 等）
// 的官方兼容路径 /v1/video/generations（2026-12-24）。
//
// new-api 只把 /v1/videos 当成 openai_video 协议路由到任务插件渠道；直接调 /v1/video/generations 会因
// PinTaskPluginEndpoint 认不到插件而回 503 model_not_found。上游官方文档对万相 / HappyWan / HappyHorse /
// magi-2 等写的就是 /v1/video/generations（创建 + GET /{task_id}），所以闸门在这里补一层：
//   · POST /v1/video/generations 的插件模型（不在 estimates.json video_params 里的视频模型）自动改走 /v1/videos，
//     并把响应包成上游文档的 OpenAI video 形态（object=video.generation、RFC3339 时间、output.video_url）；
//   · GET /v1/video/generations/{id} 的插件任务应答（内层 object=video.generation）压平成同样的形态；
//     Seedance（type 45）的任务应答保持原样（内层没有 object=video.generation）。

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"strconv"
	"strings"
	"time"
)

const videoGenPluginHeader = "X-Relay-From-Video-Generations"

func (g *gate) isType45VideoModel(model string) bool {
	m := strings.TrimSpace(strings.TrimSuffix(canonicalVideoModel(model), defaultAgentSuffix))
	if m == "" {
		return false
	}
	if _, ok := g.videoModel(m); ok {
		return true
	}
	if i := strings.IndexByte(m, '/'); i > 0 {
		if _, ok := g.videoModel(m[:i]); ok {
			return true
		}
	}
	return false
}

func rfc3339From(v any) string {
	switch x := v.(type) {
	case float64:
		n := int64(x)
		if n > 0 && n >= 1e12 {
			n /= 1000
		}
		if n > 0 {
			return time.Unix(n, 0).UTC().Format(time.RFC3339)
		}
	case int64:
		n := x
		if n > 0 && n >= 1e12 {
			n /= 1000
		}
		if n > 0 {
			return time.Unix(n, 0).UTC().Format(time.RFC3339)
		}
	case string:
		s := strings.TrimSpace(x)
		if s == "" {
			return ""
		}
		if n, err := strconv.ParseInt(s, 10, 64); err == nil {
			if n >= 1e12 {
				n /= 1000
			}
			return time.Unix(n, 0).UTC().Format(time.RFC3339)
		}
		if t, err := time.Parse(time.RFC3339, s); err == nil {
			return t.UTC().Format(time.RFC3339)
		}
	}
	return ""
}

// convertVideoGenResponse：把 /v1/video/generations 的插件模型应答改成上游官方文档形态。
func convertVideoGenResponse(resp *http.Response) {
	req := resp.Request
	if req == nil || resp.StatusCode != http.StatusOK || resp.Header.Get("Content-Encoding") != "" ||
		!strings.Contains(resp.Header.Get("Content-Type"), "json") {
		return
	}
	create := req.Method == http.MethodPost && req.Header.Get(videoGenPluginHeader) == "1"
	query := req.Method == http.MethodGet && strings.HasPrefix(req.URL.Path, "/v1/video/generations/")
	if !create && !query {
		return
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, 8<<20+1))
	if err != nil || len(body) > 8<<20 {
		resp.Body = struct {
			io.Reader
			io.Closer
		}{io.MultiReader(bytes.NewReader(body), resp.Body), resp.Body}
		return
	}
	resp.Body.Close()
	var out map[string]any
	if create {
		var v map[string]any
		if json.Unmarshal(body, &v) != nil {
			resp.Body = io.NopCloser(bytes.NewReader(body))
			return
		}
		id := jsonAnyString(v["id"])
		if id == "" {
			resp.Body = io.NopCloser(bytes.NewReader(body))
			return
		}
		out = map[string]any{
			"id":         id,
			"object":     "video.generation",
			"model":      v["model"],
			"status":     v["status"],
			"progress":   v["progress"],
			"created_at": rfc3339From(v["created_at"]),
			"error":      nil,
		}
		if s := rfc3339From(v["completed_at"]); s != "" {
			out["completed_at"] = s
		}
		if ms, ok := v["error"]; ok && ms != nil {
			out["error"] = ms
		}
	} else {
		var top map[string]any
		if json.Unmarshal(body, &top) != nil {
			resp.Body = io.NopCloser(bytes.NewReader(body))
			return
		}
		outer, _ := top["data"].(map[string]any)
		if outer == nil {
			resp.Body = io.NopCloser(bytes.NewReader(body))
			return
		}
		inner, _ := outer["data"].(map[string]any)
		if inner == nil || jsonAnyString(inner["object"]) != "video.generation" {
			resp.Body = io.NopCloser(bytes.NewReader(body))
			return
		}
		id := jsonAnyString(outer["task_id"])
		if id == "" {
			id = jsonAnyString(inner["id"])
		}
		out = map[string]any{
			"id":         id,
			"object":     "video.generation",
			"model":      inner["model"],
			"status":     inner["status"],
			"progress":   inner["progress"],
			"created_at": rfc3339From(inner["created_at"]),
			"error":      inner["error"],
		}
		if s := rfc3339From(firstNonNil(inner["completed_at"], inner["updated_at"])); s != "" {
			out["completed_at"] = s
		}
		if v, ok := inner["output"]; ok && v != nil {
			out["output"] = v
		}
		if v, ok := inner["metadata"]; ok && v != nil {
			out["metadata"] = v
		}
		if v, ok := inner["usage"]; ok && v != nil {
			out["usage"] = v
		}
	}
	nb, err := json.Marshal(out)
	if err != nil {
		resp.Body = io.NopCloser(bytes.NewReader(body))
		return
	}
	resp.Body = io.NopCloser(bytes.NewReader(nb))
	resp.ContentLength = int64(len(nb))
	resp.Header.Set("Content-Length", strconv.Itoa(len(nb)))
	resp.Header.Set("Content-Type", "application/json")
}
