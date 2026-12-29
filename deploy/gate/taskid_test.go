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

func TestAddTopLevel(t *testing.T) {
	got := string(addTopLevel([]byte(`{"id":"task_a","status":"queued"}`), "upstream_task_id", "cgt-1"))
	if got != `{"id":"task_a","status":"queued","upstream_task_id":"cgt-1"}` {
		t.Fatal(got)
	}
	if got := string(addTopLevel([]byte("{}\n"), "k", "v")); got != `{"k":"v"}` {
		t.Fatal(got)
	}
	if got := string(addTopLevel([]byte(`[1]`), "k", "v")); got != `[1]` {
		t.Fatal(got)
	}
	if got := string(addTopLevel([]byte(`{"upstream_task_id":"x"}`), "upstream_task_id", "v")); got != `{"upstream_task_id":"x"}` {
		t.Fatal("must not duplicate:", got)
	}
}

func TestTaskIDFromBody(t *testing.T) {
	cases := map[string]string{
		`{"id":"task_abc","status":"queued"}`:             "task_abc",
		`{"task_id":"task_x1","id":"other"}`:              "task_x1",
		`{"code":"success","data":{"task_id":"task_q9"}}`: "task_q9",
		`{"id":"chatcmpl-1"}`:                             "",
		`{"data":{"task_id":"task_bad'"}}`:                "",
	}
	for in, want := range cases {
		if got := taskIDFromBody([]byte(in)); got != want {
			t.Fatalf("%s → %q, want %q", in, got, want)
		}
	}
}

func TestAddUpstreamIDAndLocalID(t *testing.T) {
	mon := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/internal/task-upstream":
			json.NewEncoder(w).Encode(map[string]any{"map": map[string]string{"task_abc": "cgt-20261118-z6sjq"}})
		case "/internal/task-local":
			if r.URL.Query().Get("uid") == "14" && r.URL.Query().Get("id") == "cgt-20261118-z6sjq" {
				json.NewEncoder(w).Encode(map[string]any{"task_id": "task_abc"})
			} else {
				json.NewEncoder(w).Encode(map[string]any{"task_id": nil})
			}
		}
	}))
	defer mon.Close()
	g := &gate{taskBaseURL: mon.URL + "/internal"}
	mk := func(method, path, body string) *http.Response {
		u, _ := url.Parse("http://x" + path)
		req := &http.Request{Method: method, URL: u}
		req = req.WithContext(context.Background())
		h := http.Header{}
		h.Set("Content-Type", "application/json")
		return &http.Response{StatusCode: 200, Header: h, Request: req, Body: io.NopCloser(bytes.NewReader([]byte(body)))}
	}
	resp := mk("POST", "/v1/video/generations", `{"id":"task_abc","status":"queued"}`)
	g.addUpstreamID(resp)
	b, _ := io.ReadAll(resp.Body)
	if string(b) != `{"id":"task_abc","status":"queued","status_text":"排队中：任务已提交、等待上游开始生成，请继续轮询","upstream_task_id":"cgt-20261118-z6sjq"}` || resp.ContentLength != int64(len(b)) {
		t.Fatal(string(b))
	}
	resp = mk("GET", "/v1/video/generations/task_abc", `{"code":"success","data":{"task_id":"task_abc"}}`)
	g.addUpstreamID(resp)
	b, _ = io.ReadAll(resp.Body)
	if !bytes.Contains(b, []byte(`"upstream_task_id":"cgt-20261118-z6sjq"}`)) {
		t.Fatal(string(b))
	}
	resp = mk("POST", "/v1/chat/completions", `{"id":"task_abc"}`)
	g.addUpstreamID(resp)
	b, _ = io.ReadAll(resp.Body)
	if string(b) != `{"id":"task_abc"}` {
		t.Fatal("non-video path must be untouched:", string(b))
	}
	if g.localID(context.Background(), 14, "cgt-20261118-z6sjq") != "task_abc" || g.localID(context.Background(), 19, "cgt-20261118-z6sjq") != "" {
		t.Fatal("localID")
	}
	down := &gate{taskBaseURL: "http://127.0.0.1:1/internal"}
	resp = mk("POST", "/v1/video/generations", `{"id":"task_abc"}`)
	down.addUpstreamID(resp)
	b, _ = io.ReadAll(resp.Body)
	if string(b) != `{"id":"task_abc","status_text":"已提交：任务已进入队列（status 原值见 status 字段），请用 GET /v1/video/generations/{id} 轮询；status_text 会从「排队中」变成「生成中」「已完成」或「失败」"}` {
		t.Fatal("monitor down must pass through（提交应答只多加 status_text）:", string(b))
	}
}
