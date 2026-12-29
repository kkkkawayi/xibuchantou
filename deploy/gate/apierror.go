package main

// 视频接口的错误统一成一种结构（2026-11-19，客户反馈：760p 只报 plugin_usage_invalid、4k 的 UnsupportedResolution 被包在字符串里、没有 Request ID）。
//
//	{"error": {"code": "InvalidParameter", "type": "invalid_request_error", "param": "resolution",
//	           "message": "…", "request_id": "…"},
//	 "code": "InvalidParameter", "message": "…", "data": null}
//
// error 对象是 OpenAI / 火山方舟写法，顶层 code / message 兼容 new-api 写法，两种客户端都能直接读。
// 闸门自己拒绝的请求直接按这个格式回；new-api 回来的 /v1/video*、/v1/videos* 错误在 ModifyResponse 里改写：
// message 是一段 JSON 字符串（上游原文）时拆出里面的 code / param / message / type（上游给了 type，如火山的 BadRequest，就沿用）；
// param 为空时从报错文字推断。
// request_id：new-api 的请求 ID（X-Oneapi-Request-Id，和控制台使用日志里的一致）优先，没有就用 nginx 传进来的 X-Request-Id。

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"regexp"
	"strconv"
	"strings"
)

var ridRe = regexp.MustCompile(`^[A-Za-z0-9\-]{1,64}$`)

func requestID(r *http.Request) string {
	if r == nil {
		return ""
	}
	if v := strings.TrimSpace(r.Header.Get("X-Request-Id")); ridRe.MatchString(v) {
		return v
	}
	return ""
}

func errType(status int) string {
	switch {
	case status == http.StatusTooManyRequests:
		return "rate_limit_error"
	case status >= 500:
		return "server_error"
	}
	return "invalid_request_error"
}

func apiErrorBody(status int, code, param, msg, rid string, extra map[string]any) []byte {
	e := map[string]any{"code": code, "type": errType(status), "param": param, "message": msg}
	if rid != "" {
		e["request_id"] = rid
	}
	for k, v := range extra {
		e[k] = v
	}
	b, _ := encodeJSON(map[string]any{"error": e, "code": code, "message": msg, "data": nil})
	return b
}

func writeAPIError(w http.ResponseWriter, r *http.Request, status int, code, param, msg string, extra map[string]any) {
	w.Header().Set("Content-Type", "application/json")
	if status == http.StatusTooManyRequests {
		w.Header().Set("Retry-After", "3")
	}
	w.WriteHeader(status)
	w.Write(apiErrorBody(status, code, param, msg, requestID(r), extra))
}

func isVideoPath(p string) bool {
	return p == "/v1/video/generations" || strings.HasPrefix(p, "/v1/video/generations/") ||
		p == "/v1/videos" || strings.HasPrefix(p, "/v1/videos/")
}

var (
	// 火山的写法：The parameter `content[1].image_url.url` specified in the request is not valid
	paramQuoted = regexp.MustCompile("(?i)\\bparameters?\\s+`([A-Za-z0-9_.\\[\\]]{1,80})`")
	paramInMsg  = regexp.MustCompile(`(?i)\bparameter\s+([a-z_]+)\b`)
	// 只认这些参数名（「Invalid parameter in request body」这类句子里的 in / is / value 不是参数名）
	knownParams = map[string]bool{"resolution": true, "ratio": true, "duration": true, "seconds": true, "seed": true, "size": true,
		"content": true, "model": true, "prompt": true, "generate_audio": true, "watermark": true, "camera_fixed": true,
		"return_last_frame": true, "frames": true, "draft": true, "service_tier": true, "metadata": true, "images": true,
		"output_format": true, "execution_expires_after": true}
	paramWords = []struct {
		re    *regexp.Regexp
		param string
	}{
		{regexp.MustCompile(`(?i)resolution|分辨率`), "resolution"},
		{regexp.MustCompile(`(?i)\bratio\b|比例`), "ratio"},
		{regexp.MustCompile(`(?i)\bduration\b|时长`), "duration"},
		{regexp.MustCompile(`(?i)\bseed\b`), "seed"},
	}
)

// inferParam：上游没给 param 时，从报错文字里猜是哪个参数（只认几个视频参数，猜不出留空）。
func inferParam(code, msg string) string {
	if m := paramQuoted.FindStringSubmatch(msg); m != nil {
		return m[1]
	}
	if m := paramInMsg.FindStringSubmatch(msg); m != nil && knownParams[strings.ToLower(m[1])] {
		return strings.ToLower(m[1])
	}
	for _, w := range paramWords {
		if w.re.MatchString(code) || w.re.MatchString(msg) {
			return w.param
		}
	}
	return ""
}

func jsonText(v json.RawMessage) string {
	if s, ok := rawString(v); ok {
		return s
	}
	t := strings.TrimSpace(string(v))
	if t == "null" {
		return ""
	}
	return t
}

// unifyVideoError 把 new-api 回来的视频接口错误改成统一结构；认不出就原样返回 (nil, false)。
func unifyVideoError(body []byte, status int, rid string) ([]byte, bool) {
	var top map[string]json.RawMessage
	if json.Unmarshal(body, &top) != nil {
		return nil, false
	}
	var code, msg, param string
	if raw, has := top["error"]; has {
		var e map[string]json.RawMessage
		if json.Unmarshal(raw, &e) != nil {
			return nil, false
		}
		code, msg, param = jsonText(e["code"]), jsonText(e["message"]), jsonText(e["param"])
	} else if c, has := top["code"]; has {
		code, msg = jsonText(c), jsonText(top["message"])
	} else {
		return nil, false
	}
	if code == "" && msg == "" {
		return nil, false
	}
	// message 本身是上游的 JSON 报错（new-api 的 fail_to_fetch_task 会这样包一层）：拆出来，外层的 fail_to_fetch_task 不再保留
	upCode, upType := "", ""
	if t := strings.TrimSpace(msg); strings.HasPrefix(t, "{") {
		var inner struct {
			Error *struct {
				Code    json.RawMessage `json:"code"`
				Param   string          `json:"param"`
				Message string          `json:"message"`
				Type    string          `json:"type"`
			} `json:"error"`
			Code    json.RawMessage `json:"code"`
			Message string          `json:"message"`
		}
		if json.Unmarshal([]byte(t), &inner) == nil {
			switch {
			case inner.Error != nil && inner.Error.Message != "":
				msg = inner.Error.Message
				if c := jsonText(inner.Error.Code); c != "" {
					code = c
				}
				if inner.Error.Param != "" {
					param = inner.Error.Param
				}
				upType = strings.TrimSpace(inner.Error.Type)
			case inner.Message != "":
				msg = inner.Message
				if c := jsonText(inner.Code); c != "" {
					code = c
				}
			}
		}
	}
	if param == "" {
		param = inferParam(code, msg)
	}
	if code == "plugin_usage_invalid" {
		msg = "请求参数取值不在该模型允许的范围内（多半是 resolution 写错，可选值见接口文档）：" + msg
	}
	// 分辨率不支持统一报 InvalidParameter + param=resolution（上游原 code 放 upstream_code）
	if strings.EqualFold(code, "UnsupportedResolution") || strings.EqualFold(code, "unsupported_resolution") {
		upCode, code, param = code, "InvalidParameter", "resolution"
	}
	extra := map[string]any{}
	if upCode != "" && upCode != code {
		extra["upstream_code"] = upCode
	}
	if upType != "" && len(upType) <= 40 {
		extra["type"] = upType // 上游原文的 type（火山是 BadRequest）照搬，和直连上游看到的一致
	}
	if h := videoErrorHint(code, msg); h != "" {
		extra["hint"] = h
	}
	return apiErrorBody(status, code, param, msg, rid, extra), true
}

// videoErrorHint 给常见的「用户传参不对」错误补一句中文可操作提示（2026-12-17：近两天用户报错里
// user 51 反复提交 16–18s 参考视频被上游 400 拒（英文原文），加了中文提示便于定位）。
func videoErrorHint(code, msg string) string {
	s := strings.ToLower(code + " " + msg)
	switch {
	case strings.Contains(s, "video_reference_duration_exceeded") || strings.Contains(s, "less than or equal to 15.2"):
		return "参考视频总时长超过上限（Seedance 2.0 参考/编辑视频总时长 ≤15 秒，最多 15.2 秒）；请先把参考视频剪短到 15 秒以内再提交"
	case strings.Contains(s, "output video may contain sensitive") || strings.Contains(s, "output video may be related to copyright") ||
		strings.Contains(s, "outputvideosensitivecontentdetected") || strings.Contains(s, "inputimagesensitivecontentdetected"):
		return "上游内容审核未通过（输出/参考素材疑似敏感或版权受限），预扣费用会自动退回；请修改提示词或素材后重试"
	case strings.Contains(s, "first-frame or first-last-frame generation, the output ratio follows"):
		return "首帧/首尾帧生成时比例跟随首帧图片：请把 ratio 写成 adaptive（或与首帧图片一致的比例）"
	case strings.Contains(s, "duration value") && strings.Contains(s, "is invalid"):
		return "duration 不在该模型允许范围：Seedance 2.0 为 4–15 秒、2.5 为 4–30 秒，或传 -1 自动决定；不同模型/任务类型上限不同"
	case strings.Contains(s, "duration specified in the request is not valid") || strings.Contains(s, "duration must be"):
		return "duration 不在该模型允许范围：Seedance 2.0 为 4–15 秒、2.5 为 4–30 秒，或传 -1 自动决定"
	case strings.Contains(s, "ratio specified in the request is not valid"):
		return "ratio 不在允许值内（16:9 / 9:16 / 1:1 / 4:3 / 3:4 / 21:9 / adaptive）；首帧/首尾帧/视频编辑任务只能用 adaptive"
	}
	return ""
}

// fixVideoError 是 ModifyResponse 的一段：/v1/video*、/v1/videos* 的 4xx/5xx JSON 错误改写成统一结构。任何异常都原样放行。
func fixVideoError(resp *http.Response) {
	req := resp.Request
	if req == nil || resp.StatusCode < 400 || !isVideoPath(req.URL.Path) ||
		resp.Header.Get("Content-Encoding") != "" || !strings.Contains(resp.Header.Get("Content-Type"), "json") {
		return
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20+1))
	if err != nil || len(body) > 1<<20 {
		// 读不完或太大：把读过的部分接回剩下的流，原样转发（不能只回前 1MB）
		resp.Body = struct {
			io.Reader
			io.Closer
		}{io.MultiReader(bytes.NewReader(body), resp.Body), resp.Body}
		return
	}
	resp.Body.Close()
	rid := resp.Header.Get("X-Oneapi-Request-Id")
	if !ridRe.MatchString(rid) {
		rid = requestID(req)
	}
	if nb, ok := unifyVideoError(body, resp.StatusCode, rid); ok {
		body = nb
	}
	// 内容审核类错误：补合规改写建议（见 compliance.go；只给建议，不自动改请求）
	if p := promptFromContext(req.Context()); p != "" {
		body = addComplianceSuggestion(body, p)
	}
	resp.Body = io.NopCloser(bytes.NewReader(body))
	resp.ContentLength = int64(len(body))
	resp.Header.Set("Content-Length", strconv.Itoa(len(body)))
}
