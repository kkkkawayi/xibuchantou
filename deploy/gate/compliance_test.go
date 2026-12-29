package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestExtractPromptText(t *testing.T) {
	cases := []struct {
		name string
		body string
		want string
	}{
		{"video generations", `{"model":"m","prompt":"天台上的人看着城市","metadata":{}}`, "天台上的人看着城市"},
		{"videos input.prompt", `{"model":"m","input":{"prompt":"一只猫在草地上"}}`, "一只猫在草地上"},
		{"videos prompt", `{"model":"m","prompt":"一只猫" }`, "一只猫"},
		{"native content", `{"model":"m","content":[{"type":"text","text":"第一段"},{"type":"image_url"},{"type":"text","text":"第二段"}]}`, "第一段\n第二段"},
		{"no prompt", `{"model":"m","metadata":{"x":1}}`, ""},
		{"not json", `hello`, ""},
	}
	for _, c := range cases {
		if got := extractPromptText([]byte(c.body)); got != c.want {
			t.Errorf("%s: got %q want %q", c.name, got, c.want)
		}
	}
}

func TestPromptContext(t *testing.T) {
	r := httptest.NewRequest("POST", "/v1/video/generations", strings.NewReader(`{"prompt":"abc"}`))
	setPromptContext(r, []byte(`{"prompt":"abc"}`))
	if got := promptFromContext(r.Context()); got != "abc" {
		t.Fatalf("ctx prompt=%q", got)
	}
	// 第二次调用不覆盖（与注释一致）
	setPromptContext(r, []byte(`{"prompt":"def"}`))
	if got := promptFromContext(r.Context()); got != "abc" {
		t.Fatalf("ctx prompt overwritten=%q", got)
	}
}

func TestAddComplianceSuggestion(t *testing.T) {
	old := complianceSuggestURL
	defer func() { complianceSuggestURL = old }()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var b struct{ Prompt string `json:"prompt"` }
		_ = json.NewDecoder(r.Body).Decode(&b)
		w.Header().Set("Content-Type", "application/json")
		if b.Prompt == "蜘蛛侠在天台" {
			_, _ = w.Write([]byte(`{"success":true,"changed":true,"suggested_prompt":"原创英雄在天台"}`))
			return
		}
		_, _ = w.Write([]byte(`{"success":true,"changed":false,"suggested_prompt":""}`))
	}))
	defer srv.Close()
	complianceSuggestURL = srv.URL

	body := apiErrorBody(400, "InputTextSensitiveContentDetected", "", "The input text may contain sensitive information", "rid1", map[string]any{"hint": "h"})
	nb := addComplianceSuggestion(body, "蜘蛛侠在天台")
	var out map[string]any
	if err := json.Unmarshal(nb, &out); err != nil {
		t.Fatalf("bad json: %v %s", err, nb)
	}
	e, _ := out["error"].(map[string]any)
	if e["suggested_prompt"] != "原创英雄在天台" {
		t.Errorf("suggested_prompt=%v", e["suggested_prompt"])
	}
	comp, _ := e["compliance"].(map[string]any)
	if comp == nil || comp["changed"] != true || !strings.Contains(comp["api"].(string), "/public/compliance/check") {
		t.Errorf("compliance=%v", e["compliance"])
	}

	// 非敏感错误不动
	body2 := apiErrorBody(400, "InvalidParameter", "resolution", "bad resolution", "rid2", nil)
	if got := addComplianceSuggestion(body2, "蜘蛛侠在天台"); string(got) != string(body2) {
		t.Errorf("non-sensitive error was modified: %s", got)
	}

	// 没有建议时也有工具指引
	body3 := apiErrorBody(400, "TaskFailed", "", "the output video may be related to copyright restrictions", "rid3", nil)
	nb3 := addComplianceSuggestion(body3, "一只猫")
	var out3 map[string]any
	if err := json.Unmarshal(nb3, &out3); err != nil {
		t.Fatalf("bad json3: %v", err)
	}
	e3, _ := out3["error"].(map[string]any)
	if _, has := e3["suggested_prompt"]; has {
		t.Errorf("unexpected suggested_prompt without change")
	}
	comp3, _ := e3["compliance"].(map[string]any)
	if comp3 == nil || comp3["changed"] == true {
		t.Errorf("compliance3=%v", e3["compliance"])
	}
}

func TestAddAsyncComplianceHint(t *testing.T) {
	body := []byte(`{"code":"success","data":{"task_id":"t1","status":"FAILURE","error":{"code":"TaskFailed","message":"The request failed because the output video may be related to copyright restrictions."}}}`)
	nb := addAsyncComplianceHint(body)
	var out map[string]any
	if err := json.Unmarshal(nb, &out); err != nil {
		t.Fatalf("bad json: %v", err)
	}
	d := out["data"].(map[string]any)
	e := d["error"].(map[string]any)
	comp, _ := e["compliance"].(map[string]any)
	if comp == nil || !strings.Contains(comp["tool"].(string), "/market/compliance.html") {
		t.Fatalf("compliance missing: %v", e)
	}
	// 已经有过就不再重复改
	if string(addAsyncComplianceHint(nb)) != string(nb) {
		t.Fatalf("should be idempotent")
	}
	// 非敏感失败不改
	plain := []byte(`{"code":"success","data":{"task_id":"t1","status":"FAILURE","error":{"code":"TaskFailed","message":"bad ratio"}}}`)
	if string(addAsyncComplianceHint(plain)) != string(plain) {
		t.Fatalf("non-sensitive failure modified")
	}
}
