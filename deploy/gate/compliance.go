package main

// Prompt 合规改写建议（2026-12-29）：上游返回「输入文本 / 输出视频可能包含敏感信息 / 版权限制」这类错误时，
// 响应本身不说是哪个词。闸门在错误 JSON 的 error 对象里补两样东西（只给建议，不自动改用户的请求）：
//   - compliance：工具地址（/market/compliance.html）与 API（/public/compliance/check）
//   - suggested_prompt：把原请求 prompt 交给 monitor 的规则库做「最小改动的合规改写」后的结果（见 monitor/compliance.py）
// 合规边界：只做同义/中性/抽象化改写，不做谐音字、形近字、拆字、删字等规避审核的改写。
//
// 请求上下文：checkAssets 把请求体整块读进内存后调用 setPromptContext(r, body) 记下 prompt，
// ModifyResponse（fixVideoError）里再用 promptFromContext(req.Context()) 取。

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"os"
	"strings"
	"time"
)

type promptCtxKey struct{}

// complianceSuggestURL：monitor 的内网接口（与其它 monitor 内网接口同一个主机端口）
var complianceSuggestURL = func() string {
	if v := os.Getenv("GATE_COMPLIANCE_URL"); v != "" {
		return v
	}
	return "http://monitor:8093/internal/compliance/suggest"
}()

func jsonStrField(v json.RawMessage) string {
	if len(v) == 0 {
		return ""
	}
	var s string
	if json.Unmarshal(v, &s) == nil {
		return s
	}
	return ""
}

// extractPromptText 从视频请求体里取提示词：
//   - /v1/video/generations：顶层 prompt
//   - /v1/videos：prompt 或 input.prompt
//   - /api/v3/contents/generations/tasks（火山原生）：content[] 里 type=text 的 text
func extractPromptText(body []byte) string {
	var m map[string]json.RawMessage
	if json.Unmarshal(body, &m) != nil {
		return ""
	}
	if p := jsonStrField(m["prompt"]); strings.TrimSpace(p) != "" {
		return p
	}
	if raw, ok := m["input"]; ok {
		var in map[string]json.RawMessage
		if json.Unmarshal(raw, &in) == nil {
			if p := jsonStrField(in["prompt"]); strings.TrimSpace(p) != "" {
				return p
			}
		}
	}
	if raw, ok := m["content"]; ok {
		var arr []map[string]json.RawMessage
		if json.Unmarshal(raw, &arr) == nil {
			var parts []string
			for _, c := range arr {
				if jsonStrField(c["type"]) == "text" {
					if s := jsonStrField(c["text"]); strings.TrimSpace(s) != "" {
						parts = append(parts, s)
					}
				}
			}
			return strings.Join(parts, "\n")
		}
	}
	return ""
}

// setPromptContext 把 prompt 记进请求上下文，供 ModifyResponse 里的错误补齐使用。
func setPromptContext(r *http.Request, body []byte) {
	if r == nil {
		return
	}
	if _, ok := r.Context().Value(promptCtxKey{}).(string); ok {
		return // 只记一次（素材 URL 替换后会再调用一次，内容差异只在 asset:// 上）
	}
	if p := extractPromptText(body); p != "" {
		*r = *r.WithContext(context.WithValue(r.Context(), promptCtxKey{}, p))
	}
}

func promptFromContext(ctx context.Context) string {
	if ctx == nil {
		return ""
	}
	if p, ok := ctx.Value(promptCtxKey{}).(string); ok {
		return p
	}
	return ""
}

// isSensitiveErrorText：统一后的错误体里是否属于内容审核类（敏感 / 版权 / 内容安全）。
func isSensitiveErrorText(body []byte) bool {
	s := strings.ToLower(string(body))
	return strings.Contains(s, "sensitive information") || strings.Contains(s, "sensitivecontent") ||
		strings.Contains(s, "sensitive content") || strings.Contains(s, "policyviolation") ||
		strings.Contains(s, "content safety") || strings.Contains(s, "copyright") ||
		strings.Contains(s, "内容审核") || strings.Contains(s, "敏感") || strings.Contains(s, "版权") ||
		strings.Contains(s, "色情") || strings.Contains(s, "不允许生成") || strings.Contains(s, "违禁") ||
		strings.Contains(s, "审核未通过") || strings.Contains(s, "内容违规")
}

// complianceSuggested 调 monitor 的规则库接口，返回合规改写后的 prompt；失败/无改动返回 ""。
func complianceSuggested(ctx context.Context, prompt string) string {
	if strings.TrimSpace(prompt) == "" || complianceSuggestURL == "" {
		return ""
	}
	body, _ := encodeJSON(map[string]any{"prompt": prompt})
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, complianceSuggestURL, strings.NewReader(string(body)))
	if err != nil {
		return ""
	}
	req.Header.Set("Content-Type", "application/json")
	cl := &http.Client{Timeout: 1500 * time.Millisecond}
	resp, err := cl.Do(req)
	if err != nil {
		return ""
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 256<<10))
	if err != nil || resp.StatusCode != 200 {
		return ""
	}
	var out struct {
		Success         bool   `json:"success"`
		SuggestedPrompt string `json:"suggested_prompt"`
		Changed         bool   `json:"changed"`
	}
	if json.Unmarshal(raw, &out) != nil || !out.Success || !out.Changed {
		return ""
	}
	if s := strings.TrimSpace(out.SuggestedPrompt); s != "" && s != prompt {
		return s
	}
	return ""
}

// addComplianceSuggestion 给统一后的视频错误 JSON 的 error 对象补 compliance 与 suggested_prompt。
// 不是内容审核类错误、或解析失败时原样返回。
func addComplianceSuggestion(body []byte, prompt string) []byte {
	if !isSensitiveErrorText(body) {
		return body
	}
	var top map[string]json.RawMessage
	if json.Unmarshal(body, &top) != nil {
		return body
	}
	var e map[string]json.RawMessage
	if raw, ok := top["error"]; !ok || json.Unmarshal(raw, &e) != nil || e == nil {
		return body
	}
	if _, exists := e["compliance"]; exists {
		return body
	}
	comp := map[string]any{
		"tool":    "https://api.xibuchantou.com/market/compliance.html",
		"api":     "POST https://api.xibuchantou.com/public/compliance/check",
		"message": "可把提示词交到 Prompt 合规助手（免费），获取合规的最小改动改写建议",
	}
	if sug := complianceSuggested(context.Background(), prompt); sug != "" {
		if b, err := encodeJSON(sug); err == nil {
			e["suggested_prompt"] = b
			comp["changed"] = true
			comp["message"] = "已按合规规则为你的提示词生成最小改动改写（suggested_prompt），详情见 Prompt 合规助手"
		}
	}
	if b, err := encodeJSON(comp); err == nil {
		e["compliance"] = b
	}
	nb, err := encodeJSON(e)
	if err != nil {
		return body
	}
	top["error"] = nb
	out, err := encodeJSON(top)
	if err != nil {
		return body
	}
	return out
}

// addAsyncComplianceHint 给「查询任务返回的异步失败」补合规工具指引（见 taskid.go 的 addUpstreamID）。
// 异步失败时请求里已经没有 prompt（本站不保存 prompt），所以只给工具地址，不附 suggested_prompt。
func addAsyncComplianceHint(body []byte) []byte {
	if !isSensitiveErrorText(body) {
		return body
	}
	comp := map[string]any{
		"tool":    "https://api.xibuchantou.com/market/compliance.html",
		"api":     "POST https://api.xibuchantou.com/public/compliance/check",
		"message": "把提示词贴到 Prompt 合规助手（免费）可得到合规的最小改动改写建议",
	}
	cb, err := encodeJSON(comp)
	if err != nil {
		return body
	}
	var top map[string]json.RawMessage
	if json.Unmarshal(body, &top) != nil {
		return body
	}
	// 形状一：{"data": {"status": "FAILURE", "error": {...}}}
	if raw, ok := top["data"]; ok {
		var d map[string]json.RawMessage
		if json.Unmarshal(raw, &d) == nil {
			if rawErr, has := d["error"]; has {
				var e map[string]json.RawMessage
				if json.Unmarshal(rawErr, &e) == nil && e != nil {
					if _, exists := e["compliance"]; !exists {
						e["compliance"] = cb
						if nb, err := encodeJSON(e); err == nil {
							d["error"] = nb
							if nb2, err := encodeJSON(d); err == nil {
								top["data"] = nb2
								if out, err := encodeJSON(top); err == nil {
									return out
								}
							}
						}
					}
				}
			}
		}
	}
	// 形状二：顶层 error 对象（/v1/videos/{id} 等）
	var e map[string]json.RawMessage
	if rawErr, ok := top["error"]; ok && json.Unmarshal(rawErr, &e) == nil && e != nil {
		if _, exists := e["compliance"]; !exists {
			e["compliance"] = cb
			if nb, err := encodeJSON(e); err == nil {
				top["error"] = nb
				if out, err := encodeJSON(top); err == nil {
					return out
				}
			}
		}
	}
	return body
}
