package main

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestConvertArkError(t *testing.T) {
	cases := []struct {
		name, body, code, typ, param, msg string
		status                            int
	}{
		{"new-api 401", `{"error":{"code":"","message":"无效的令牌 (request id: 2026)","type":"new_api_error"}}`,
			"AuthenticationError", "Unauthorized", "", "无效的令牌", 401},
		{"OpenAI 400", `{"error":{"message":"Invalid model","type":"invalid_request_error","param":"model","code":""}}`,
			"InvalidParameter", "BadRequest", "model", "Invalid model", 400},
		{"嵌套 JSON 错误", `{"code":"fail_to_fetch_task","message":"{\"error\":{\"code\":\"InvalidParameter\",\"param\":\"color\",\"message\":\"bad\",\"type\":\"BadRequest\"}}","data":null}`,
			"InvalidParameter", "BadRequest", "color", "bad", 400},
		{"配额不足保留 code", `{"error":{"code":"insufficient_user_quota","message":"预扣费额度失败","type":"new_api_error"}}`,
			"insufficient_user_quota", "Forbidden", "", "预扣费额度失败", 403},
		{"503", `{"error":{"message":"模型无可用渠道","type":"new_api_error"}}`,
			"InternalServiceError", "InternalServerError", "", "模型无可用渠道", 503},
		{"model_not_found 改 404", `{"error":{"code":"model_not_found","message":"分组 default 下模型 x 无可用渠道","type":"new_api_error"}}`,
			"InvalidEndpointOrModel.NotFound", "NotFound", "", "无可用渠道", 503},
	}
	for _, c := range cases {
		out, ok := convertArkError([]byte(c.body), c.status, "rid-1")
		if !ok {
			t.Errorf("%s: not converted", c.name)
			continue
		}
		var m map[string]any
		if json.Unmarshal(out, &m) != nil {
			t.Errorf("%s: not JSON: %s", c.name, out)
			continue
		}
		e, _ := m["error"].(map[string]any)
		if e == nil || e["code"] != c.code || e["type"] != c.typ || e["param"] != c.param || !strings.Contains(e["message"].(string), c.msg) {
			t.Errorf("%s: got %s", c.name, out)
		}
		if e["request_id"] != "rid-1" || m["request_id"] != "rid-1" {
			t.Errorf("%s: request_id missing: %s", c.name, out)
		}
	}
	for _, b := range []string{`not json`, `{"data":1}`, `{"error":{"message":""}}`} {
		if _, ok := convertArkError([]byte(b), 400, "r"); ok {
			t.Errorf("must not convert %s", b)
		}
	}
}

func TestFixArkErrorOnlyNative(t *testing.T) {
	mk := func(marker string) *http.Response {
		req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", nil)
		if marker != "" {
			req.Header.Set(arkNativeHeader, marker)
		}
		body := `{"error":{"code":"","message":"无效的令牌","type":"new_api_error"}}`
		return &http.Response{StatusCode: 401, Request: req,
			Header: http.Header{"Content-Type": {"application/json"}, "X-Request-Id": {"nginx-rid"}},
			Body:   io.NopCloser(strings.NewReader(body)), ContentLength: int64(len(body))}
	}
	resp := mk("ark")
	fixArkError(resp)
	b, _ := io.ReadAll(resp.Body)
	if !strings.Contains(string(b), `"code":"AuthenticationError"`) || !strings.Contains(string(b), `"request_id":"nginx-rid"`) {
		t.Errorf("native error not converted: %s", b)
	}
	resp = mk("")
	fixArkError(resp)
	b, _ = io.ReadAll(resp.Body)
	if !strings.Contains(string(b), `"new_api_error"`) {
		t.Errorf("non-native response must stay: %s", b)
	}
	// 2xx 不动
	req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", nil)
	req.Header.Set(arkNativeHeader, "ark")
	ok := &http.Response{StatusCode: 200, Request: req, Header: http.Header{"Content-Type": {"application/json"}},
		Body: io.NopCloser(strings.NewReader(`{"ok":1}`))}
	fixArkError(ok)
	if b, _ := io.ReadAll(ok.Body); string(b) != `{"ok":1}` {
		t.Errorf("200 changed: %s", b)
	}
}

func TestWriteArkError(t *testing.T) {
	w := httptest.NewRecorder()
	r := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", nil)
	r.Header.Set("X-Request-Id", "abc-123")
	writeArkError(w, r, http.StatusBadRequest, "MissingParameter", "model", "缺少 model")
	if w.Code != 400 || !strings.Contains(w.Body.String(), `"request_id":"abc-123"`) ||
		!strings.Contains(w.Body.String(), `"type":"BadRequest"`) {
		t.Errorf("writeArkError: %d %s", w.Code, w.Body.String())
	}
}
