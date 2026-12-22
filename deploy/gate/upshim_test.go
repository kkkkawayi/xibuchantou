package main

import (
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
)

func TestUpShim(t *testing.T) {
	var gotHost, gotXFF, gotAuth string
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotHost, gotXFF, gotAuth = r.Host, r.Header.Get("X-Forwarded-For"), r.Header.Get("Authorization")
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/api/v3/contents/generations/tasks/cgt-failed":
			w.WriteHeader(502)
			io.WriteString(w, `{"id":"cgt-failed","status":"failed","error":{"code":"OutputVideoSensitiveContentDetected.PolicyViolation","message":"copyright"}}`)
		case "/api/v3/contents/generations/tasks/cgt-bad":
			w.WriteHeader(400)
			io.WriteString(w, `{"id":"cgt-bad","status":"failed","error":{"code":"InvalidParameter.TaskTypeConstraint","message":"x"}}`)
		case "/api/v3/contents/generations/tasks/cgt-running":
			w.WriteHeader(503)
			io.WriteString(w, `{"id":"cgt-running","status":"running"}`)
		case "/api/v3/contents/generations/tasks/cgt-gone":
			w.WriteHeader(404)
			io.WriteString(w, `{"error":{"code":"ResourceNotFound","message":"no such task"}}`)
		case "/api/v3/contents/generations/tasks":
			w.WriteHeader(400)
			io.WriteString(w, `{"id":"x","status":"failed"}`)
		default:
			w.WriteHeader(200)
			io.WriteString(w, `{"ok":true}`)
		}
	}))
	defer up.Close()
	target, _ := url.Parse(up.URL)
	shim := httptest.NewServer(newUpShim(target))
	defer shim.Close()

	cases := []struct {
		method, path string
		want         int
		bodyPart     string
	}{
		{"GET", "/api/v3/contents/generations/tasks/cgt-failed", 200, "OutputVideoSensitiveContentDetected"},
		{"GET", "/api/v3/contents/generations/tasks/cgt-bad", 200, "TaskTypeConstraint"},
		{"GET", "/api/v3/contents/generations/tasks/cgt-running", 503, `"running"`}, // 没结束：照旧交给 new-api 重试
		{"GET", "/api/v3/contents/generations/tasks/cgt-gone", 404, "ResourceNotFound"},
		{"POST", "/api/v3/contents/generations/tasks", 400, `"failed"`}, // 提交报错一字不改
		{"GET", "/v1/models", 200, `"ok"`},
	}
	for _, c := range cases {
		req, _ := http.NewRequest(c.method, shim.URL+c.path, strings.NewReader(""))
		req.Header.Set("Authorization", "Bearer k1")
		resp, err := http.DefaultClient.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		b, _ := io.ReadAll(resp.Body)
		resp.Body.Close()
		if resp.StatusCode != c.want || !strings.Contains(string(b), c.bodyPart) {
			t.Errorf("%s %s: got %d %s", c.method, c.path, resp.StatusCode, b)
		}
		if c.want == 200 && strings.Contains(c.path, "cgt-failed") && resp.Header.Get("X-Relay-Upstream-Status") != "502" {
			t.Errorf("missing X-Relay-Upstream-Status: %v", resp.Header)
		}
	}
	if gotHost != target.Host || gotXFF != "" || gotAuth != "Bearer k1" {
		t.Errorf("forwarded host=%q xff=%q auth=%q", gotHost, gotXFF, gotAuth)
	}
}
