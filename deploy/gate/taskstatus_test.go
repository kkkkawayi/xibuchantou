package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"testing"
)

func TestFixTaskStatus(t *testing.T) {
	// new-api TaskDto：status 在 data 层、排在任务原始数据 data.data 之前
	notStart := `{"code":"success","message":"","data":{"id":187,"task_id":"task_abc","platform":"45","status":"NOT_START","fail_reason":"","progress":"0%","data":{"id":"cgt-1"}}}`
	cases := []struct {
		name, method, path, in, want string
	}{
		{"generic NOT_START", "GET", "/v1/video/generations/task_abc", notStart,
			`{"code":"success","message":"","data":{"id":187,"task_id":"task_abc","platform":"45","status":"SUBMITTED","fail_reason":"","progress":"0%","data":{"id":"cgt-1"}}}`},
		{"generic spaced", "GET", "/v1/video/generations/task_abc", `{"data": {"status" : "NOT_START"}}`, `{"data": {"status":"SUBMITTED"}}`},
		{"generic queued untouched", "GET", "/v1/video/generations/task_abc", `{"data":{"status":"QUEUED"}}`, `{"data":{"status":"QUEUED"}}`},
		{"generic top-level only untouched", "GET", "/v1/video/generations/task_abc", `{"status":"NOT_START"}`, `{"status":"NOT_START"}`},
		{"openai unknown", "GET", "/v1/videos/task_abc", `{"id":"task_abc","object":"video","status":"unknown","progress":0}`,
			`{"id":"task_abc","object":"video","status":"queued","progress":0}`},
		{"openai not_start", "GET", "/v1/videos/task_abc", `{"id":"task_abc","status":"NOT_START"}`, `{"id":"task_abc","status":"queued"}`},
		{"openai completed untouched", "GET", "/v1/videos/task_abc", `{"status":"completed"}`, `{"status":"completed"}`},
		{"content download untouched", "GET", "/v1/videos/task_abc/content", `{"status":"unknown"}`, `{"status":"unknown"}`},
		{"submit untouched", "POST", "/v1/video/generations", `{"data":{"status":"NOT_START"}}`, `{"data":{"status":"NOT_START"}}`},
		{"list prefix untouched", "GET", "/v1/video/generations/", `{"data":{"status":"NOT_START"}}`, `{"data":{"status":"NOT_START"}}`},
		{"bad json untouched", "GET", "/v1/video/generations/task_abc", `{"data":{"status":"NOT_START"`, `{"data":{"status":"NOT_START"`},
	}
	for _, c := range cases {
		if got := string(fixTaskStatus(c.method, c.path, []byte(c.in))); got != c.want {
			t.Errorf("%s: got %s, want %s", c.name, got, c.want)
		}
	}
}

func TestAddUpstreamIDFixesStatus(t *testing.T) {
	mon := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		json.NewEncoder(w).Encode(map[string]any{"map": map[string]string{"task_abc": "cgt-20261120-x1"}})
	}))
	defer mon.Close()
	g := &gate{taskBaseURL: mon.URL + "/internal"}
	run := func(method, path, body string) (string, *http.Response) {
		u, _ := url.Parse("http://x" + path)
		req := (&http.Request{Method: method, URL: u}).WithContext(context.Background())
		h := http.Header{}
		h.Set("Content-Type", "application/json; charset=utf-8")
		resp := &http.Response{StatusCode: 200, Header: h, Request: req, Body: io.NopCloser(bytes.NewReader([]byte(body)))}
		g.addUpstreamID(resp)
		b, _ := io.ReadAll(resp.Body)
		return string(b), resp
	}
	got, resp := run("GET", "/v1/video/generations/task_abc", `{"code":"success","data":{"task_id":"task_abc","status":"NOT_START"}}`)
	if got != `{"code":"success","data":{"status":"SUBMITTED","status_text":"排队中：任务已提交、等待上游开始生成，请继续轮询","task_id":"task_abc"},"upstream_task_id":"cgt-20261120-x1"}` ||
		resp.ContentLength != int64(len(got)) {
		t.Fatal(got)
	}
	// /v1/videos/{id} 只改状态，不额外补 upstream_task_id（保持原行为）
	got, resp = run("GET", "/v1/videos/task_abc", `{"id":"task_abc","status":"unknown"}`)
	if got != `{"id":"task_abc","status":"queued","status_text":"排队中：任务已提交、等待上游开始生成，请继续轮询"}` || resp.ContentLength != int64(len(got)) {
		t.Fatal(got)
	}
	got, _ = run("GET", "/v1/videos/task_abc", `{"id":"task_abc","status":"in_progress"}`)
	if got != `{"id":"task_abc","status":"in_progress","status_text":"生成中：上游正在生成视频，请继续轮询（一般 1–3 分钟）"}` {
		t.Fatal(got)
	}
}
