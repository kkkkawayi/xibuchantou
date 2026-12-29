package main

// 火山方舟官方原生路径的错误格式（2026-12-24）。
//
// nginx 把 /api/v3/chat/completions、/api/v3/images/generations 等官方原生路径内部改写到站内
// /v1/... 后，请求仍经闸门 → new-api，错误是 new-api 的 OpenAI 写法（error.type=new_api_error、
// 没有 request_id）。官方 SDK 期望的是方舟写法：
//
//	{"error": {"code": "AuthenticationError", "message": "…", "param": "", "type": "Unauthorized", "request_id": "…"},
//	 "request_id": "…"}
//
// nginx 在原生路径上带 X-Relay-Native: ark（/api/v3/tts/unidirectional 为 ark-tts），闸门只对带这个
// 标记的请求改写错误应答；普通 /v1/... 请求的行为完全不变。任何异常都原样放行。

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"strconv"
	"strings"
)

const arkNativeHeader = "X-Relay-Native"

func arkNativeKind(r *http.Request) string {
	if r == nil {
		return ""
	}
	v := strings.ToLower(strings.TrimSpace(r.Header.Get(arkNativeHeader)))
	if v == "ark" || v == "ark-tts" {
		return v
	}
	return ""
}

func arkDefaultCodeType(status int) (string, string) {
	switch {
	case status == http.StatusUnauthorized:
		return "AuthenticationError", "Unauthorized"
	case status == http.StatusForbidden:
		return "AccessDenied", "Forbidden"
	case status == http.StatusNotFound:
		return "NotFound", "NotFound"
	case status == http.StatusTooManyRequests:
		return "RateLimitExceeded", "TooManyRequests"
	case status >= 500:
		return "InternalServiceError", "InternalServerError"
	}
	return "InvalidParameter", "BadRequest"
}

func arkErrorBody(status int, code, param, msg, rid string) []byte {
	defCode, defType := arkDefaultCodeType(status)
	if code == "" {
		code = defCode
	}
	typ := defType
	if status == http.StatusUnauthorized {
		typ = "Unauthorized"
	}
	e := map[string]any{"code": code, "message": msg, "param": param, "type": typ}
	if rid != "" {
		e["request_id"] = rid
	}
	out := map[string]any{"error": e}
	if rid != "" {
		out["request_id"] = rid
	}
	b, _ := json.Marshal(out)
	return b
}

func writeArkError(w http.ResponseWriter, r *http.Request, status int, code, param, msg string) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	w.Write(arkErrorBody(status, code, param, msg, requestID(r)))
}

// fixArkError 是 ModifyResponse 的一段：带 X-Relay-Native 的原生路径把 4xx/5xx JSON 错误改成方舟写法。
func fixArkError(resp *http.Response) {
	req := resp.Request
	if req == nil || arkNativeKind(req) == "" || resp.StatusCode < 400 ||
		resp.Header.Get("Content-Encoding") != "" || !strings.Contains(resp.Header.Get("Content-Type"), "json") {
		return
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20+1))
	if err != nil || len(body) > 1<<20 {
		resp.Body = struct {
			io.Reader
			io.Closer
		}{io.MultiReader(bytes.NewReader(body), resp.Body), resp.Body}
		return
	}
	resp.Body.Close()
	nb, ok := convertArkError(body, resp.StatusCode, arkResponseRID(resp))
	if ok {
		if resp.StatusCode == http.StatusServiceUnavailable {
			var probe struct {
				Error struct {
					Code string `json:"code"`
				} `json:"error"`
			}
			if json.Unmarshal(nb, &probe) == nil && probe.Error.Code == "InvalidEndpointOrModel.NotFound" {
				resp.StatusCode = http.StatusNotFound
				resp.Status = "404 Not Found"
			}
		}
		body = nb
	}
	resp.Body = io.NopCloser(bytes.NewReader(body))
	resp.ContentLength = int64(len(body))
	resp.Header.Set("Content-Length", strconv.Itoa(len(body)))
}

func arkResponseRID(resp *http.Response) string {
	rid := resp.Header.Get("X-Oneapi-Request-Id")
	if !ridRe.MatchString(rid) {
		rid = requestID(resp.Request)
	}
	if rid == "" {
		if v := strings.TrimSpace(resp.Header.Get("X-Request-Id")); ridRe.MatchString(v) {
			rid = v
		}
	}
	return rid
}

// convertArkError 把 new-api / 上游的 OpenAI 风格错误对象转成方舟错误对象；认不出返回 false。
func convertArkError(body []byte, status int, rid string) ([]byte, bool) {
	var top map[string]json.RawMessage
	if json.Unmarshal(body, &top) != nil {
		return nil, false
	}
	var code, msg, param, typ string
	if raw, has := top["error"]; has {
		var e map[string]json.RawMessage
		if json.Unmarshal(raw, &e) == nil {
			code, msg, param, typ = jsonText(e["code"]), jsonText(e["message"]), jsonText(e["param"]), jsonText(e["type"])
		} else if s, ok := rawString(raw); ok {
			msg = s
		}
	} else if c, has := top["code"]; has {
		code, msg, param, typ = jsonText(c), jsonText(top["message"]), jsonText(top["param"]), jsonText(top["type"])
	} else {
		return nil, false
	}
	// message 本身是上游 JSON 时拆出里面的 error（new-api 有时会把上游报错整个塞进 message）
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
				if inner.Error.Type != "" {
					typ = inner.Error.Type
				}
			case inner.Message != "":
				msg = inner.Message
				if c := jsonText(inner.Code); c != "" {
					code = c
				}
			}
		}
	}
	if code == "" && msg == "" {
		return nil, false
	}
	if status == http.StatusServiceUnavailable && code == "model_not_found" {
		status, code, typ = http.StatusNotFound, "InvalidEndpointOrModel.NotFound", "NotFound"
	}
	defCode, defType := arkDefaultCodeType(status)
	if typ == "" || typ == "new_api_error" || typ == "invalid_request_error" {
		typ = defType
	}
	if code == "" || code == "new_api_error" {
		code = defCode
	}
	if code == "" {
		code = defCode
	}
	if typ == "" {
		typ = defType
	}
	return arkErrorBody(status, code, param, msg, rid), true
}
