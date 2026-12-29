package main

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestIsType45VideoModel(t *testing.T) {
	g := &gate{
		estimates:  map[string]float64{"kling-4.5-preview": 1.44},
		estDefault: 0.05,
		aliases:    newAliasTable(""),
		videoCfg:   map[string]videoModel{"doubao-seedance-2-0-260128": {Res: []string{"480p", "720p"}}},
	}
	cases := map[string]bool{
		"doubao-seedance-2-0-260128":       true,
		"doubao-seedance-2-0-260128/yys":   true,
		"doubao-seedance-2-0-260128~agent": true,
		"kling-4.5-preview":                false,
		"kling-4.5-preview/ws7":            false,
		"happywan":                         false,
		"magi-2":                           false,
	}
	for m, want := range cases {
		if got := g.isType45VideoModel(m); got != want {
			t.Errorf("isType45VideoModel(%q)=%v want %v", m, got, want)
		}
	}
}

func TestConvertVideoGenResponseCreate(t *testing.T) {
	req := httptest.NewRequest(http.MethodPost, "/v1/videos", nil)
	req.Header.Set(videoGenPluginHeader, "1")
	body := `{"id":"task_abc","object":"video","model":"happywan","status":"queued","progress":0,"created_at":1798000000,"status_text":"排队中"}`
	resp := &http.Response{StatusCode: 200, Request: req, Header: http.Header{"Content-Type": {"application/json"}},
		Body: io.NopCloser(strings.NewReader(body)), ContentLength: int64(len(body))}
	convertVideoGenResponse(resp)
	b, _ := io.ReadAll(resp.Body)
	var out map[string]any
	if json.Unmarshal(b, &out) != nil {
		t.Fatalf("bad: %s", b)
	}
	if out["id"] != "task_abc" || out["object"] != "video.generation" || out["model"] != "happywan" ||
		out["created_at"] != time.Unix(1798000000, 0).UTC().Format(time.RFC3339) || out["error"] != nil {
		t.Errorf("got %s", b)
	}
	// 没有标记的原样返回
	req2 := httptest.NewRequest(http.MethodPost, "/v1/videos", nil)
	resp2 := &http.Response{StatusCode: 200, Request: req2, Header: http.Header{"Content-Type": {"application/json"}},
		Body: io.NopCloser(strings.NewReader(body))}
	convertVideoGenResponse(resp2)
	if b2, _ := io.ReadAll(resp2.Body); string(b2) != body {
		t.Errorf("unmarked changed")
	}
}

func TestConvertVideoGenResponseQuery(t *testing.T) {
	req := httptest.NewRequest(http.MethodGet, "/v1/video/generations/task_site1", nil)
	body := `{"code":"success","data":{"action":"image_to_video","data":{"completed_at":1798000030,"created_at":1798000000,"error":null,"id":"task_up1","model":"magi-2","object":"video.generation","output":{"video_url":"https://x/v.mp4"},"progress":100,"status":"completed"},"task_id":"task_site1"}}`
	resp := &http.Response{StatusCode: 200, Request: req, Header: http.Header{"Content-Type": {"application/json"}},
		Body: io.NopCloser(strings.NewReader(body)), ContentLength: int64(len(body))}
	convertVideoGenResponse(resp)
	b, _ := io.ReadAll(resp.Body)
	var out map[string]any
	if json.Unmarshal(b, &out) != nil {
		t.Fatalf("bad: %s", b)
	}
	if out["id"] != "task_site1" || out["object"] != "video.generation" || out["status"] != "completed" ||
		out["created_at"] != time.Unix(1798000000, 0).UTC().Format(time.RFC3339) ||
		out["completed_at"] != time.Unix(1798000030, 0).UTC().Format(time.RFC3339) {
		t.Errorf("got %s", b)
	}
	op := out["output"].(map[string]any)
	if op["video_url"] != "https://x/v.mp4" {
		t.Errorf("output: %s", b)
	}
	// Seedance（内层没有 object=video.generation）不动
	body2 := `{"code":"success","data":{"data":{"id":"cgt-x","model":"doubao-seedance-2-0","status":"succeeded"},"task_id":"task_s"}}`
	resp2 := &http.Response{StatusCode: 200, Request: httptest.NewRequest(http.MethodGet, "/v1/video/generations/task_s", nil),
		Header: http.Header{"Content-Type": {"application/json"}}, Body: io.NopCloser(strings.NewReader(body2))}
	convertVideoGenResponse(resp2)
	if b2, _ := io.ReadAll(resp2.Body); string(b2) != body2 {
		t.Errorf("seedance changed: %s", b2)
	}
}
