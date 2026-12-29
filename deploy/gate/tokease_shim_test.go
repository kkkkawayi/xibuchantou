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

func TestTokeaseModelBase(t *testing.T) {
	cases := map[string]string{
		"Seedance 2.0/fp2":            "Seedance 2.0",
		"Seedance 2.0/fp2~agent":      "Seedance 2.0",
		"seedance2.5/sy":              "seedance2.5",
		"seedance2.0-mini":            "seedance2.0-mini",
		"seedance2.0-mini/ly2":        "seedance2.0-mini",
		"seedance2.0-fast/sl5":        "seedance2.0-fast",
		"seedance-2-5-flash/fl~agent": "seedance-2-5-flash",
	}
	for in, want := range cases {
		if got := tokeaseModelBase(in); got != want {
			t.Errorf("tokeaseModelBase(%q)=%q want %q", in, got, want)
		}
	}
}

func TestTokeaseShimChatTestSuccess(t *testing.T) {
	var gotPath, gotAuth string
	var postTasks int
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotPath = r.URL.Path
		gotAuth = r.Header.Get("Authorization")
		if r.URL.Path == "/api/v3/contents/generations/tasks" {
			postTasks++
		}
		w.Header().Set("Content-Type", "application/json")
		io.WriteString(w, `{"object":"list","data":[{"id":"Seedance 2.0"},{"id":"seedance2.0-mini"},{"id":"deepseek-v4-flash"}]}`)
	}))
	defer up.Close()
	tu, _ := url.Parse(up.URL)

	body := `{"model":"Seedance 2.0/fp2~agent","messages":[{"role":"user","content":"hi"}],"stream":false}`
	req := httptest.NewRequest(http.MethodPost, "/api/v3/chat/completions", strings.NewReader(body))
	req.Header.Set("Authorization", "Bearer sk-tokease-test")
	w := httptest.NewRecorder()
	if !tokeaseHandleChatTest(w, req, tu) {
		t.Fatal("should intercept")
	}
	if gotPath != "/v1/models" || gotAuth != "Bearer sk-tokease-test" || postTasks != 0 {
		t.Fatalf("probe path/auth/posts = %q %q %d", gotPath, gotAuth, postTasks)
	}
	if w.Code != http.StatusOK {
		t.Fatalf("status = %d body=%s", w.Code, w.Body.String())
	}
	var resp struct {
		Object  string `json:"object"`
		Model   string `json:"model"`
		Choices []struct {
			Message struct {
				Content string `json:"content"`
			} `json:"message"`
		} `json:"choices"`
	}
	if err := json.Unmarshal(w.Body.Bytes(), &resp); err != nil || resp.Object != "chat.completion" || len(resp.Choices) != 1 ||
		resp.Choices[0].Message.Content != "ok" {
		t.Fatalf("bad response: %v %s", err, w.Body.String())
	}
}

func TestTokeaseShimChatTestStream(t *testing.T) {
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		io.WriteString(w, `{"data":[{"id":"seedance2.0-mini"}]}`)
	}))
	defer up.Close()
	tu, _ := url.Parse(up.URL)
	req := httptest.NewRequest(http.MethodPost, "/api/v3/chat/completions",
		strings.NewReader(`{"model":"seedance2.0-mini/ly2","messages":[{"role":"user","content":"hi"}],"stream":true}`))
	w := httptest.NewRecorder()
	if !tokeaseHandleChatTest(w, req, tu) {
		t.Fatal("should intercept")
	}
	s := w.Body.String()
	if w.Code != 200 || !strings.Contains(s, "chat.completion.chunk") || !strings.HasSuffix(s, "data: [DONE]\n\n") {
		t.Fatalf("bad sse: %d %s", w.Code, s)
	}
}

func TestTokeaseShimChatTestMissingBaseModel(t *testing.T) {
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		io.WriteString(w, `{"data":[{"id":"deepseek-v4-flash"}]}`)
	}))
	defer up.Close()
	tu, _ := url.Parse(up.URL)
	req := httptest.NewRequest(http.MethodPost, "/api/v3/chat/completions",
		strings.NewReader(`{"model":"Seedance 9.9/nope","messages":[{"role":"user","content":"hi"}]}`))
	w := httptest.NewRecorder()
	if !tokeaseHandleChatTest(w, req, tu) {
		t.Fatal("should intercept")
	}
	if w.Code != http.StatusNotFound || !strings.Contains(w.Body.String(), "model_not_found") || !strings.Contains(w.Body.String(), "Seedance 9.9") {
		t.Fatalf("status/body = %d %s", w.Code, w.Body.String())
	}
}

func TestTokeaseShimChatTestBadKey(t *testing.T) {
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusUnauthorized)
		io.WriteString(w, `{"error":{"message":"无效的令牌","type":"authentication_error"}}`)
	}))
	defer up.Close()
	tu, _ := url.Parse(up.URL)
	req := httptest.NewRequest(http.MethodPost, "/api/v3/chat/completions",
		strings.NewReader(`{"model":"seedance2.0-mini","messages":[{"role":"user","content":"hi"}]}`))
	req.Header.Set("Authorization", "Bearer sk-bad-key")
	w := httptest.NewRecorder()
	if !tokeaseHandleChatTest(w, req, tu) {
		t.Fatal("should intercept")
	}
	if w.Code != http.StatusUnauthorized || !strings.Contains(w.Body.String(), "无效的令牌") {
		t.Fatalf("status/body = %d %s", w.Code, w.Body.String())
	}
}

func TestTokeaseShimPassThrough(t *testing.T) {
	var gotPath, gotHost, gotAuth, gotBody string
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotPath, gotHost, gotAuth = r.URL.Path, r.Host, r.Header.Get("Authorization")
		b, _ := io.ReadAll(r.Body)
		gotBody = string(b)
		w.Header().Set("Content-Type", "application/json")
		io.WriteString(w, `{"id":"cgt-1"}`)
	}))
	defer up.Close()
	tu, _ := url.Parse(up.URL)
	h := newTokeaseShim(tu)
	body := `{"model":"seedance2.0-mini","content":[{"type":"text","text":"x"}],"resolution":"480p","duration":4}`
	req := httptest.NewRequest(http.MethodPost, "/api/v3/contents/generations/tasks", strings.NewReader(body))
	req.Header.Set("Authorization", "Bearer sk-t")
	w := httptest.NewRecorder()
	h.ServeHTTP(w, req)
	if w.Code != 200 || !strings.Contains(w.Body.String(), "cgt-1") {
		t.Fatalf("status/body = %d %s", w.Code, w.Body.String())
	}
	if gotPath != "/api/v3/contents/generations/tasks" || gotAuth != "Bearer sk-t" || gotBody != body {
		t.Fatalf("proxied %q %q %q", gotPath, gotAuth, gotBody)
	}
	if gotHost != tu.Host {
		t.Fatalf("host = %q want %q", gotHost, tu.Host)
	}
}

func TestTokeaseShimNonSeedancePassThrough(t *testing.T) {
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		t.Errorf("should not call upstream models API")
	}))
	defer up.Close()
	tu, _ := url.Parse(up.URL)
	body := `{"model":"deepseek-v4-flash","messages":[{"role":"user","content":"hi"}]}`
	req := httptest.NewRequest(http.MethodPost, "/api/v3/chat/completions", bytes.NewBufferString(body))
	w := httptest.NewRecorder()
	if tokeaseHandleChatTest(w, req, tu) {
		t.Fatal("non-seedance model must not be intercepted")
	}
	got, _ := io.ReadAll(req.Body)
	if string(got) != body {
		t.Fatalf("body not restored: %q", got)
	}
}
