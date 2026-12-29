package main

// 渠道「连接测试」对运营商 Seedance 视频模型的兼容（2026-12-28）
//
// 背景：new-api 的「测试」按钮一律发一次极小的对话请求；type 45（VolcEngine）渠道的适配器把它发到
// {channel.base_url}/api/v3/chat/completions。运营商渠道的 base_url 是闸门转接（http://gate:8081）。
// Seedance 模型只有视频任务接口、没有对话接口，上游会回 404 RouteNotFound / InvalidEndpointOrModel.NotFound，
// 所以所有运营商视频渠道（包括原来可用的 2.0 / 2.5）点测试都会失败。另外计费表达式用 u("tokens")（视频用量事实），
// 测试请求没有用量，u("tokens") 为 nil，直接在 new-api 里报 model_price_error（见 ops/sync_upstream.py 的 nil 守卫）。
//
// 做法：upshim 看到 POST /api/v3/chat/completions 且 model 是运营商视频模型（model_mapping 之后的
// 上游名，doubao-seedance-* 开头，如 t 组 *-ndyjy4、p 组 *-s1-nd）时，
// 先替 new-api 向上游发一条「故意非法参数」的零成本提交（480p + duration 2 + ratio 7:3），
// 上游在创建任务前就会回 400（t 组 InvalidParameter、p 组 BAD_REQUEST/Invalid request parameter）——
// 说明 key 有效、模型有权限、上游可达，于是回一个正常的 OpenAI 对话 200 让渠道测试显示成功。
// 上游回 401/403/404 等则原样回错误，测试界面能看到真实原因。探测不创建任务、不扣费。
// 2026-12-29：模型判定从 *-ndyjy4 泛化为所有 doubao-seedance-*，并兼容 p 组的 400 BAD_REQUEST，
// 这样管理员在控制台复制渠道、把映射改成 s1-nd（ND 线路）时连接测试同样可用。

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/url"
	"strings"
	"time"
)

const (
	shimChatMaxBody   = 256 << 10 // 渠道测试请求很小，超过这个大小的不拦截
	shimChatProbeResp = 64 << 10
)

var shimChatClient = &http.Client{
	Timeout:   20 * time.Second,
	Transport: &http.Transport{Proxy: nil, ResponseHeaderTimeout: 15 * time.Second},
}

type shimChatReq struct {
	Model    string          `json:"model"`
	Stream   bool            `json:"stream"`
	Messages json.RawMessage `json:"messages"`
}

// shimVideoUpstreamModel：new-api 做 model_mapping 之后、送到运营商上游的模型名。
// 运营商 aigw 的 Seedance 接入点名都以 doubao-seedance- 开头（t 组 *-ndyjy4、p 组 *-s1-nd 等）；
// 这里不再限定后缀，管理员复制渠道改映射（如 s1-nd）时渠道测试也能走零成本探针。
// 非 Seedance 模型（对话/图片等）仍原样放行；不存在的模型由上游 404 原样回给测试界面。
func shimVideoUpstreamModel(model string) bool {
	return strings.HasPrefix(model, "doubao-seedance-")
}

// shimChatProbeRejected：上游在创建任务前用 400 拒绝了故意非法的探针参数，说明 key 有效、模型有权限。
// t 组：400 InvalidParameter；p 组（ND 线路）：400 BAD_REQUEST / "Invalid request parameter `duration`…"。
// 只认这两类：其它 400（例如参数里 model 本身非法）不算通过，原样回给测试界面，避免把错误映射判成成功。
func shimChatProbeRejected(status int, respBody []byte) bool {
	if status != http.StatusBadRequest {
		return false
	}
	if bytes.Contains(respBody, []byte("InvalidParameter")) {
		return true
	}
	return bytes.Contains(respBody, []byte("Invalid request parameter")) &&
		(bytes.Contains(respBody, []byte("duration")) || bytes.Contains(respBody, []byte("ratio")) ||
			bytes.Contains(respBody, []byte("resolution")))
}

// shimHandleChatTest 处理 POST /api/v3/chat/completions。返回 true 表示已经回了响应；false 表示放行走原转发
// （此时已把读出来的请求体放回 r.Body）。
func shimHandleChatTest(w http.ResponseWriter, r *http.Request, target *url.URL) bool {
	if r.Method != http.MethodPost || r.URL.Path != "/api/v3/chat/completions" || target == nil {
		return false
	}
	if r.ContentLength > shimChatMaxBody {
		return false
	}
	body, err := io.ReadAll(io.LimitReader(r.Body, shimChatMaxBody+1))
	if err != nil {
		return false
	}
	restore := func(b []byte) {
		r.Body = io.NopCloser(bytes.NewReader(b))
		r.ContentLength = int64(len(b))
		r.Header.Set("Content-Length", fmt.Sprintf("%d", len(b)))
	}
	if len(body) > shimChatMaxBody {
		restore(body)
		return false
	}
	var cr shimChatReq
	if json.Unmarshal(body, &cr) != nil {
		restore(body)
		return false
	}
	model := strings.TrimSpace(cr.Model)
	if !shimVideoUpstreamModel(model) || len(bytes.TrimSpace(cr.Messages)) == 0 {
		restore(body)
		return false
	}

	status, respBody, perr := shimChatTestProbe(r.Context(), target, model, r.Header.Get("Authorization"), r.Header.Get("x-api-key"))
	if perr != nil {
		log.Printf("upshim: chat-test probe %s failed: %v", model, perr)
		shimChatError(w, http.StatusBadGateway, "upstream_unreachable", "上游连接测试失败："+perr.Error())
		return true
	}
	if shimChatProbeRejected(status, respBody) {
		log.Printf("upshim: chat-test probe ok model=%s", model)
		shimWriteChatOK(w, model, cr.Stream)
		return true
	}
	if status >= 200 && status < 300 {
		// 理论上不会发生：探针参数故意非法，上游应在创建任务前就拒掉。万一真受理了，提醒并让测试报失败。
		log.Printf("upshim: chat-test probe %s UNEXPECTED upstream %d: %s", model, status, shimLogSnippet(respBody))
		shimChatError(w, http.StatusBadGateway, "probe_unexpected", "连接测试探针被上游意外受理，请查看上游任务记录")
		return true
	}
	log.Printf("upshim: chat-test probe %s upstream %d: %s", model, status, shimLogSnippet(respBody))
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	w.Write(respBody)
	return true
}

// shimChatTestProbe 向上游的任务接口发一条非法参数请求（不创建任务、不扣费）。
// 返回上游 HTTP 状态码与响应体；err 只表示网络层失败。
func shimChatTestProbe(ctx context.Context, target *url.URL, model, auth, apiKey string) (int, []byte, error) {
	u := *target
	u.Path = "/api/v3/contents/generations/tasks"
	u.RawQuery = ""
	// Seedance 2.6 没有 480p（只有 720p / 1080p / 4k），探针分辨率按模型选一个合法档，
	// 仍然靠故意非法的 ratio=7:3 与 duration=2 让上游在创建任务前拒绝。
	res := "480p"
	if strings.Contains(model, "seedance-2-6") {
		res = "720p"
	}
	payload := map[string]any{
		"model":      model,
		"content":    []map[string]string{{"type": "text", "text": "connection-test"}},
		"resolution": res,
		"ratio":      "7:3", // 故意非法：创建任务前被拒
		"duration":   2,     // 故意非法：低于模型最短时长 4 秒
	}
	b, _ := json.Marshal(payload)
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, u.String(), bytes.NewReader(b))
	if err != nil {
		return 0, nil, err
	}
	req.Header.Set("Content-Type", "application/json")
	if strings.TrimSpace(auth) != "" {
		req.Header.Set("Authorization", auth)
	} else if strings.TrimSpace(apiKey) != "" {
		req.Header.Set("x-api-key", apiKey)
	}
	resp, err := shimChatClient.Do(req)
	if err != nil {
		return 0, nil, err
	}
	defer resp.Body.Close()
	rb, _ := io.ReadAll(io.LimitReader(resp.Body, shimChatProbeResp))
	return resp.StatusCode, rb, nil
}

func shimWriteChatOK(w http.ResponseWriter, model string, stream bool) {
	now := time.Now()
	id := fmt.Sprintf("chatcmpl-relaytest-%d", now.UnixNano())
	usage := map[string]int{"prompt_tokens": 8, "completion_tokens": 4, "total_tokens": 12}
	if stream {
		w.Header().Set("Content-Type", "text/event-stream")
		w.Header().Set("Cache-Control", "no-cache")
		w.WriteHeader(http.StatusOK)
		chunk1 := map[string]any{
			"id": id, "object": "chat.completion.chunk", "created": now.Unix(), "model": model,
			"choices": []map[string]any{{"index": 0, "delta": map[string]string{"role": "assistant", "content": "ok"}, "finish_reason": nil}},
		}
		chunk2 := map[string]any{
			"id": id, "object": "chat.completion.chunk", "created": now.Unix(), "model": model,
			"choices": []map[string]any{{"index": 0, "delta": map[string]string{}, "finish_reason": "stop"}},
			"usage":   usage,
		}
		b1, _ := json.Marshal(chunk1)
		b2, _ := json.Marshal(chunk2)
		fmt.Fprintf(w, "data: %s\n\ndata: %s\n\ndata: [DONE]\n\n", b1, b2)
		return
	}
	resp := map[string]any{
		"id": id, "object": "chat.completion", "created": now.Unix(), "model": model,
		"choices": []map[string]any{{"index": 0, "message": map[string]string{"role": "assistant", "content": "ok"}, "finish_reason": "stop"}},
		"usage":   usage,
	}
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(http.StatusOK)
	b, _ := json.Marshal(resp)
	w.Write(b)
}

func shimChatError(w http.ResponseWriter, status int, code, msg string) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	b, _ := json.Marshal(map[string]any{"error": map[string]string{"code": code, "message": msg, "type": "upstream_error"}})
	w.Write(b)
}

func shimLogSnippet(b []byte) string {
	s := strings.TrimSpace(string(b))
	r := []rune(s)
	if len(r) > 300 {
		return string(r[:300]) + "…"
	}
	return s
}
