package main

import (
	"encoding/base64"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"net/http/httputil"
	"net/url"
	"strings"
	"testing"
	"time"
)

// 端到端（不连库）：假 new-api 上游 + 闸门 ServeHTTP，验证官方原生路径的别名、代理价、TTS 双向转换、错误格式。
func newArkGate(t *testing.T, handle func(w http.ResponseWriter, r *http.Request)) (*gate, *httptest.Server) {
	t.Helper()
	up := httptest.NewServer(http.HandlerFunc(handle))
	target, _ := url.Parse(up.URL)
	g := &gate{
		upstream:   target,
		ttl:        time.Minute,
		maxPerUser: 200,
		estimates:  map[string]float64{"Doubao-Seed-2.1-pro": 0.01, "seed-tts-2.0": 0.01},
		estDefault: 0.05,
		aliases:    newAliasTable(""),
		agent:      newAgentTable(&agentConfig{Group: "agent", Suffix: "~agent", Models: []string{"Doubao-Seed-2.1-pro"}}),
	}
	g.proxy = httputil.NewSingleHostReverseProxy(target)
	g.proxy.ModifyResponse = func(resp *http.Response) error {
		fixArkError(resp)
		arkTTSResponse(resp)
		return nil
	}
	g.keys.Store("testkey", keyInfo{userID: 14, balance: 1e9, group: "default", found: true, fetchedAt: time.Now()})
	g.keys.Store("agentkey", keyInfo{userID: 39, balance: 1e9, group: "agent", found: true, fetchedAt: time.Now()})
	return g, up
}

func TestArkAliasAndAgentIntegration(t *testing.T) {
	var gotBody, gotPath string
	g, up := newArkGate(t, func(w http.ResponseWriter, r *http.Request) {
		b, _ := io.ReadAll(r.Body)
		gotBody, gotPath = string(b), r.URL.Path
		w.Header().Set("Content-Type", "application/json")
		io.WriteString(w, `{"id":"x","choices":[{"message":{"content":"收到"}}]}`)
	})
	defer up.Close()
	// 普通客户：官方 model id → 站内名
	mk := func(key, body string) *http.Request {
		r := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", strings.NewReader(body))
		r.Header.Set("Content-Type", "application/json")
		r.Header.Set("Authorization", "Bearer "+key)
		return r
	}
	w := httptest.NewRecorder()
	g.ServeHTTP(w, mk("sk-testkey", `{"model":"doubao-seed-2-1-pro-260915","messages":[{"role":"user","content":"hi"}]}`))
	if w.Code != 200 || gotPath != "/v1/chat/completions" {
		t.Fatalf("code=%d path=%s body=%s", w.Code, gotPath, w.Body.String())
	}
	if !strings.Contains(gotBody, `"model":"Doubao-Seed-2.1-pro"`) {
		t.Errorf("alias not applied: %s", gotBody)
	}
	// 代理客户：先别名，再加 ~agent
	w = httptest.NewRecorder()
	g.ServeHTTP(w, mk("sk-agentkey", `{"model":"doubao-seed-2-1-pro-260915","messages":[]}`))
	if !strings.Contains(gotBody, `"model":"Doubao-Seed-2.1-pro~agent"`) {
		t.Errorf("alias+agent failed: %s", gotBody)
	}
	// 非官方名不动
	w = httptest.NewRecorder()
	g.ServeHTTP(w, mk("sk-testkey", `{"model":"deepseek-v4-flash","messages":[]}`))
	if !strings.Contains(gotBody, `"model":"deepseek-v4-flash"`) {
		t.Errorf("normal model changed: %s", gotBody)
	}
}

func TestArkErrorIntegration(t *testing.T) {
	g, up := newArkGate(t, func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(400)
		io.WriteString(w, `{"error":{"message":"Invalid model","type":"new_api_error","param":"model","code":""}}`)
	})
	defer up.Close()
	r := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", strings.NewReader(`{"model":"x"}`))
	r.Header.Set("Content-Type", "application/json")
	r.Header.Set("Authorization", "Bearer sk-testkey")
	r.Header.Set("X-Request-Id", "req-abc")
	r.Header.Set(arkNativeHeader, "ark")
	w := httptest.NewRecorder()
	g.ServeHTTP(w, r)
	var m map[string]any
	if json.Unmarshal(w.Body.Bytes(), &m) != nil {
		t.Fatalf("not json: %s", w.Body.String())
	}
	e, _ := m["error"].(map[string]any)
	if e["type"] != "BadRequest" || e["request_id"] != "req-abc" {
		t.Errorf("error not converted: %s", w.Body.String())
	}
}

func TestArkTTSIntegration(t *testing.T) {
	audio := []byte("fake-mp3-bytes-1234567890")
	var gotBody, gotPath string
	g, up := newArkGate(t, func(w http.ResponseWriter, r *http.Request) {
		b, _ := io.ReadAll(r.Body)
		gotBody, gotPath = string(b), r.URL.Path
		w.Header().Set("Content-Type", "audio/mpeg")
		w.Write(audio)
	})
	defer up.Close()
	r := httptest.NewRequest(http.MethodPost, "/v1/audio/speech",
		strings.NewReader(`{"user":{"uid":"u"},"req_params":{"text":"你好","speaker":"saturn_zh_female_keainvsheng_tob","audio_params":{"format":"mp3"}}}`))
	r.Header.Set("Content-Type", "application/json")
	r.Header.Set("Authorization", "Bearer sk-testkey")
	r.Header.Set(arkNativeHeader, "ark-tts")
	w := httptest.NewRecorder()
	g.ServeHTTP(w, r)
	if w.Code != 200 || gotPath != "/v1/audio/speech" {
		t.Fatalf("code=%d path=%s body=%s", w.Code, gotPath, w.Body.String())
	}
	var fwd map[string]any
	_ = json.Unmarshal([]byte(gotBody), &fwd)
	if fwd["model"] != "seed-tts-2.0" || fwd["input"] != "你好" || fwd["voice"] != "saturn_zh_female_keainvsheng_tob" {
		t.Errorf("forwarded body: %s", gotBody)
	}
	if !strings.HasPrefix(w.Header().Get("Content-Type"), "text/plain") {
		t.Errorf("ctype: %s", w.Header().Get("Content-Type"))
	}
	var got []byte
	n := 0
	for _, line := range strings.Split(strings.TrimSpace(w.Body.String()), "\n") {
		var o struct {
			Code  int            `json:"code"`
			Data  *string        `json:"data"`
			Usage map[string]int `json:"usage"`
		}
		if err := json.Unmarshal([]byte(line), &o); err != nil {
			t.Fatalf("line %q: %v", line, err)
		}
		if o.Data != nil {
			d, _ := base64.StdEncoding.DecodeString(*o.Data)
			got = append(got, d...)
			n++
		}
		if o.Code == 20000000 && o.Usage["text_words"] != 2 {
			t.Errorf("usage: %v", o.Usage)
		}
	}
	if string(got) != string(audio) || n == 0 {
		t.Errorf("audio roundtrip mismatch: %q", got)
	}
	// 缺文字：闸门直接 400 方舟错误，不到上游
	w = httptest.NewRecorder()
	r = httptest.NewRequest(http.MethodPost, "/v1/audio/speech", strings.NewReader(`{}`))
	r.Header.Set("Content-Type", "application/json")
	r.Header.Set("Authorization", "Bearer sk-testkey")
	r.Header.Set(arkNativeHeader, "ark-tts")
	g.ServeHTTP(w, r)
	if w.Code != 400 || !strings.Contains(w.Body.String(), "MissingParameter") {
		t.Errorf("missing text: %d %s", w.Code, w.Body.String())
	}
}
