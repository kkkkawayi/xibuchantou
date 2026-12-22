package main

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strconv"
	"strings"
	"testing"
	"time"
)

const dtGen = "/v1/video/generations"

func TestDraftSampleRules(t *testing.T) {
	cases := []struct {
		name, path, body string
		param            string         // 期望报错的参数；"" = 不报错
		meta             map[string]any // 不报错时期望的 metadata
	}{
		{"2.5 样片不写分辨率补 480p", dtGen,
			`{"model":"doubao-seedance-2-5-260628/yys","prompt":"p","metadata":{"draft":true,"duration":5}}`,
			"", map[string]any{"draft": true, "duration": json.Number("5"), "resolution": "480p"}},
		{"顶层 draft 挪进 metadata", dtGen,
			`{"model":"doubao-seedance-2-5-260628","prompt":"p","draft":true,"resolution":"480p"}`,
			"", map[string]any{"draft": true, "resolution": "480p"}},
		{"样片写 720p 拒", dtGen,
			`{"model":"doubao-seedance-2-5-260628","prompt":"p","metadata":{"draft":true,"resolution":"720p"}}`,
			"resolution", nil},
		{"2.0 不支持样片", dtGen,
			`{"model":"doubao-seedance-2-0-260128","prompt":"p","metadata":{"draft":true}}`,
			"draft", nil},
		{"draft=false 照常补 720p", dtGen,
			`{"model":"doubao-seedance-2-5-260628","prompt":"p","metadata":{"draft":false}}`,
			"", map[string]any{"draft": false, "resolution": "720p"}},
	}
	for _, c := range cases {
		out, _, perr := normalizeVideoBody(c.path, []byte(c.body), nil)
		if c.param != "" {
			if perr == nil || perr.Param != c.param || perr.Status != 400 {
				t.Errorf("%s: want error param=%s, got %+v", c.name, c.param, perr)
			}
			continue
		}
		if perr != nil {
			t.Errorf("%s: unexpected error %+v", c.name, perr)
			continue
		}
		got := decode(t, out)
		if meta, _ := got["metadata"].(map[string]any); !jsonEqual(meta, c.meta) {
			t.Errorf("%s: metadata = %v, want %v", c.name, meta, c.meta)
		}
	}
}

func jsonEqual(a, b any) bool {
	x, _ := json.Marshal(a)
	y, _ := json.Marshal(b)
	return bytes.Equal(x, y)
}

const dtItem = `{"type":"draft_task","draft_task":{"id":"cgt-20261120164813-3duqn"}}`

func TestDraftFinalRules(t *testing.T) {
	lingjing := func(m string) (videoModel, bool) {
		if m == "seedance2.5" {
			return videoModel{Res: []string{"480p", "720p", "1080p"}}, true // 没登记 Draft = 没实测过
		}
		return builtinVideoLookup(m)
	}
	cases := []struct {
		name, path, body string
		lookup           videoLookup
		param            string
	}{
		{"合法：只放 draft_task，补 1080p", dtGen,
			`{"model":"doubao-seedance-2-5-260628","metadata":{"content":[` + dtItem + `],"watermark":true,"output_format":"mov"}}`, nil, ""},
		{"顶层参数挪进 metadata 后也合法", dtGen,
			`{"model":"doubao-seedance-2-5-260628/yys","resolution":"1080p","return_last_frame":true,"metadata":{"content":[` + dtItem + `]}}`, nil, ""},
		{"带提示词", dtGen,
			`{"model":"doubao-seedance-2-5-260628","prompt":"换成红色","metadata":{"content":[` + dtItem + `]}}`, nil, "prompt"},
		{"空提示词可以", dtGen,
			`{"model":"doubao-seedance-2-5-260628","prompt":" ","metadata":{"content":[` + dtItem + `]}}`, nil, ""},
		{"metadata.duration", dtGen,
			`{"model":"doubao-seedance-2-5-260628","metadata":{"duration":5,"content":[` + dtItem + `]}}`, nil, "duration"},
		{"顶层 duration（挪进 metadata 后拒）", dtGen,
			`{"model":"doubao-seedance-2-5-260628","duration":5,"metadata":{"content":[` + dtItem + `]}}`, nil, "duration"},
		{"顶层 seconds", dtGen,
			`{"model":"doubao-seedance-2-5-260628","seconds":"5","metadata":{"content":[` + dtItem + `]}}`, nil, "seconds"},
		{"ratio", dtGen,
			`{"model":"doubao-seedance-2-5-260628","ratio":"16:9","metadata":{"content":[` + dtItem + `]}}`, nil, "ratio"},
		{"generate_audio", dtGen,
			`{"model":"doubao-seedance-2-5-260628","metadata":{"generate_audio":false,"content":[` + dtItem + `]}}`, nil, "generate_audio"},
		{"camera_fixed", dtGen,
			`{"model":"doubao-seedance-2-5-260628","metadata":{"camera_fixed":true,"content":[` + dtItem + `]}}`, nil, "camera_fixed"},
		{"seed", dtGen,
			`{"model":"doubao-seedance-2-5-260628","metadata":{"seed":1,"content":[` + dtItem + `]}}`, nil, "seed"},
		{"content 还带文字", dtGen,
			`{"model":"doubao-seedance-2-5-260628","metadata":{"content":[{"type":"text","text":"x"},` + dtItem + `]}}`, nil, "content"},
		{"顶层 images", dtGen,
			`{"model":"doubao-seedance-2-5-260628","images":["https://x/a.png"],"metadata":{"content":[` + dtItem + `]}}`, nil, "images"},
		{"成片写 720p", dtGen,
			`{"model":"doubao-seedance-2-5-260628","metadata":{"resolution":"720p","content":[` + dtItem + `]}}`, nil, "resolution"},
		{"成片又写 draft:true", dtGen,
			`{"model":"doubao-seedance-2-5-260628","metadata":{"draft":true,"content":[` + dtItem + `]}}`, nil, "draft"},
		{"ID 写法不对", dtGen,
			`{"model":"doubao-seedance-2-5-260628","metadata":{"content":[{"type":"draft_task","draft_task":{"id":"abc"}}]}}`, nil, "content[0].draft_task.id"},
		{"ID 为空", dtGen,
			`{"model":"doubao-seedance-2-5-260628","metadata":{"content":[{"type":"draft_task","draft_task":{}}]}}`, nil, "content[0].draft_task.id"},
		{"/v1/videos 不支持", "/v1/videos",
			`{"model":"doubao-seedance-2-5-260628","metadata":{"content":[` + dtItem + `]}}`, nil, "content"},
		{"2.0 不支持", dtGen,
			`{"model":"doubao-seedance-2-0-260128","metadata":{"content":[` + dtItem + `]}}`, nil, "content"},
		{"没实测过的线路", dtGen,
			`{"model":"seedance2.5","metadata":{"content":[` + dtItem + `]}}`, lingjing, "content"},
	}
	for _, c := range cases {
		out, _, perr := normalizeVideoBody(c.path, []byte(c.body), c.lookup)
		if c.param != "" {
			if perr == nil || perr.Param != c.param {
				t.Errorf("%s: want error param=%s, got %+v", c.name, c.param, perr)
			}
			continue
		}
		if perr != nil {
			t.Errorf("%s: unexpected error %+v", c.name, perr)
			continue
		}
		meta, _ := decode(t, out)["metadata"].(map[string]any)
		if meta["resolution"] != "1080p" {
			t.Errorf("%s: resolution = %v, want 1080p", c.name, meta["resolution"])
		}
		if _, has := meta["duration"]; has {
			t.Errorf("%s: 成片不应补时长", c.name)
		}
		model, id, ok := draftFinalRequest(out)
		if !ok || id != "cgt-20261120164813-3duqn" || !strings.HasPrefix(model, "doubao-seedance-2-5-260628") {
			t.Errorf("%s: draftFinalRequest = %q %q %v", c.name, model, id, ok)
		}
	}
	if _, _, ok := draftFinalRequest([]byte(`{"model":"m","prompt":"draft_task 只是提示词里的字"}`)); ok {
		t.Error("提示词里出现 draft_task 不能当成样片转成片")
	}
}

// fakeHost 模拟宿主的任务查询与 monitor 的 cgt→task 映射；返回闸门与关闭函数。
func fakeDraftGate(t *testing.T, tasks map[string]string) (*gate, func()) {
	t.Helper()
	host := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer sk-a" {
			w.WriteHeader(401)
			return
		}
		id := strings.TrimPrefix(r.URL.Path, videoGenPrefix)
		body, ok := tasks[id]
		if !ok {
			w.WriteHeader(400)
			io.WriteString(w, `{"code":"task_not_exist","message":"task_not_exist","data":null}`)
			return
		}
		io.WriteString(w, body)
	}))
	mon := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query()
		m := map[string]string{"cgt-20261120164813-3duqn": "task_draft", "cgt-20261120100000-notdr": "task_normal",
			"cgt-20261120100000-runng": "task_running", "cgt-20261120100000-twozr": "task_two", "cgt-20261101000000-oldxx": "task_old"}
		if q.Get("uid") == "14" && m[q.Get("id")] != "" {
			json.NewEncoder(w).Encode(map[string]any{"task_id": m[q.Get("id")]})
			return
		}
		json.NewEncoder(w).Encode(map[string]any{"task_id": nil})
	}))
	up, _ := url.Parse(host.URL)
	g := &gate{upstream: up, taskBaseURL: mon.URL + "/internal", ttl: time.Minute, estDefault: 0.05,
		estimates: map[string]float64{"doubao-seedance-2-5-260628/yys": 5.48856, "doubao-seedance-2-5-260628": 5.48856}}
	g.keys.Store("a", keyInfo{userID: 14, balance: 100, found: true, fetchedAt: time.Now()})
	return g, func() { host.Close(); mon.Close() }
}

func draftTaskJSON(taskID, status, cgt, model string, draft bool, created int64) string {
	b, _ := json.Marshal(map[string]any{"code": "success", "data": map[string]any{
		"task_id": taskID, "user_id": 14, "status": status,
		"properties": map[string]any{"upstream_model_name": model, "origin_model_name": model + "/yys"},
		"data": map[string]any{"id": cgt, "draft": draft, "duration": 6, "created_at": created, "status": "succeeded",
			"usage": map[string]any{"duration": 6}},
	}})
	return string(b)
}

func TestPrepareDraftFinal(t *testing.T) {
	now := time.Now().Unix()
	tasks := map[string]string{
		"task_draft":   draftTaskJSON("task_draft", "SUCCESS", "cgt-20261120164813-3duqn", "doubao-seedance-2-5-260628", true, now),
		"task_normal":  draftTaskJSON("task_normal", "SUCCESS", "cgt-20261120100000-notdr", "doubao-seedance-2-5-260628", false, now),
		"task_running": draftTaskJSON("task_running", "IN_PROGRESS", "cgt-20261120100000-runng", "doubao-seedance-2-5-260628", true, now),
		"task_two":     draftTaskJSON("task_two", "SUCCESS", "cgt-20261120100000-twozr", "doubao-seedance-2-0-260128", true, now),
		"task_old":     draftTaskJSON("task_old", "SUCCESS", "cgt-20261101000000-oldxx", "doubao-seedance-2-5-260628", true, now-15*86400),
		"task_10d":     draftTaskJSON("task_10d", "SUCCESS", "cgt-20261115000000-tenda", "doubao-seedance-2-5-260628", true, now-10*86400),
	}
	g, done := fakeDraftGate(t, tasks)
	defer done()
	req := httptest.NewRequest("POST", dtGen, nil)
	body := func(id string) []byte {
		return []byte(`{"model":"doubao-seedance-2-5-260628/yys","metadata":{"content":[{"type":"draft_task","draft_task":{"id":"` + id + `"}}],"resolution":"1080p","output_format":"mov"}}`)
	}
	// 10 天前的样片：官方 2026-10-28 起有效期 14 天，应放行
	if _, _, perr := g.prepareDraftFinal(req, "sk-a", body("task_10d"), "doubao-seedance-2-5-260628", "task_10d"); perr != nil {
		t.Errorf("10 天前的样片应放行：%+v", perr)
	}
	for _, id := range []string{"cgt-20261120164813-3duqn", "task_draft"} {
		out, est, perr := g.prepareDraftFinal(req, "sk-a", body(id), "doubao-seedance-2-5-260628/yys", id)
		if perr != nil {
			t.Fatalf("%s: %+v", id, perr)
		}
		got := decode(t, out)
		if got["prompt"] != draftPrompt || len(got) != 3 {
			t.Errorf("%s: top = %v", id, got)
		}
		if est < 14 || est > 16 { // 6 秒 × 1080p ≈ 5.48856 × 6×48600/108000 = 14.82
			t.Errorf("%s: est = %.2f", id, est)
		}
		meta := got["metadata"].(map[string]any)
		if meta["duration"] != json.Number("6") || meta["resolution"] != "1080p" || meta["output_format"] != "mov" {
			t.Errorf("%s: metadata = %v", id, meta)
		}
		items := meta["content"].([]any)
		it := items[0].(map[string]any)
		inner := it[draftMarker].(map[string]any)
		exp, _ := inner["exp"].(json.Number).Int64()
		if len(items) != 1 || it["type"] != draftMarker || inner["id"] != "cgt-20261120164813-3duqn" || inner["sig"] != draftSig("cgt-20261120164813-3duqn", exp) ||
			exp < time.Now().Unix() || exp > time.Now().Add(draftMarkerTTL+time.Second).Unix() {
			t.Errorf("%s: content = %v", id, items)
		}
	}
	bad := []struct{ name, id, model, param string }{
		{"别人的 / 不存在的 cgt", "cgt-20261120999999-other", "doubao-seedance-2-5-260628", "content[0].draft_task.id"},
		{"别人的 task_", "task_nobody", "doubao-seedance-2-5-260628", "content[0].draft_task.id"},
		{"不是样片", "cgt-20261120100000-notdr", "doubao-seedance-2-5-260628", "content[0].draft_task.id"},
		{"样片还没完成", "cgt-20261120100000-runng", "doubao-seedance-2-5-260628", "content[0].draft_task.id"},
		{"样片模型不同", "cgt-20261120100000-twozr", "doubao-seedance-2-5-260628", "model"},
		{"超过 14 天", "cgt-20261101000000-oldxx", "doubao-seedance-2-5-260628", "content[0].draft_task.id"},
		{"不支持的模型", "cgt-20261120164813-3duqn", "seedance2.5", "content"},
	}
	for _, c := range bad {
		if _, _, perr := g.prepareDraftFinal(req, "sk-a", body(c.id), c.model, c.id); perr == nil || perr.Param != c.param {
			t.Errorf("%s: want param=%s, got %+v", c.name, c.param, perr)
		}
	}
	// 宿主查不到（换了 key）：当作不存在
	g.keys.Store("b", keyInfo{userID: 14, balance: 100, found: true, fetchedAt: time.Now()})
	if _, _, perr := g.prepareDraftFinal(req, "sk-b", body("task_draft"), "doubao-seedance-2-5-260628", "task_draft"); perr == nil || perr.Status != 401 {
		t.Errorf("宿主 401：want 401, got %+v", perr)
	}
	// 宿主不通：503
	down, _ := url.Parse("http://127.0.0.1:1")
	g2 := &gate{upstream: down, taskBaseURL: g.taskBaseURL, ttl: time.Minute}
	g2.keys.Store("a", keyInfo{userID: 14, found: true, fetchedAt: time.Now()})
	if _, _, perr := g2.prepareDraftFinal(req, "sk-a", body("task_draft"), "doubao-seedance-2-5-260628", "task_draft"); perr == nil || perr.Status != 503 {
		t.Errorf("宿主不通：want 503, got %+v", perr)
	}
}

func marker(cgt string, exp int64, sig string) string {
	return `{"type":"relay_draft_task","relay_draft_task":{"id":"` + cgt + `","exp":` + strconv.FormatInt(exp, 10) + `,"sig":"` + sig + `"}}`
}

func TestShimDraftFinal(t *testing.T) {
	cgt := "cgt-20261120164813-3duqn"
	exp := time.Now().Add(5 * time.Minute).Unix()
	// 豆包插件实际发出去的样子：标记项 + 占位文字 + metadata 里的参数 + duration
	in := `{"model":"doubao-seedance-2-5-260628","content":[` + marker(cgt, exp, draftSig(cgt, exp)) +
		`,{"type":"text","text":"draft_task"}],"duration":6,"resolution":"1080p","output_format":"mov","watermark":true,"ratio":"16:9"}`
	out, notes, st := shimDraftFinal([]byte(in))
	want := `{"model":"doubao-seedance-2-5-260628","content":[{"draft_task":{"id":"` + cgt + `"},"type":"draft_task"}],"resolution":"1080p","output_format":"mov","watermark":true}`
	if st != 1 || string(out) != want {
		t.Fatalf("rewrite:\n got %s\nwant %s\nnotes %v", out, want, notes)
	}
	forged := strings.Replace(in, draftSig(cgt, exp), strings.Repeat("0", 32), 1)
	if _, _, st := shimDraftFinal([]byte(forged)); st != -1 {
		t.Fatal("签名不对必须本地拒绝")
	}
	old := time.Now().Add(-time.Minute).Unix()
	expired := strings.Replace(in, marker(cgt, exp, draftSig(cgt, exp)), marker(cgt, old, draftSig(cgt, old)), 1)
	if _, _, st := shimDraftFinal([]byte(expired)); st != -1 {
		t.Fatal("过期标记必须本地拒绝")
	}
	far := time.Now().Add(time.Hour).Unix()
	tooFar := strings.Replace(in, marker(cgt, exp, draftSig(cgt, exp)), marker(cgt, far, draftSig(cgt, far)), 1)
	if _, _, st := shimDraftFinal([]byte(tooFar)); st != -1 {
		t.Fatal("有效期过长的标记必须本地拒绝")
	}
	other := `{"model":"m","content":[{"type":"text","text":"relay_draft_task 只是字"}],"duration":5}`
	if out, _, st := shimDraftFinal([]byte(other)); st != 0 || string(out) != other {
		t.Fatal("普通请求必须原样转发")
	}
}

func TestUpShimRewritesDraftSubmit(t *testing.T) {
	var got []byte
	var gotLen int64
	hits := 0
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		got, _ = io.ReadAll(r.Body)
		gotLen = r.ContentLength
		hits++
		io.WriteString(w, `{"id":"cgt-x"}`)
	}))
	defer up.Close()
	target, _ := url.Parse(up.URL)
	shim := httptest.NewServer(newUpShim(target))
	defer shim.Close()
	cgt := "cgt-20261120164813-3duqn"
	exp := time.Now().Add(5 * time.Minute).Unix()
	in := `{"model":"m","content":[` + marker(cgt, exp, draftSig(cgt, exp)) + `,{"type":"text","text":"draft_task"}],"duration":6}`
	resp, err := http.Post(shim.URL+"/api/v3/contents/generations/tasks", "application/json", strings.NewReader(in))
	if err != nil || resp.StatusCode != 200 {
		t.Fatal(err, resp)
	}
	resp.Body.Close()
	if string(got) != `{"model":"m","content":[{"draft_task":{"id":"`+cgt+`"},"type":"draft_task"}]}` || gotLen != int64(len(got)) {
		t.Fatalf("upstream got %s (len %d)", got, gotLen)
	}
	plain := `{"model":"m","content":[{"type":"text","text":"hi"}],"duration":5}`
	resp, _ = http.Post(shim.URL+"/api/v3/contents/generations/tasks", "application/json", strings.NewReader(plain))
	resp.Body.Close()
	if string(got) != plain {
		t.Fatalf("plain submit changed: %s", got)
	}
	n := hits
	bad := strings.Replace(in, draftSig(cgt, exp), strings.Repeat("a", 32), 1)
	resp, _ = http.Post(shim.URL+"/api/v3/contents/generations/tasks", "application/json", strings.NewReader(bad))
	b, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	if resp.StatusCode != 400 || hits != n || !strings.Contains(string(b), "InvalidParameter") {
		t.Fatalf("forged marker must be rejected locally: %d %s hits=%d", resp.StatusCode, b, hits-n)
	}
}

func TestCheckAssetsRejectsForgedMarker(t *testing.T) {
	g := &gate{}
	body := `{"model":"doubao-seedance-2-5-260628","prompt":"p","metadata":{"content":[{"type":"relay_draft_task","relay_draft_task":{"id":"cgt-1","sig":"x"}}]}}`
	r := httptest.NewRequest("POST", dtGen, strings.NewReader(body))
	r.Header.Set("Content-Type", "application/json")
	w := httptest.NewRecorder()
	ok, release, _ := g.checkAssets(w, r, "sk-a")
	release()
	if ok || w.Code != 400 || !strings.Contains(w.Body.String(), draftMarker) {
		t.Fatalf("forged marker: ok=%v code=%d body=%s", ok, w.Code, w.Body.String())
	}
}

// 审查（2026-11-20）指出的绕过写法
func TestVideoBodyBypassesRejected(t *testing.T) {
	cases := []struct{ name, path, body, param string }{
		{"Seconds 大小写", dtGen, `{"model":"doubao-seedance-2-5-260628","prompt":"p","Seconds":"1"}`, "seconds"},
		{"Duration 大小写", dtGen, `{"model":"doubao-seedance-2-5-260628","prompt":"p","Duration":1}`, "duration"},
		{"MODEL 大小写（模型名不在表里也拒）", dtGen, `{"model":"x","MODEL":"doubao-seedance-2-5-260628","prompt":"p"}`, "model"},
		{"Metadata 大小写", dtGen, `{"model":"doubao-seedance-2-5-260628","prompt":"p","Metadata":{"duration":1}}`, "metadata"},
		{"小数 seconds", "/v1/videos", `{"model":"doubao-seedance-2-0-260128","prompt":"p","seconds":"0.01"}`, "seconds"},
		{"小数 metadata.duration", dtGen, `{"model":"doubao-seedance-2-0-260128","prompt":"p","metadata":{"duration":4.5}}`, "duration"},
		{"小数顶层 duration", dtGen, `{"model":"doubao-seedance-2-0-260128","prompt":"p","duration":"0.5"}`, "duration"},
		{"字符串 metadata 里的小数", dtGen, `{"model":"doubao-seedance-2-0-260128","prompt":"p","metadata":"{\"duration\":0.01}"}`, "duration"},
		{"转义的键名 model（\\u006dodel）", dtGen, `{"model":"x","\u006dodel":"doubao-seedance-2-5-260628","prompt":"p","seconds":"0.1"}`, "model"},
	}
	for _, c := range cases {
		_, _, perr := normalizeVideoBody(c.path, []byte(c.body), nil)
		if perr == nil || perr.Param != c.param {
			t.Errorf("%s: want param=%s, got %+v", c.name, c.param, perr)
		}
	}
	ok := []struct{ name, body string }{
		{"整数字符串 seconds", `{"model":"doubao-seedance-2-0-260128","prompt":"p","seconds":"5","metadata":{"resolution":"720p"}}`},
		{"-1", `{"model":"doubao-seedance-2-5-260628","prompt":"p","metadata":{"duration":-1,"resolution":"720p"}}`},
	}
	for _, c := range ok {
		if _, _, perr := normalizeVideoBody("/v1/videos", []byte(c.body), nil); perr != nil {
			t.Errorf("%s: unexpected %+v", c.name, perr)
		}
	}
	// 字符串形式的 metadata 解开成对象
	out, changed, perr := normalizeVideoBody(dtGen, []byte(`{"model":"doubao-seedance-2-0-260128","prompt":"p","metadata":"{\"resolution\":\"480p\",\"duration\":4}"}`), nil)
	if perr != nil || changed == nil || !bytes.Contains(out, []byte(`"metadata":{"duration":4,"resolution":"480p"}`)) {
		t.Errorf("string metadata: %s %v %+v", out, changed, perr)
	}
	// 2.0 / 没登记样片规则的模型：顶层 draft:false、output_format 原样留在顶层（以前就被插件丢掉）
	out, _, _ = normalizeVideoBody(dtGen, []byte(`{"model":"doubao-seedance-2-0-260128","prompt":"p","draft":false,"output_format":"mp4","metadata":{"resolution":"720p","duration":5}}`), nil)
	if m, _ := decode(t, out)["metadata"].(map[string]any); m["draft"] != nil || m["output_format"] != nil {
		t.Errorf("2.0 不应挪 draft/output_format: %s", out)
	}
	if _, _, perr := normalizeVideoBody(dtGen, []byte(`{"model":"doubao-seedance-2-0-260128","prompt":"p","draft":true}`), nil); perr == nil || perr.Param != "draft" {
		t.Errorf("2.0 顶层 draft:true 应拒，got %+v", perr)
	}
}

func TestCountFold(t *testing.T) {
	if countFold([]byte(`{"model":1,"MODEL":2,"Model":3}`), []byte(`"model"`)) != 3 || countFold([]byte(`"mode"`), []byte(`"model"`)) != 0 {
		t.Fatal("countFold")
	}
}

func TestVideoModelMergesBuiltinDraft(t *testing.T) {
	g := &gate{videoCfg: map[string]videoModel{
		"doubao-seedance-2-5-260628/yys": {Res: yysRes, Fill: true}, // sync 写的，没有 draft 键
		"doubao-seedance-2-0-260128":     {Res: yysRes, Fill: true, Dur: 5},
		"seedance2.5":                    {Res: yysRes},
	}}
	if v, _ := g.videoModel("doubao-seedance-2-5-260628/yys"); v.Draft == nil || !*v.Draft {
		t.Error("2.5 应沿用内置 Draft=true")
	}
	if v, _ := g.videoModel("doubao-seedance-2-0-260128"); v.Draft == nil || *v.Draft {
		t.Error("2.0 应沿用内置 Draft=false")
	}
	if v, _ := g.videoModel("seedance2.5"); v.Draft != nil {
		t.Error("灵鲸线路没实测过，Draft 应为 nil")
	}
}

func TestAssetRefsEscaped(t *testing.T) {
	body := `{"model":"m","metadata":{"content":[` +
		`{"type":"image_url","image_url":{"url":"\u0061sset://asset-aaa"}},` +
		`{"type":"image_url","image_url":{"url":"asset:\/\/asset-bbb"}},` +
		`{"type":"image_url","image_url":{"url":"asset://asset-ccc"}}]},` +
		`"extra":"{\"url\":\"\\u0061sset:\\/\\/asset-ddd\"}"}`
	got := assetRefs([]byte(body))
	want := []string{"asset-ccc", "asset-aaa", "asset-bbb", "asset-ddd"}
	if strings.Join(got, ",") != strings.Join(want, ",") {
		t.Fatalf("assetRefs = %v, want %v", got, want)
	}
	if r := assetRefs([]byte(`{"prompt":"没有素材 猫"}`)); len(r) != 0 {
		t.Fatal(r)
	}
}

func TestParseDraftTaskLenient(t *testing.T) {
	b := `{"code":"success","data":{"task_id":"task_x","user_id":14,"status":"SUCCESS","submit_time":1795170000,
		"properties":{"upstream_model_name":"doubao-seedance-2-5-260628","origin_model_name":"doubao-seedance-2-5-260628/yys"},
		"data":{"id":"cgt-1","draft":"true","created_at":1795170000123,"usage":{"duration":5.04}}}}`
	info, ok := parseDraftTask([]byte(b))
	if !ok || !info.Draft || info.Seconds != 5 || info.Created != 1795170000 || info.UserID != 14 || info.CGT != "cgt-1" || info.OriginModel != "doubao-seedance-2-5-260628/yys" {
		t.Fatalf("%+v %v", info, ok)
	}
	if _, ok := parseDraftTask([]byte(`{"code":"task_not_exist","data":null}`)); ok {
		t.Fatal("not found must fail")
	}
}

func TestPrepareDraftFinalRebuildsWhitelist(t *testing.T) {
	now := time.Now().Unix()
	g, done := fakeDraftGate(t, map[string]string{
		"task_draft": draftTaskJSON("task_draft", "SUCCESS", "cgt-20261120164813-3duqn", "doubao-seedance-2-5-260628", true, now),
	})
	defer done()
	req := httptest.NewRequest("POST", dtGen, nil)
	// 客户塞了宿主可能认的杂项：顶层 foo、user、mode；metadata 里大小写不同的 Duration、未知字段
	in := `{"model":"doubao-seedance-2-5-s1-nd/dx","foo":1,"mode":"x","user":"u","metadata":"{\"content\":[{\"type\":\"draft_task\",\"draft_task\":{\"id\":\"task_draft\"}}],\"Duration\":1,\"callback_url\":\"https://cb\",\"zzz\":2}"}`
	out, _, perr := g.prepareDraftFinal(req, "sk-a", []byte(in), "doubao-seedance-2-5-s1-nd/dx", "task_draft")
	if perr != nil {
		t.Fatal(perr)
	}
	got := decode(t, out)
	meta := got["metadata"].(map[string]any)
	if got["model"] != "doubao-seedance-2-5-260628/yys" || len(got) != 3 || len(meta) != 4 || meta["callback_url"] != "https://cb" || meta["duration"] != json.Number("6") {
		t.Fatalf("rebuilt = %s", out)
	}
	// 顶层大小写不对的宿主字段直接拒
	bad := `{"model":"doubao-seedance-2-5-260628","Seconds":"1","metadata":{"content":[{"type":"draft_task","draft_task":{"id":"task_draft"}}]}}`
	if _, _, perr := g.prepareDraftFinal(req, "sk-a", []byte(bad), "doubao-seedance-2-5-260628", "task_draft"); perr == nil || perr.Param != "seconds" {
		t.Fatalf("Seconds: %+v", perr)
	}
	// 顶层 ratio（归一化没跑过也要拒）
	bad = `{"model":"doubao-seedance-2-5-260628","ratio":"16:9","metadata":{"content":[{"type":"draft_task","draft_task":{"id":"task_draft"}}]}}`
	if _, _, perr := g.prepareDraftFinal(req, "sk-a", []byte(bad), "doubao-seedance-2-5-260628", "task_draft"); perr == nil || perr.Param != "ratio" {
		t.Fatalf("ratio: %+v", perr)
	}
	// size
	bad = `{"model":"doubao-seedance-2-5-260628","size":"1920x1080","metadata":{"content":[{"type":"draft_task","draft_task":{"id":"task_draft"}}]}}`
	if _, _, perr := g.prepareDraftFinal(req, "sk-a", []byte(bad), "doubao-seedance-2-5-260628", "task_draft"); perr == nil || perr.Param != "size" {
		t.Fatalf("size: %+v", perr)
	}
}

func TestDraftValidFor(t *testing.T) {
	// 火山官方：2026-10-28 10:00（UTC+8）及之后创建的样片 14 天，之前的 7 天
	before := time.Date(2026, 10, 28, 9, 59, 0, 0, time.FixedZone("CST", 8*3600))
	after := time.Date(2026, 10, 28, 10, 0, 0, 0, time.FixedZone("CST", 8*3600))
	if draftValidFor(before) != 7*24*time.Hour || draftValidFor(after) != 14*24*time.Hour {
		t.Errorf("before=%v after=%v", draftValidFor(before), draftValidFor(after))
	}
}

func TestDraftFinalNullParams(t *testing.T) {
	// 官方 Python SDK 5.0.x 把没传的参数发成 null：成片请求里的 duration / ratio / seed … = null 应当按「没写」放行
	draftOn := true
	vm := videoModel{Draft: &draftOn}
	meta := map[string]json.RawMessage{
		"content":    json.RawMessage(`[{"type":"draft_task","draft_task":{"id":"cgt-20261125000000-abcde"}}]`),
		"duration":   json.RawMessage(`null`),
		"ratio":      json.RawMessage(`null`),
		"seed":       json.RawMessage(`null`),
		"frames":     json.RawMessage(`null`),
		"resolution": json.RawMessage(`null`),
	}
	top := map[string]json.RawMessage{"seconds": json.RawMessage(`null`)}
	if perr := checkDraftFinal(true, "doubao-seedance-2-5-260628", vm, top, meta); perr != nil {
		t.Fatalf("null 参数应放行：%+v", perr)
	}
	meta["duration"] = json.RawMessage(`5`)
	if perr := checkDraftFinal(true, "doubao-seedance-2-5-260628", vm, top, meta); perr == nil || perr.Param != "duration" {
		t.Errorf("真写了 duration 仍应拒绝：%+v", perr)
	}
}
