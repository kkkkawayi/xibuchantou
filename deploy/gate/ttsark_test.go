package main

import (
	"encoding/base64"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestTranslateArkTTS(t *testing.T) {
	r := httptest.NewRequest(http.MethodPost, "/v1/audio/speech", strings.NewReader(
		`{"user":{"uid":"u1"},"req_params":{"text":"你好，世界","speaker":"saturn_zh_female_keainvsheng_tob","audio_params":{"format":"wav","sample_rate":24000}}}`))
	r.Header.Set("Content-Type", "application/json")
	if p, msg := translateArkTTS(r); p != "" || msg != "" {
		t.Fatalf("translate failed: %s %s", p, msg)
	}
	var out map[string]any
	b, _ := io.ReadAll(r.Body)
	if json.Unmarshal(b, &out) != nil {
		t.Fatalf("bad output: %s", b)
	}
	if out["model"] != "seed-tts-2.0" || out["input"] != "你好，世界" || out["voice"] != "saturn_zh_female_keainvsheng_tob" || out["response_format"] != "wav" {
		t.Errorf("got %s", b)
	}
	if r.Header.Get(arkTTSOutHeader) != "1" || r.Header.Get(arkTTSWordsHeader) != "5" || r.ContentLength != int64(len(b)) {
		t.Errorf("headers/len: out=%s words=%s len=%d", r.Header.Get(arkTTSOutHeader), r.Header.Get(arkTTSWordsHeader), r.ContentLength)
	}
	// 默认值 + 顶层 text 容错
	r = httptest.NewRequest(http.MethodPost, "/v1/audio/speech", strings.NewReader(`{"text":"hi"}`))
	if p, msg := translateArkTTS(r); p != "" || msg != "" {
		t.Fatalf("translate failed: %s %s", p, msg)
	}
	b, _ = io.ReadAll(r.Body)
	var o2 map[string]any
	_ = json.Unmarshal(b, &o2)
	if o2["model"] != "seed-tts-2.0" || o2["voice"] == "" || o2["response_format"] != "mp3" {
		t.Errorf("defaults: %s", b)
	}
	// 缺文字 / 坏 JSON
	for _, body := range []string{`{}`, `{"req_params":{"text":"  "}}`, `not json`} {
		r = httptest.NewRequest(http.MethodPost, "/v1/audio/speech", strings.NewReader(body))
		if p, msg := translateArkTTS(r); p == "" && msg == "" {
			t.Errorf("body %q should fail", body)
		}
	}
}

func TestArkTTSResponse(t *testing.T) {
	audio := make([]byte, 10000)
	for i := range audio {
		audio[i] = byte(i)
	}
	req := httptest.NewRequest(http.MethodPost, "/v1/audio/speech", nil)
	req.Header.Set(arkTTSOutHeader, "1")
	req.Header.Set(arkTTSWordsHeader, "12")
	resp := &http.Response{StatusCode: 200, Request: req,
		Header: http.Header{"Content-Type": {"audio/mpeg"}},
		Body:   io.NopCloser(strings.NewReader(string(audio))), ContentLength: int64(len(audio))}
	arkTTSResponse(resp)
	if resp.Header.Get("Content-Type") != "text/plain; charset=utf-8" {
		t.Errorf("ctype: %s", resp.Header.Get("Content-Type"))
	}
	raw, _ := io.ReadAll(resp.Body)
	var got []byte
	nData := 0
	lastCode := 0
	for _, line := range strings.Split(strings.TrimSpace(string(raw)), "\n") {
		var o struct {
			Code  int            `json:"code"`
			Data  *string        `json:"data"`
			Usage map[string]int `json:"usage"`
		}
		if err := json.Unmarshal([]byte(line), &o); err != nil {
			t.Fatalf("bad line %q: %v", line, err)
		}
		if o.Data != nil {
			d, err := base64.StdEncoding.DecodeString(*o.Data)
			if err != nil {
				t.Fatalf("bad base64: %v", err)
			}
			got = append(got, d...)
			nData++
		}
		lastCode = o.Code
		if o.Usage != nil && o.Usage["text_words"] != 12 {
			t.Errorf("usage: %v", o.Usage)
		}
	}
	if string(got) != string(audio) || nData != 3 || lastCode != 20000000 {
		t.Errorf("reassembled %d bytes (want %d), chunks=%d, lastCode=%d", len(got), len(audio), nData, lastCode)
	}
	if resp.ContentLength != int64(len(raw)) {
		t.Errorf("content-length %d != %d", resp.ContentLength, len(raw))
	}
	// 没有标记时原样返回
	req2 := httptest.NewRequest(http.MethodPost, "/v1/audio/speech", nil)
	plain := &http.Response{StatusCode: 200, Request: req2, Header: http.Header{"Content-Type": {"audio/mpeg"}},
		Body: io.NopCloser(strings.NewReader("abc"))}
	arkTTSResponse(plain)
	if b, _ := io.ReadAll(plain.Body); string(b) != "abc" || plain.Header.Get("Content-Type") != "audio/mpeg" {
		t.Error("unmarked response modified")
	}
}
