package main

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
	"time"
)

func klingTestGate() *gate {
	g := &gate{
		ttl:        time.Minute,
		maxPerUser: 200,
		estimates:  map[string]float64{"kling-4.5-preview": 1.44},
		estDefault: 0.05,
		aliases:    newAliasTable(""),
	}
	g.keys.Store("testkey", keyInfo{userID: 14, balance: 1e9, group: "default", found: true, fetchedAt: time.Now()})
	return g
}

func TestPrepareKling4Create(t *testing.T) {
	g := klingTestGate()
	body := `{"prompt":"sunrise","settings":{"resolution":"480p","aspect_ratio":"16:9","duration":5,"prompt_mode":"director"},"options":{"external_task_id":"ext-1","watermark_info":{"enabled":false}}}`
	r := httptest.NewRequest(http.MethodPost, "/v1/videos", strings.NewReader(body))
	r.Header.Set("Content-Type", "application/json")
	r.Header.Set("Authorization", "Bearer sk-testkey")
	r.Header.Set(arkNativeHeader, "kling4")
	r.Header.Set(klingOpHeader, "text")
	r.Header.Set(klingModelHeader, "kling-4.5-preview")
	if st, code, msg := g.prepareKling4Create(r); st != 0 {
		t.Fatalf("prepare failed: %d %s %s", st, code, msg)
	}
	var got map[string]any
	b, _ := io.ReadAll(r.Body)
	if json.Unmarshal(b, &got) != nil {
		t.Fatalf("bad body: %s", b)
	}
	if got["model"] != "kling-4.5-preview" || got["_relay_kling_op"] != "text" {
		t.Errorf("injected fields: %s", b)
	}
	st := got["settings"].(map[string]any)
	if st["resolution"] != "480p" || st["prompt_mode"] != "director" || st["duration"].(float64) != 5 {
		t.Errorf("settings lost: %s", b)
	}
	opt := got["options"].(map[string]any)
	if opt["external_task_id"] != "ext-1" {
		t.Errorf("options lost: %s", b)
	}
	meta, ok := r.Context().Value(klingMetaKey{}).(klingTaskMeta)
	if !ok || meta.UserID != 14 || meta.Seconds != 5 || meta.Resolution != "480p" || meta.ExternalID != "ext-1" {
		t.Errorf("meta: %+v", meta)
	}
	// 缺 model / 未知 op
	for _, c := range [][2]string{{"", "text"}, {"kling-4.5-preview", "bogus"}} {
		rr := httptest.NewRequest(http.MethodPost, "/v1/videos", strings.NewReader(`{}`))
		rr.Header.Set(klingOpHeader, c[1])
		rr.Header.Set(klingModelHeader, c[0])
		if st, _, _ := g.prepareKling4Create(rr); st == 0 {
			t.Errorf("should reject %v", c)
		}
	}
}

func TestPrepareKling4DraftMapping(t *testing.T) {
	mon := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/internal/task-upstream-kling" && r.URL.Query().Get("task_id") == "up_999" {
			io.WriteString(w, `{"output_id":"vt_real_1","duration":"8","status":"succeeded"}`)
			return
		}
		if r.URL.Path != "/internal/task-upstream-any" || r.URL.Query().Get("uid") != "14" {
			http.NotFound(w, r)
			return
		}
		io.WriteString(w, `{"map":{"task_abc123":"up_999"}}`)
	}))
	defer mon.Close()
	g := klingTestGate()
	g.taskBaseURL = mon.URL + "/internal"
	g.klingMeta.Store("task_abc123", klingTaskMeta{UserID: 14, Seconds: 8, Resolution: "480p"})
	r := httptest.NewRequest(http.MethodPost, "/v1/videos", strings.NewReader(`{"draft_id":"task_abc123_video_1","options":{"watermark_info":{"enabled":false}}}`))
	r.Header.Set("Content-Type", "application/json")
	r.Header.Set("Authorization", "Bearer sk-testkey")
	r.Header.Set(arkNativeHeader, "kling4")
	r.Header.Set(klingOpHeader, "draft")
	r.Header.Set(klingModelHeader, "kling-4.5-preview")
	if st, code, msg := g.prepareKling4Create(r); st != 0 {
		t.Fatalf("prepare draft failed: %d %s %s", st, code, msg)
	}
	var got map[string]any
	b, _ := io.ReadAll(r.Body)
	_ = json.Unmarshal(b, &got)
	if got["draft_id"] != "vt_real_1" || got["_relay_kling_draft_seconds"].(float64) != 8 || got["_relay_kling_draft_resolution"] != "1080p" {
		t.Errorf("draft rewrite: %s", b)
	}
	// 别人的 / 不存在的样片
	g2 := klingTestGate()
	g2.keys.Store("otherkey", keyInfo{userID: 99, balance: 1e9, group: "default", found: true, fetchedAt: time.Now()})
	g2.taskBaseURL = mon.URL + "/internal"
	r2 := httptest.NewRequest(http.MethodPost, "/v1/videos", strings.NewReader(`{"draft_id":"task_abc123_video_1"}`))
	r2.Header.Set("Content-Type", "application/json")
	r2.Header.Set("Authorization", "Bearer sk-otherkey")
	r2.Header.Set(arkNativeHeader, "kling4")
	r2.Header.Set(klingOpHeader, "draft")
	r2.Header.Set(klingModelHeader, "kling-4.5-preview")
	if st, _, _ := g2.prepareKling4Create(r2); st == 0 {
		t.Error("other user's draft should be rejected")
	}
}

func TestKling4CreateResponse(t *testing.T) {
	g := klingTestGate()
	req := httptest.NewRequest(http.MethodPost, "/v1/videos", nil)
	req.Header.Set(arkNativeHeader, "kling4")
	req = req.WithContext(context.WithValue(req.Context(), klingMetaKey{}, klingTaskMeta{UserID: 14, Seconds: 5, Resolution: "480p", ExternalID: "ext-1"}))
	body := `{"id":"task_site1","object":"video","model":"kling-4.5-preview","status":"queued","progress":0,"created_at":1798000000}`
	resp := &http.Response{StatusCode: 200, Request: req, Header: http.Header{"Content-Type": {"application/json"}, "X-Request-Id": {"rid-1"}},
		Body: io.NopCloser(strings.NewReader(body)), ContentLength: int64(len(body))}
	g.kling4CreateResponse(resp)
	b, _ := io.ReadAll(resp.Body)
	var out map[string]any
	if json.Unmarshal(b, &out) != nil || out["code"].(float64) != 0 {
		t.Fatalf("bad output: %s", b)
	}
	d := out["data"].(map[string]any)
	if d["id"] != "task_site1" || d["status"] != "submitted" || d["external_id"] != "ext-1" || d["create_time"].(float64) != 1798000000000 {
		t.Errorf("data: %s", b)
	}
	if v, ok := g.klingMeta.Load("task_site1"); !ok || v.(klingTaskMeta).Seconds != 5 {
		t.Errorf("meta not stored")
	}
}

func TestFixKlingError(t *testing.T) {
	req := httptest.NewRequest(http.MethodPost, "/v1/videos", nil)
	req.Header.Set(arkNativeHeader, "kling4")
	body := `{"code":"model_not_found","error":{"code":"model_not_found","message":"分组 default 下模型 x 无可用渠道（distributor）","type":"server_error"},"message":"分组 default 下模型 x 无可用渠道（distributor）"}`
	resp := &http.Response{StatusCode: 503, Request: req, Header: http.Header{"Content-Type": {"application/json"}, "X-Request-Id": {"nginx-rid"}},
		Body: io.NopCloser(strings.NewReader(body)), ContentLength: int64(len(body))}
	fixKlingError(resp)
	b, _ := io.ReadAll(resp.Body)
	if resp.StatusCode != 404 || !strings.Contains(string(b), `"code":"model_not_found"`) || !strings.Contains(string(b), `"data":null`) {
		t.Errorf("got %d %s", resp.StatusCode, b)
	}
}

func TestServeKlingTasks(t *testing.T) {
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/videos/task_site1" || r.Header.Get("Authorization") != "Bearer sk-testkey" {
			http.Error(w, `{"error":{"code":"not_found","message":"任务不存在或当前用户无权访问"}}`, 404)
			return
		}
		io.WriteString(w, `{"id":"task_site1","object":"video","model":"kling-4.5-preview","status":"completed","progress":100,"created_at":1798000000,"completed_at":1798000030,"video_url":"https://x/v.mp4"}`)
	}))
	defer up.Close()
	g := klingTestGate()
	target, _ := url.Parse(up.URL)
	g.upstream = target
	g.klingMeta.Store("task_site1", klingTaskMeta{UserID: 14, ExternalID: "ext-1"})
	r := httptest.NewRequest(http.MethodGet, "/v1/videos/tasks?task_ids=task_site1", nil)
	r.Header.Set("Authorization", "Bearer sk-testkey")
	r.Header.Set("X-Request-Id", "nginx-rid")
	r.Header.Set(arkNativeHeader, "kling4-tasks")
	w := httptest.NewRecorder()
	g.serveKlingTasks(w, r)
	if w.Code != 200 {
		t.Fatalf("code=%d body=%s", w.Code, w.Body.String())
	}
	var out struct {
		Code int              `json:"code"`
		Data []map[string]any `json:"data"`
	}
	if json.Unmarshal(w.Body.Bytes(), &out) != nil || out.Code != 0 || len(out.Data) != 1 {
		t.Fatalf("bad out: %s", w.Body.String())
	}
	d := out.Data[0]
	if d["status"] != "succeeded" || d["external_id"] != "ext-1" {
		t.Errorf("entry: %v", d)
	}
	outs := d["outputs"].([]any)
	o := outs[0].(map[string]any)
	if o["id"] != "task_site1_video_1" || o["url"] != "https://x/v.mp4" {
		t.Errorf("output: %v", outs)
	}
	// 400 参数
	for _, q := range []string{"", "?task_ids=", "?task_ids=a&external_task_ids=b", "?external_task_ids=b"} {
		rr := httptest.NewRequest(http.MethodGet, "/v1/videos/tasks"+q, nil)
		rr.Header.Set("Authorization", "Bearer sk-testkey")
		rr.Header.Set(arkNativeHeader, "kling4-tasks")
		ww := httptest.NewRecorder()
		g.serveKlingTasks(ww, rr)
		if ww.Code < 400 {
			t.Errorf("query %q should fail, got %d", q, ww.Code)
		}
	}
}
