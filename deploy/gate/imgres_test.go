package main

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
	"time"
)

func TestImageResultRid(t *testing.T) {
	mk := func(method, path string) *http.Request {
		u, _ := url.Parse("http://x" + path)
		return &http.Request{Method: method, URL: u}
	}
	ok := map[string]string{
		"/v1/images/generations/202612170628105449803368268d9d6bWlCwVir": "202612170628105449803368268d9d6bWlCwVir",
		"/v1/images/generations/req_abc-DEF_123":                         "req_abc-DEF_123",
	}
	for p, want := range ok {
		if got, hit := imageResultRid(mk("GET", p)); !hit || got != want {
			t.Errorf("%s → %q/%v, want %q", p, got, hit, want)
		}
	}
	for _, r := range []*http.Request{
		mk("POST", "/v1/images/generations"),
		mk("GET", "/v1/images/generations"),
		mk("GET", "/v1/images/generations/a/b"),
		mk("GET", "/v1/images/generations/short"),
		mk("GET", "/v1/images/generations/bad!idxxxxxxxx"),
		mk("GET", "/v1/video/generations/task_abc"),
	} {
		if got, hit := imageResultRid(r); hit {
			t.Errorf("%s %s must not match, got %q", r.Method, r.URL.Path, got)
		}
	}
}

func TestCacheImageResult(t *testing.T) {
	var saved map[string]any
	mon := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/internal/image-result" || r.Method != http.MethodPost {
			w.WriteHeader(404)
			return
		}
		json.NewDecoder(r.Body).Decode(&saved)
		w.Write([]byte(`{"ok":true}`))
	}))
	defer mon.Close()
	blob := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/internal/blob" {
			w.WriteHeader(404)
			return
		}
		w.Write([]byte(`{"url":"https://api.example.com/files/abc123.png"}`))
	}))
	defer blob.Close()

	g := &gate{
		imageResultURL: mon.URL + "/internal/image-result",
		imgBlob:        monitorBlobStore(blob.URL + "/internal/blob"),
		imgSem:         make(chan struct{}, 2),
		ttl:            time.Minute,
	}
	g.keys.Store("testkey1234567890", keyInfo{userID: 29, found: true, fetchedAt: time.Now()})
	mkResp := func(rid, body string) *http.Response {
		u, _ := url.Parse("http://x/v1/images/generations")
		h := http.Header{}
		h.Set("Authorization", "Bearer sk-testkey1234567890")
		req := &http.Request{Method: http.MethodPost, URL: u, Header: h}
		hh := http.Header{}
		hh.Set("Content-Type", "application/json")
		hh.Set("X-Oneapi-Request-Id", rid)
		hh.Set("X-Request-Id", "tsk_01ma1nk4rsb0gx15rv4k66xcdg") // 上游透传的另一个请求 ID
		return &http.Response{StatusCode: 200, Header: hh, Request: req, Body: io.NopCloser(strings.NewReader(body)), ContentLength: int64(len(body))}
	}

	// b64_json：解码后交 blob 存 /files/，索引里记 blob 地址
	raw := []byte("\x89PNG\r\n\x1a\nfake-png-bytes")
	body := `{"created":1797500000,"model":"doubao-seedream-5-5-261028","data":[{"b64_json":"` + base64.StdEncoding.EncodeToString(raw) + `","size":"1024x1024","output_format":"png"}]}`
	resp := mkResp("202612170628105449803368268d9d6bWlCwVir", body)
	g.cacheImageResult(resp)
	got, _ := io.ReadAll(resp.Body)
	if string(got) != body {
		t.Fatal("response body must be unchanged")
	}
	if saved["request_id"] != "202612170628105449803368268d9d6bWlCwVir" || int(saved["user_id"].(float64)) != 29 || saved["model"] != "doubao-seedream-5-5-261028" {
		t.Fatalf("saved header fields wrong: %v", saved)
	}
	items := saved["items"].([]any)
	it := items[0].(map[string]any)
	if it["url"] != "https://api.example.com/files/abc123.png" || int(it["bytes"].(float64)) != len(raw) || it["size"] != "1024x1024" || it["output_format"] != "png" {
		t.Fatalf("saved item wrong: %v", it)
	}
	aliases, _ := saved["aliases"].([]any)
	if len(aliases) != 1 || aliases[0] != "tsk_01ma1nk4rsb0gx15rv4k66xcdg" {
		t.Fatalf("aliases wrong: %v", saved["aliases"])
	}

	// url 格式：原样记上游地址
	saved = nil
	resp = mkResp("req_url_12345678", `{"created":1,"model":"m","data":[{"url":"https://x.example/img.jpg","size":"2K","output_format":"jpeg"}]}`)
	g.cacheImageResult(resp)
	if saved == nil {
		t.Fatal("url response must be saved")
	}
	it = saved["items"].([]any)[0].(map[string]any)
	if it["url"] != "https://x.example/img.jpg" || it["size"] != "2K" {
		t.Fatalf("url item wrong: %v", it)
	}

	// 非 200 / 别的路径 / 没有请求 ID：都不暂存
	saved = nil
	resp = mkResp("req_skip_12345678", `{"data":[{"url":"https://x.example/img.jpg"}]}`)
	resp.StatusCode = 400
	g.cacheImageResult(resp)
	resp = mkResp("req_skip_12345678", `{"data":[{"url":"https://x.example/img.jpg"}]}`)
	resp.Request.URL.Path = "/v1/chat/completions"
	g.cacheImageResult(resp)
	resp = mkResp("bad id", `{"data":[{"url":"https://x.example/img.jpg"}]}`)
	g.cacheImageResult(resp)
	if saved != nil {
		t.Fatalf("must not save: %v", saved)
	}
}

func TestServeImageResult(t *testing.T) {
	mon := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		rid := r.URL.Query().Get("rid")
		if rid == "202612170628105449803368268d9d6bWlCwVir" {
			json.NewEncoder(w).Encode(map[string]any{
				"request_id": rid, "user_id": 29, "model": "doubao-seedream-5-5-261028",
				"created": 1797500000, "expires_at": 1797600000,
				"items": []map[string]any{{"url": "https://api.example.com/files/abc.png", "size": "1024x1024", "output_format": "png"}},
			})
			return
		}
		w.WriteHeader(404)
		w.Write([]byte(`{"error":"not_found"}`))
	}))
	defer mon.Close()
	g := &gate{imageResultURL: mon.URL + "/internal/image-result", ttl: time.Minute}
	g.keys.Store("ownerkey123456", keyInfo{userID: 29, found: true, fetchedAt: time.Now()})
	g.keys.Store("otherkey123456", keyInfo{userID: 30, found: true, fetchedAt: time.Now()})

	call := func(key, rid string) *httptest.ResponseRecorder {
		req := httptest.NewRequest("GET", "http://x/v1/images/generations/"+rid, nil)
		if key != "" {
			req.Header.Set("Authorization", "Bearer "+key)
		}
		rec := httptest.NewRecorder()
		g.serveImageResult(rec, req, rid)
		return rec
	}
	rec := call("sk-ownerkey123456", "202612170628105449803368268d9d6bWlCwVir")
	if rec.Code != 200 {
		t.Fatalf("owner must get 200, got %d: %s", rec.Code, rec.Body.String())
	}
	var out struct {
		ID        string `json:"id"`
		Recovered bool   `json:"recovered"`
		Data      []struct {
			URL  string `json:"url"`
			Size string `json:"size"`
		} `json:"data"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &out); err != nil || !out.Recovered || out.ID != "202612170628105449803368268d9d6bWlCwVir" ||
		len(out.Data) != 1 || out.Data[0].URL != "https://api.example.com/files/abc.png" {
		t.Fatalf("bad body: %s", rec.Body.String())
	}
	if r2 := call("sk-otherkey123456", "202612170628105449803368268d9d6bWlCwVir"); r2.Code != 404 {
		t.Fatalf("other user must get 404, got %d", r2.Code)
	}
	if r2 := call("", "202612170628105449803368268d9d6bWlCwVir"); r2.Code != 401 {
		t.Fatalf("no key must get 401, got %d", r2.Code)
	}
	if r2 := call("sk-ownerkey123456", "nonexistent_req_123"); r2.Code != 404 {
		t.Fatalf("unknown rid must get 404, got %d", r2.Code)
	} else if !bytes.Contains(r2.Body.Bytes(), []byte("image_result_not_found")) {
		t.Fatalf("error should be structured: %s", r2.Body.String())
	}
}
