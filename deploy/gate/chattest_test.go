package main

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
)

func TestShimVideoUpstreamModel(t *testing.T) {
	for _, m := range []string{
		"doubao-seedance-2-0-ndyjy4",
		"doubao-seedance-2-5-ndyjy4",
		"doubao-seedance-2-0-mini-ndyjy4",
		"doubao-seedance-2-0-fast-ndyjy4",
		"doubao-seedance-2-5-flash-ndyjy4",
		"doubao-seedance-2-0-s1-nd",
		"doubao-seedance-2-5-s1-nd",
		"doubao-seedance-2-0-260128",
		"doubao-seedance-x-ndyjy4-extra",
	} {
		if !shimVideoUpstreamModel(m) {
			t.Errorf("should match %s", m)
		}
	}
	for _, m := range []string{
		"deepseek-v4-flash",
		"seedance2.0-mini",
		"Seedance 2.0/bc1",
		"",
	} {
		if shimVideoUpstreamModel(m) {
			t.Errorf("should not match %q", m)
		}
	}
}

func TestShimChatProbeRejected(t *testing.T) {
	cases := []struct {
		status int
		body   string
		want   bool
	}{
		{http.StatusBadRequest, `{"error":{"code":"InvalidParameter","message":"bad duration"}}`, true},
		{http.StatusBadRequest, `{"code":"BAD_REQUEST","error":{"code":"BAD_REQUEST","message":"Invalid request parameter ` + "`duration`" + `: expected -1 or an integer of at least 4."}}`, true},
		{http.StatusBadRequest, `{"error":{"code":"Invalid request parameter ratio"}}`, true},
		{http.StatusBadRequest, `{"code":"BAD_REQUEST","error":{"code":"BAD_REQUEST","message":"Invalid request parameter ` + "`model`" + `: not found"}}`, false},
		{http.StatusBadRequest, `{"code":"BAD_REQUEST","message":"other bad request"}`, false},
		{http.StatusBadRequest, `{"error":{"code":"SomethingElse","message":"bad"}}`, false},
		{http.StatusForbidden, `{"error":{"code":"InvalidParameter"}}`, false},
		{http.StatusNotFound, `{"error":{"code":"InvalidEndpointOrModel.NotFound"}}`, false},
	}
	for _, c := range cases {
		if got := shimChatProbeRejected(c.status, []byte(c.body)); got != c.want {
			t.Errorf("shimChatProbeRejected(%d, %s) = %v, want %v", c.status, c.body, got, c.want)
		}
	}
}

func TestShimChatTestPGroupSuccess(t *testing.T) {
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusBadRequest)
		w.Write([]byte(`{"code":"BAD_REQUEST","data":null,"error":{"code":"BAD_REQUEST","message":"Invalid request parameter duration: expected -1 or an integer of at least 4.","request_id":"r1"}}`))
	}))
	defer up.Close()
	tu, _ := url.Parse(up.URL)
	body := `{"model":"doubao-seedance-2-0-s1-nd","messages":[{"role":"user","content":"hi"}],"stream":false}`
	req := httptest.NewRequest(http.MethodPost, "/api/v3/chat/completions", strings.NewReader(body))
	w := httptest.NewRecorder()
	if !shimHandleChatTest(w, req, tu) {
		t.Fatal("should intercept p-group model")
	}
	if w.Code != http.StatusOK || !strings.Contains(w.Body.String(), `"model":"doubao-seedance-2-0-s1-nd"`) {
		t.Fatalf("status/body = %d %s", w.Code, w.Body.String())
	}
}

func TestShimChatTest26Uses720p(t *testing.T) {
	var gotBody string
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		b, _ := io.ReadAll(r.Body)
		gotBody = string(b)
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusBadRequest)
		w.Write([]byte(`{"error":{"code":"InvalidParameter","message":"the parameter ratio specified in the request is not valid for model doubao-seedance-2-6 in t2v; received: \"7:3\""}}`))
	}))
	defer up.Close()
	tu, _ := url.Parse(up.URL)
	body := `{"model":"doubao-seedance-2-6-nd","messages":[{"role":"user","content":"hi"}],"stream":false}`
	req := httptest.NewRequest(http.MethodPost, "/api/v3/chat/completions", strings.NewReader(body))
	req.Header.Set("Content-Type", "application/json")
	w := httptest.NewRecorder()
	if !shimHandleChatTest(w, req, tu) {
		t.Fatal("should intercept")
	}
	if !strings.Contains(gotBody, `"resolution":"720p"`) || !strings.Contains(gotBody, `"ratio":"7:3"`) || !strings.Contains(gotBody, `"duration":2`) {
		t.Fatalf("probe body = %s", gotBody)
	}
	if w.Code != http.StatusOK {
		t.Fatalf("status = %d body=%s", w.Code, w.Body.String())
	}
}

func TestShimChatTestSuccess(t *testing.T) {
	var gotPath, gotAuth, gotBody string
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotPath = r.URL.Path
		gotAuth = r.Header.Get("Authorization")
		b, _ := io.ReadAll(r.Body)
		gotBody = string(b)
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusBadRequest)
		w.Write([]byte(`{"error":{"code":"InvalidParameter","message":"the parameter duration specified in the request is not valid","param":"","type":"BadRequest"}}`))
	}))
	defer up.Close()
	tu, _ := url.Parse(up.URL)

	body := `{"model":"doubao-seedance-2-0-mini-ndyjy4","messages":[{"role":"user","content":"hi"}],"stream":false}`
	req := httptest.NewRequest(http.MethodPost, "/api/v3/chat/completions", strings.NewReader(body))
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Authorization", "Bearer sk-test")
	w := httptest.NewRecorder()
	if !shimHandleChatTest(w, req, tu) {
		t.Fatal("should intercept")
	}
	if gotPath != "/api/v3/contents/generations/tasks" || gotAuth != "Bearer sk-test" {
		t.Fatalf("probe path/auth = %q %q", gotPath, gotAuth)
	}
	if !strings.Contains(gotBody, `"resolution":"480p"`) || !strings.Contains(gotBody, `"ratio":"7:3"`) || !strings.Contains(gotBody, `"duration":2`) ||
		!strings.Contains(gotBody, `"model":"doubao-seedance-2-0-mini-ndyjy4"`) {
		t.Fatalf("probe body = %s", gotBody)
	}
	if w.Code != http.StatusOK {
		t.Fatalf("status = %d body=%s", w.Code, w.Body.String())
	}
	var resp struct {
		Object  string `json:"object"`
		Model   string `json:"model"`
		Choices []struct {
			Message struct {
				Role    string `json:"role"`
				Content string `json:"content"`
			} `json:"message"`
			FinishReason string `json:"finish_reason"`
		} `json:"choices"`
		Usage struct {
			TotalTokens int `json:"total_tokens"`
		} `json:"usage"`
	}
	if err := json.Unmarshal(w.Body.Bytes(), &resp); err != nil {
		t.Fatalf("bad json: %v %s", err, w.Body.String())
	}
	if resp.Object != "chat.completion" || resp.Model != "doubao-seedance-2-0-mini-ndyjy4" || len(resp.Choices) != 1 ||
		resp.Choices[0].Message.Content != "ok" || resp.Usage.TotalTokens == 0 {
		t.Fatalf("unexpected response: %+v", resp)
	}
}

func TestShimChatTestStream(t *testing.T) {
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusBadRequest)
		w.Write([]byte(`{"error":{"code":"InvalidParameter","message":"bad duration"}}`))
	}))
	defer up.Close()
	tu, _ := url.Parse(up.URL)
	body := `{"model":"doubao-seedance-2-5-ndyjy4","messages":[{"role":"user","content":"hi"}],"stream":true}`
	req := httptest.NewRequest(http.MethodPost, "/api/v3/chat/completions", strings.NewReader(body))
	w := httptest.NewRecorder()
	if !shimHandleChatTest(w, req, tu) {
		t.Fatal("should intercept")
	}
	if w.Code != http.StatusOK || !strings.Contains(w.Header().Get("Content-Type"), "text/event-stream") {
		t.Fatalf("status/ct = %d %q", w.Code, w.Header().Get("Content-Type"))
	}
	s := w.Body.String()
	if !strings.Contains(s, "chat.completion.chunk") || !strings.Contains(s, `"finish_reason":"stop"`) ||
		!strings.Contains(s, `"usage"`) || !strings.HasSuffix(s, "data: [DONE]\n\n") {
		t.Fatalf("bad sse: %s", s)
	}
}

func TestShimChatTestPassThroughErrors(t *testing.T) {
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusForbidden)
		w.Write([]byte(`{"error":{"code":"AccessDenied","message":"model not ordered"}}`))
	}))
	defer up.Close()
	tu, _ := url.Parse(up.URL)
	body := `{"model":"doubao-seedance-2-0-ndyjy4","messages":[{"role":"user","content":"hi"}]}`
	req := httptest.NewRequest(http.MethodPost, "/api/v3/chat/completions", strings.NewReader(body))
	w := httptest.NewRecorder()
	if !shimHandleChatTest(w, req, tu) {
		t.Fatal("should intercept")
	}
	if w.Code != http.StatusForbidden || !strings.Contains(w.Body.String(), "model not ordered") {
		t.Fatalf("status/body = %d %s", w.Code, w.Body.String())
	}
}

func TestShimChatTestNonVideoPassThrough(t *testing.T) {
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		t.Error("should not call upstream")
	}))
	defer up.Close()
	tu, _ := url.Parse(up.URL)
	body := `{"model":"deepseek-v4-flash","messages":[{"role":"user","content":"hi"}]}`
	req := httptest.NewRequest(http.MethodPost, "/api/v3/chat/completions", strings.NewReader(body))
	w := httptest.NewRecorder()
	if shimHandleChatTest(w, req, tu) {
		t.Fatal("non-video model must not be intercepted")
	}
	got, _ := io.ReadAll(req.Body)
	if string(got) != body {
		t.Fatalf("body not restored: %q", got)
	}
}

func TestShimChatTestUnexpected200(t *testing.T) {
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusOK)
		w.Write([]byte(`{"id":"cgt-xxx"}`))
	}))
	defer up.Close()
	tu, _ := url.Parse(up.URL)
	req := httptest.NewRequest(http.MethodPost, "/api/v3/chat/completions",
		bytes.NewReader([]byte(`{"model":"doubao-seedance-2-0-ndyjy4","messages":[{"role":"user","content":"hi"}]}`)))
	w := httptest.NewRecorder()
	if !shimHandleChatTest(w, req, tu) {
		t.Fatal("should intercept")
	}
	if w.Code != http.StatusBadGateway || !strings.Contains(w.Body.String(), "probe_unexpected") {
		t.Fatalf("status/body = %d %s", w.Code, w.Body.String())
	}
}
