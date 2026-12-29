package main

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func errObj(t *testing.T, b []byte) (map[string]any, map[string]any) {
	t.Helper()
	var m map[string]any
	if err := json.Unmarshal(b, &m); err != nil {
		t.Fatalf("not JSON: %s", b)
	}
	e, _ := m["error"].(map[string]any)
	if e == nil {
		t.Fatalf("no error object: %s", b)
	}
	return m, e
}

func TestUnifyVideoError(t *testing.T) {
	cases := []struct {
		name, body                     string
		code, param, msgPart, upstream string
	}{
		{"电信 4k 包在字符串里",
			`{"code":"fail_to_fetch_task","message":"{\"error\":{\"code\":\"UnsupportedResolution\",\"param\":\"\",\"message\":\"当前分辨率 4k 暂不支持，请调整 resolution 后重试\",\"type\":\"BadRequest\"}}","data":null}`,
			"InvalidParameter", "resolution", "当前分辨率 4k 暂不支持", "UnsupportedResolution"},
		{"火山 ratio 包在字符串里（带换行缩进）",
			`{"code":"fail_to_fetch_task","message":"{\n  \"error\" : {\n    \"code\" : \"InvalidParameter\",\n    \"param\" : \"\",\n    \"message\" : \"the parameter ratio specified in the request is not valid for model doubao-seedance-2-5 in t2v; received: \\\"7:3\\\" Request id: 0217\",\n    \"type\" : \"BadRequest\"\n  }\n}","data":null}`,
			"InvalidParameter", "ratio", "the parameter ratio specified", ""},
		{"plugin_usage_invalid", `{"code":"plugin_usage_invalid","message":"plugin usage enum is not an allowed value","data":null}`,
			"plugin_usage_invalid", "", "plugin usage enum", ""},
		{"OpenAI 风格原样保留", `{"error":{"message":"预扣费额度失败","type":"new_api_error","code":"insufficient_user_quota"}}`,
			"insufficient_user_quota", "", "预扣费额度失败", ""},
		{"task_not_exist", `{"code":"task_not_exist","message":"task_not_exist","data":null}`, "task_not_exist", "", "task_not_exist", ""},
		{"敏感图片（火山原文包在字符串里）",
			`{"code":"fail_to_fetch_task","message":"{\"error\":{\"code\":\"InputImageSensitiveContentDetected.PolicyViolation\",\"param\":\"\",\"message\":\"The request failed because the input image may contain sensitive information. Request id: 0217\",\"type\":\"BadRequest\"}}","data":null}`,
			"InputImageSensitiveContentDetected.PolicyViolation", "", "input image may contain sensitive", ""},
		{"图片地址无效（参数名在反引号里）",
			`{"code":"fail_to_fetch_task","message":"{\n  \"error\" : {\n    \"code\" : \"InvalidParameter\",\n    \"param\" : \"\",\n    \"message\" : \"The parameter ` + "`content[0].image_url.url`" + ` specified in the request is not valid: resource not found. Request id: 0217\",\n    \"type\" : \"BadRequest\"\n  }\n}","data":null}`,
			"InvalidParameter", "content[0].image_url.url", "resource not found", ""},
	}
	for _, c := range cases {
		out, ok := unifyVideoError([]byte(c.body), 400, "rid-1")
		if !ok {
			t.Errorf("%s: not unified", c.name)
			continue
		}
		m, e := errObj(t, out)
		if e["code"] != c.code || e["param"] != c.param || !strings.Contains(e["message"].(string), c.msgPart) || e["request_id"] != "rid-1" {
			t.Errorf("%s: got %s", c.name, out)
		}
		if m["code"] != c.code || m["message"] != e["message"] {
			t.Errorf("%s: top-level code/message mismatch: %s", c.name, out)
		}
		if up, _ := e["upstream_code"].(string); up != c.upstream {
			t.Errorf("%s: upstream_code=%q want %q", c.name, up, c.upstream)
		}
		// 上游原文带 type（火山 BadRequest）就照搬；new-api 自己的错误按 HTTP 状态给 invalid_request_error
		wantType := "invalid_request_error"
		if strings.Contains(c.body, `BadRequest`) {
			wantType = "BadRequest"
		}
		if e["type"] != wantType {
			t.Errorf("%s: type=%v want %s", c.name, e["type"], wantType)
		}
	}
	if _, ok := unifyVideoError([]byte(`not json`), 400, ""); ok {
		t.Error("non-JSON must be left alone")
	}
	if _, ok := unifyVideoError([]byte(`{"data":1}`), 400, ""); ok {
		t.Error("unknown shape must be left alone")
	}
}

func TestFixVideoErrorOnlyVideoPaths(t *testing.T) {
	mk := func(method, path string, status int, body string) *http.Response {
		req := httptest.NewRequest(method, path, nil)
		req.Header.Set("X-Request-Id", "nginxrid")
		h := http.Header{"Content-Type": {"application/json"}}
		return &http.Response{StatusCode: status, Header: h, Body: io.NopCloser(strings.NewReader(body)), Request: req}
	}
	body := `{"code":"plugin_usage_invalid","message":"plugin usage enum is not an allowed value","data":null}`
	r := mk("POST", "/v1/chat/completions", 400, body)
	fixVideoError(r)
	if b, _ := io.ReadAll(r.Body); string(b) != body {
		t.Errorf("non-video path changed: %s", b)
	}
	r = mk("POST", "/v1/video/generations", 400, body)
	r.Header.Set("X-Oneapi-Request-Id", "2026111900001abc")
	fixVideoError(r)
	b, _ := io.ReadAll(r.Body)
	_, e := errObj(t, b)
	if e["request_id"] != "2026111900001abc" || r.Header.Get("Content-Length") == "" {
		t.Errorf("new-api request id should win: %s", b)
	}
	r = mk("GET", "/v1/video/generations/task_x", 200, `{"code":"success"}`)
	fixVideoError(r)
	if b, _ := io.ReadAll(r.Body); string(b) != `{"code":"success"}` {
		t.Errorf("2xx changed: %s", b)
	}
}

func TestWriteAPIError(t *testing.T) {
	req := httptest.NewRequest("POST", "/v1/video/generations", nil)
	req.Header.Set("X-Request-Id", "abc-123")
	w := httptest.NewRecorder()
	writeAPIError(w, req, 400, "InvalidParameter", "resolution", "resolution 取值 \"760p\" 无效", map[string]any{"allowed": []string{"480p"}})
	m, e := errObj(t, w.Body.Bytes())
	if w.Code != 400 || e["param"] != "resolution" || e["request_id"] != "abc-123" || e["type"] != "invalid_request_error" || m["code"] != "InvalidParameter" {
		t.Errorf("bad body: %s", w.Body.String())
	}
	req.Header.Set("X-Request-Id", "bad id with spaces")
	w = httptest.NewRecorder()
	writeAPIError(w, req, 429, "x", "", "y", nil)
	_, e = errObj(t, w.Body.Bytes())
	if _, has := e["request_id"]; has || e["type"] != "rate_limit_error" || w.Header().Get("Retry-After") != "3" {
		t.Errorf("bad 429: %s", w.Body.String())
	}
}

func TestInferParamWhitelist(t *testing.T) {
	for msg, want := range map[string]string{
		"Invalid parameter in request body":                                              "",
		"the parameter is required":                                                      "",
		"parameter value out of range":                                                   "",
		"the parameter ratio specified in the request is invalid":                        "ratio",
		"Invalid request parameter resolution: 4K is not supported":                      "resolution",
		"The parameter `content[1].image_url.url` specified in the request is not valid": "content[1].image_url.url",
		"The parameters `ratio` and `duration` specified in the request are not valid":   "ratio",
		"The parameter `a b` is odd":                                                     "",
	} {
		if got := inferParam("", msg); got != want {
			t.Errorf("inferParam(%q) = %q want %q", msg, got, want)
		}
	}
}

func TestFixVideoErrorLargeBodyPassthrough(t *testing.T) {
	big := `{"code":"x","message":"` + strings.Repeat("a", 1<<20+500) + `"}`
	req := httptest.NewRequest("POST", "/v1/video/generations", nil)
	r := &http.Response{StatusCode: 400, Header: http.Header{"Content-Type": {"application/json"}}, Body: io.NopCloser(strings.NewReader(big)), Request: req}
	fixVideoError(r)
	if b, _ := io.ReadAll(r.Body); string(b) != big {
		t.Errorf("large body truncated: got %d bytes want %d", len(b), len(big))
	}
}

func TestRejectVideoPathUnified(t *testing.T) {
	req := httptest.NewRequest("POST", "/v1/video/generations", nil)
	req.Header.Set("X-Request-Id", "r1")
	w := httptest.NewRecorder()
	reject(w, req, "busy")
	_, e := errObj(t, w.Body.Bytes())
	if w.Code != 429 || e["code"] != "concurrency_limited_by_balance" || e["request_id"] != "r1" {
		t.Errorf("bad: %s", w.Body.String())
	}
	req = httptest.NewRequest("POST", "/v1/chat/completions", nil)
	w = httptest.NewRecorder()
	reject(w, req, "busy")
	if !strings.Contains(w.Body.String(), `"type":"error"`) {
		t.Errorf("non-video keeps old shape: %s", w.Body.String())
	}
}

func TestVideoErrorHint(t *testing.T) {
	cases := []struct{ name, body, want string }{
		{"参考视频超时长 code",
			`{"error":{"code":"video_reference_duration_exceeded","message":"Reference video duration (18.500 seconds) exceeds the 15-second limit. Trim the video and try again."}}`,
			"参考视频总时长超过上限"},
		{"参考视频总时长 15.2s 文案",
			`{"error":{"code":"InvalidParameter","message":"The parameter content specified in the request is not valid: the parameter video total duration (seconds) specified in the request must be less than or equal to 15.2 for model doubao-seedance-2-0 in r2v."}}`,
			"参考视频总时长超过上限"},
		{"输出审核/版权",
			`{"error":{"code":"OutputVideoSensitiveContentDetected.PolicyViolation","message":"The request failed because the output video may contain sensitive information."}}`,
			"上游内容审核未通过"},
		{"首帧比例",
			`{"error":{"code":"InvalidParameter","message":"The parameter ratio specified in the request is not valid. For first-frame or first-last-frame generation, the output ratio follows the first-frame image. Request id: x"}}`,
			"ratio"},
		{"无关错误不加 hint",
			`{"error":{"code":"insufficient_user_quota","message":"预扣费额度失败"}}`,
			""},
	}
	for _, c := range cases {
		out, ok := unifyVideoError([]byte(c.body), 400, "rid-1")
		if !ok {
			t.Fatalf("%s: not unified", c.name)
		}
		_, e := errObj(t, out)
		h, _ := e["hint"].(string)
		if c.want == "" && h != "" {
			t.Errorf("%s: unexpected hint %q", c.name, h)
		}
		if c.want != "" && !strings.Contains(h, c.want) {
			t.Errorf("%s: hint=%q want contains %q", c.name, h, c.want)
		}
	}
}
