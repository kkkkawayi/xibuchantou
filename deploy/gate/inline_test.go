package main

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
)

func TestShimStripNoText(t *testing.T) {
	// 豆包插件发出去的样子：素材在前，占位文字追加在末尾
	in := `{"model":"doubao-seedance-2-0-s1-nd","content":[{"type":"image_url","image_url":{"url":"https://x/a.png"},"role":"reference_image"},` +
		`{"type":"text","text":"` + noTextPrompt + `"}],"ratio":"16:9"}`
	out, ok := shimStripNoText([]byte(in))
	want := `{"model":"doubao-seedance-2-0-s1-nd","content":[{"type":"image_url","image_url":{"url":"https://x/a.png"},"role":"reference_image"}],"ratio":"16:9"}`
	if !ok || string(out) != want {
		t.Fatalf("got %v %s", ok, out)
	}
	// 客户自己写的文字不动；没有占位就原样
	same := `{"model":"m","content":[{"type":"text","text":"一只猫"}]}`
	if out, ok := shimStripNoText([]byte(same)); ok || string(out) != same {
		t.Errorf("untouched: %v %s", ok, out)
	}
	// 文字里只是提到了占位串（不是整段相等）：不删
	mention := `{"model":"m","content":[{"type":"text","text":"说明 ` + noTextPrompt + ` 结束"}]}`
	if _, ok := shimStripNoText([]byte(mention)); ok {
		t.Errorf("should keep a text that merely contains the marker")
	}
}

func TestParseDataURI(t *testing.T) {
	raw := []byte("\x89PNG\r\n\x1a\nhello")
	enc := base64.StdEncoding.EncodeToString(raw)
	for _, s := range []string{"data:image/png;base64," + enc, "data:IMAGE/PNG;BASE64," + enc, "data:image/png;base64," + enc[:8] + "\n" + enc[8:],
		"data:image/png;base64," + strings.TrimRight(enc, "=")} {
		mime, data, ok := parseDataURI(s)
		if !ok || mime != "image/png" || !bytes.Equal(data, raw) {
			t.Errorf("%q → %v %q %q", s[:30], ok, mime, data)
		}
	}
	for _, s := range []string{"https://x/a.png", "data:image/png,plain", "data:image/png;base64,@@@"} {
		if _, _, ok := parseDataURI(s); ok {
			t.Errorf("%q should fail", s)
		}
	}
}

func dataItem(kind string, n int) (string, []byte) {
	b := bytes.Repeat([]byte{0x42}, n)
	key := kind + "_url"
	mime := map[string]string{"image": "image/png", "audio": "audio/wav"}[kind]
	return `{"type":"` + key + `","` + key + `":{"url":"data:` + mime + `;base64,` + base64.StdEncoding.EncodeToString(b) + `"},"role":"reference_` + kind + `"}`, b
}

func TestShimOffloadInline(t *testing.T) {
	big, bigRaw := dataItem("image", 600<<10) // 约 800KB base64
	mid, _ := dataItem("image", 300<<10)      // 约 400KB
	small, _ := dataItem("audio", 2<<10)      // 太小，不换
	body := []byte(`{"model":"m","content":[{"type":"text","text":"猫"},` + mid + `,` + big + `,` + small + `],"ratio":"16:9"}`)
	var stored [][]byte
	var mimes []string
	store := func(_ context.Context, data []byte, mime string) (string, error) {
		stored = append(stored, data)
		mimes = append(mimes, mime)
		return "https://site.example/files/" + strings.Repeat("a", 32) + ".png", nil
	}
	out, n, err := shimOffloadInline(context.Background(), body, shimInlineMax, store)
	if err != nil || n != 1 || len(out) > shimInlineMax {
		t.Fatalf("n=%d err=%v len=%d", n, err, len(out))
	}
	if !bytes.Equal(stored[0], bigRaw) || mimes[0] != "image/png" { // 从大到小：先换最大的，换完就不超了
		t.Errorf("stored wrong item: %d bytes %s", len(stored[0]), mimes[0])
	}
	var got struct {
		Model   string            `json:"model"`
		Content []json.RawMessage `json:"content"`
		Ratio   string            `json:"ratio"`
	}
	if json.Unmarshal(out, &got) != nil || got.Model != "m" || got.Ratio != "16:9" || len(got.Content) != 4 ||
		!strings.Contains(string(got.Content[2]), "https://site.example/files/") || !strings.Contains(string(got.Content[2]), `"role":"reference_image"`) ||
		!strings.Contains(string(got.Content[1]), "data:image/png") {
		t.Errorf("out = %.300s", out)
	}
	// 没超上限：不动
	if o, n, _ := shimOffloadInline(context.Background(), []byte(`{"model":"m","content":[`+small+`]}`), shimInlineMax, store); n != 0 || !bytes.Contains(o, []byte("data:audio")) {
		t.Errorf("small body changed")
	}
	// 存不下：报错
	fail := func(context.Context, []byte, string) (string, error) { return "", errors.New("disk full") }
	if _, _, err := shimOffloadInline(context.Background(), body, shimInlineMax, fail); err == nil || !strings.Contains(err.Error(), "disk full") {
		t.Errorf("want store error, got %v", err)
	}
}

func TestUpShimInlineAndNoText(t *testing.T) {
	var gotBody []byte
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotBody, _ = io.ReadAll(r.Body)
		if len(gotBody) > 1048577 {
			w.WriteHeader(413)
			io.WriteString(w, "<html>413</html>")
			return
		}
		w.Header().Set("Content-Type", "application/json")
		io.WriteString(w, `{"id":"cgt-20261125000000-abcde"}`)
	}))
	defer up.Close()
	var blobs int
	blob := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		b, _ := io.ReadAll(r.Body)
		if r.URL.Path != "/internal/blob" || r.Header.Get("X-Blob-Type") != "image/png" || len(b) != 900<<10 {
			w.WriteHeader(400)
			io.WriteString(w, `{"error":"bad"}`)
			return
		}
		blobs++
		io.WriteString(w, `{"url":"https://api.example/files/`+strings.Repeat("b", 32)+`.png"}`)
	}))
	defer blob.Close()
	target, _ := url.Parse(up.URL)
	shimBlobStore = monitorBlobStore(blob.URL + "/internal/blob")
	defer func() { shimBlobStore = nil }()
	shim := httptest.NewServer(newUpShim(target))
	defer shim.Close()
	post := func(body string) (int, string) {
		resp, err := http.Post(shim.URL+"/api/v3/contents/generations/tasks", "application/json", strings.NewReader(body))
		if err != nil {
			t.Fatal(err)
		}
		b, _ := io.ReadAll(resp.Body)
		resp.Body.Close()
		return resp.StatusCode, string(b)
	}
	img, _ := dataItem("image", 900<<10)
	// 大 base64 + 占位文字：两处都改，上游收到 URL、没有占位文字
	code, resp := post(`{"model":"m","content":[` + img + `,{"type":"text","text":"` + noTextPrompt + `"}],"ratio":"16:9"}`)
	if code != 200 || blobs != 1 || bytes.Contains(gotBody, []byte("data:")) || bytes.Contains(gotBody, []byte(noTextPrompt)) ||
		!bytes.Contains(gotBody, []byte("https://api.example/files/")) {
		t.Fatalf("code=%d resp=%s blobs=%d up=%.200s", code, resp, blobs, gotBody)
	}
	// 小请求一字不改
	plain := `{"model":"m","content":[{"type":"text","text":"猫"}],"ratio":"16:9"}`
	if code, _ := post(plain); code != 200 || string(gotBody) != plain {
		t.Errorf("plain changed: %s", gotBody)
	}
	// 转存失败：本地 400，不发给上游
	shimBlobStore = func(context.Context, []byte, string) (string, error) { return "", errors.New("monitor down") }
	gotBody = nil
	code, resp = post(`{"model":"m","content":[` + img + `]}`)
	if code != 400 || gotBody != nil || !strings.Contains(resp, "monitor down") || !strings.Contains(resp, `"param":"content"`) {
		t.Errorf("store failure: %d %s up=%d", code, resp, len(gotBody))
	}
}
