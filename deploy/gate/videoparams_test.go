package main

import (
	"encoding/json"
	"reflect"
	"strings"
	"testing"
)

func decode(t *testing.T, b []byte) map[string]any {
	t.Helper()
	var m map[string]any
	d := json.NewDecoder(strings.NewReader(string(b)))
	d.UseNumber()
	if err := d.Decode(&m); err != nil {
		t.Fatalf("output is not JSON: %v\n%s", err, b)
	}
	return m
}

func TestNormalizeVideoBody(t *testing.T) {
	const gen, vid = "/v1/video/generations", "/v1/videos"
	cases := []struct {
		name, path, body string
		top              map[string]any // 期望的顶层（不含 metadata、model、prompt）
		meta             map[string]any // 期望的 metadata；nil = 期望原样返回
	}{
		{"顶层 duration/resolution 挪进 metadata", gen,
			`{"model":"doubao-seedance-2-0-260128","prompt":"p","duration":4,"resolution":"1080p"}`,
			map[string]any{}, map[string]any{"duration": json.Number("4"), "resolution": "1080p"}},
		{"metadata 已有的不覆盖，顶层同名去掉", gen,
			`{"model":"doubao-seedance-2-5-260628/yys","prompt":"p","duration":8,"resolution":"1080p","metadata":{"resolution":"480p","duration":10}}`,
			map[string]any{}, map[string]any{"duration": json.Number("10"), "resolution": "480p"}},
		{"2.0 什么都没写：补 720p + 5 秒", gen,
			`{"model":"doubao-seedance-2-0-s1-nd/dx","prompt":"p","metadata":{"generate_audio":false}}`,
			map[string]any{}, map[string]any{"generate_audio": false, "resolution": "720p", "duration": json.Number("5")}},
		{"2.5 没写时长不补", gen,
			`{"model":"doubao-seedance-2-5-260628","prompt":"p"}`,
			map[string]any{}, map[string]any{"resolution": "720p"}},
		{"duration -1 保留", gen,
			`{"model":"doubao-seedance-2-0-260128","prompt":"p","metadata":{"duration":-1,"resolution":"480p"}}`,
			nil, nil},
		{"带参考视频不补默认值，但顶层参数照挪", gen,
			`{"model":"doubao-seedance-2-0-260128","prompt":"p","ratio":"9:16","metadata":{"content":[{"type":"video_url","video_url":{"url":"https://x/v.mp4"},"role":"reference_video"}]}}`,
			map[string]any{}, map[string]any{"ratio": "9:16", "content": []any{map[string]any{"type": "video_url", "video_url": map[string]any{"url": "https://x/v.mp4"}, "role": "reference_video"}}}},
		{"draft 只补 480p（样片固定 480p），不补时长", gen,
			`{"model":"doubao-seedance-2-5-260628","prompt":"p","metadata":{"draft":true}}`,
			map[string]any{}, map[string]any{"draft": true, "resolution": "480p"}},
		{"frames 算写了时长", gen,
			`{"model":"doubao-seedance-2-0-260128","prompt":"p","metadata":{"resolution":"720p","frames":121}}`,
			nil, nil},
		{"顶层 seconds 算写了时长（插件会转发）", gen,
			`{"model":"doubao-seedance-2-0-260128","prompt":"p","seconds":"6","metadata":{"resolution":"720p"}}`,
			nil, nil},
		{"/v1/videos size 1920x1080 → 1080p 16:9，seconds 不动", vid,
			`{"model":"doubao-seedance-2-0-260128","prompt":"p","seconds":"4","size":"1920x1080"}`,
			map[string]any{"seconds": "4", "size": "1920x1080"}, map[string]any{"resolution": "1080p", "ratio": "16:9"}},
		{"/v1/videos 竖屏 720x1280", vid,
			`{"model":"doubao-seedance-2-5-260628","prompt":"p","seconds":4,"size":"720x1280"}`,
			map[string]any{"seconds": "4", "size": "720x1280"}, map[string]any{"resolution": "720p", "ratio": "9:16"}},
		{"/v1/videos 854x480 → 480p 16:9", vid,
			`{"model":"doubao-seedance-2-0-260128","prompt":"p","seconds":"4","size":"854x480"}`,
			map[string]any{"seconds": "4", "size": "854x480"}, map[string]any{"resolution": "480p", "ratio": "16:9"}},
		{"/v1/videos 顶层 duration 不挪（插件当 seconds 转发），也不补默认时长", vid,
			`{"model":"doubao-seedance-2-0-260128","prompt":"p","duration":6}`,
			map[string]any{"duration": json.Number("6")}, map[string]any{"resolution": "720p"}},
		{"/v1/videos 什么都没写：补 720p + 5 秒", vid,
			`{"model":"doubao-seedance-2-0-260128","prompt":"p"}`,
			map[string]any{}, map[string]any{"resolution": "720p", "duration": json.Number("5")}},
		{"size 写 720p 字样", vid,
			`{"model":"doubao-seedance-2-0-260128","prompt":"p","seconds":"4","size":"720p"}`,
			map[string]any{"seconds": "4", "size": "720p"}, map[string]any{"resolution": "720p"}},
		{"其它模型不动", gen, `{"model":"Seedance 2.0","prompt":"p","duration":4}`, nil, nil},
		{"非 JSON 不动", vid, `--boundary\r\nContent-Disposition: form-data; name="model"`, nil, nil},
		{"metadata 不是对象不动", gen, `{"model":"doubao-seedance-2-0-260128","prompt":"p","metadata":"x","duration":4}`, nil, nil},
		{"查询路径不动", "/v1/video/generations/task_x", `{"model":"doubao-seedance-2-0-260128","duration":4}`, nil, nil},
		{"参数齐全不动", gen, `{"model":"doubao-seedance-2-0-260128","prompt":"p","metadata":{"resolution":"480p","duration":4}}`, nil, nil},
	}
	for _, c := range cases {
		out, changed, perr := normalizeVideoBody(c.path, []byte(c.body), nil)
		if perr != nil {
			t.Errorf("%s: unexpected error %+v", c.name, perr)
			continue
		}
		if c.meta == nil {
			if changed != nil || string(out) != c.body {
				t.Errorf("%s: 应原样返回，实际改了 %v\n%s", c.name, changed, out)
			}
			continue
		}
		if changed == nil {
			t.Errorf("%s: 应有改动，实际原样返回", c.name)
			continue
		}
		got := decode(t, out)
		meta, _ := got["metadata"].(map[string]any)
		if !reflect.DeepEqual(meta, c.meta) {
			t.Errorf("%s: metadata = %v, want %v", c.name, meta, c.meta)
		}
		for _, k := range []string{"metadata", "model", "prompt"} {
			delete(got, k)
		}
		if !reflect.DeepEqual(got, c.top) {
			t.Errorf("%s: top = %v, want %v", c.name, got, c.top)
		}
	}
}

func TestNormalizeVideoBodyKeepsText(t *testing.T) {
	body := `{"model":"doubao-seedance-2-0-260128","prompt":"<b>猫 & 狗</b> \"引号\"","seed":12345678901234567890,"metadata":{"content":[{"type":"text","text":"a<b"}]}}`
	out, changed, _ := normalizeVideoBody("/v1/video/generations", []byte(body), nil)
	if changed == nil {
		t.Fatal("expected change")
	}
	s := string(out)
	for _, want := range []string{`"prompt":"<b>猫 & 狗</b> \"引号\""`, `"seed":12345678901234567890`, `"text":"a<b"`} {
		if !strings.Contains(s, want) {
			t.Errorf("output lost %s:\n%s", want, s)
		}
	}
	m := decode(t, out)
	if _, top := m["seed"]; top {
		t.Errorf("seed should move into metadata: %s", s)
	}
}

func TestSizeTier(t *testing.T) {
	for in, want := range map[string]string{"3840x2160": "4k", "2160x3840": "4k", "1920*1080": "1080p", "1080x1920": "1080p", "1280x720": "720p", "960x960": "720p", "1112x834": "720p", "1440x1440": "1080p", "1664x1248": "1080p", "864x496": "480p", "1366x760": "720p", "4K": "4k", " 480P ": "480p"} {
		if got, _, _, ok := sizeTier(in); !ok || got != want {
			t.Errorf("sizeTier(%q) = %q,%v want %q", in, got, ok, want)
		}
	}
	for _, bad := range []string{"", "auto", "1280x", "ax720", "0x0", "1280x720x1"} {
		if _, _, _, ok := sizeTier(bad); ok {
			t.Errorf("sizeTier(%q) should fail", bad)
		}
	}
	if r := sizeRatio(1000, 700); r != "" {
		t.Errorf("1000x700 should not match a ratio, got %s", r)
	}
}

func TestVideoResolutionValidation(t *testing.T) {
	const gen, vid = "/v1/video/generations", "/v1/videos"
	lingjing := func(m string) (videoModel, bool) {
		switch m {
		case "seedance2.5", "seedance2.5/fp1":
			return videoModel{Res: []string{"480p", "720p", "1080p"}}, true
		case "Seedance 2.0":
			return videoModel{Res: []string{"480p", "720p", "1080p", "4k"}}, true
		}
		return builtinVideoLookup(m)
	}
	bad := []struct {
		name, path, body, param, want string
	}{
		{"dx 2.5 metadata 760p", gen, `{"model":"doubao-seedance-2-5-s1-nd/dx","prompt":"p","metadata":{"resolution":"760p"}}`, "resolution", "是不是想写 720p"},
		{"yys 2.5 顶层 760p", gen, `{"model":"doubao-seedance-2-5-260628/yys","prompt":"p","resolution":"760p"}`, "resolution", "可选 480p、720p、1080p"},
		{"size 写法不对", vid, `{"model":"doubao-seedance-2-5-260628","prompt":"p","size":"big"}`, "size", "size 写法不对"},
		{"size 不是字符串", vid, `{"model":"doubao-seedance-2-5-260628","prompt":"p","size":1080}`, "size", "size 写法不对"},
		{"resolution 不是字符串", gen, `{"model":"doubao-seedance-2-5-260628","prompt":"p","metadata":{"resolution":720}}`, "resolution", "必须是字符串"},
		{"灵鲸 2.5 4k", gen, `{"model":"seedance2.5/fp1","prompt":"p","metadata":{"resolution":"4k"}}`, "resolution", "seedance2.5/fp1 可选 480p、720p、1080p"},
	}
	for _, c := range bad {
		out, changed, perr := normalizeVideoBody(c.path, []byte(c.body), lingjing)
		if perr == nil {
			t.Errorf("%s: 应报错，实际 changed=%v out=%s", c.name, changed, out)
			continue
		}
		if perr.Status != 400 || perr.Code != "InvalidParameter" || perr.Param != c.param || !strings.Contains(perr.Message, c.want) {
			t.Errorf("%s: got %+v, want param=%s msg~%q", c.name, perr, c.param, c.want)
		}
	}
	ok := []struct {
		name, path, body string
		meta             map[string]any
	}{
		{"大写 720P 改成 720p", gen, `{"model":"doubao-seedance-2-5-260628","prompt":"p","metadata":{"resolution":"720P","duration":5}}`,
			map[string]any{"resolution": "720p", "duration": json.Number("5")}},
		{"灵鲸 Seedance 2.0 4K 放行并改写成 4k", gen, `{"model":"Seedance 2.0","prompt":"p","metadata":{"resolution":"4K","duration":5}}`,
			map[string]any{"resolution": "4k", "duration": json.Number("5")}},
		{"灵鲸只挪参数不补默认值", gen, `{"model":"seedance2.5","prompt":"p","duration":4}`,
			map[string]any{"duration": json.Number("4")}},
		{"灵鲸 /v1/videos size 换算", vid, `{"model":"seedance2.5","prompt":"p","seconds":"4","size":"1280x720"}`,
			map[string]any{"resolution": "720p", "ratio": "16:9"}},
	}
	for _, c := range ok {
		out, changed, perr := normalizeVideoBody(c.path, []byte(c.body), lingjing)
		if perr != nil || changed == nil {
			t.Errorf("%s: perr=%+v changed=%v", c.name, perr, changed)
			continue
		}
		meta, _ := decode(t, out)["metadata"].(map[string]any)
		if !reflect.DeepEqual(meta, c.meta) {
			t.Errorf("%s: metadata = %v, want %v", c.name, meta, c.meta)
		}
	}
	// 灵鲸模型什么都没写：不补默认值，原样转发
	body := `{"model":"seedance2.5","prompt":"p"}`
	if out, changed, perr := normalizeVideoBody(gen, []byte(body), lingjing); perr != nil || changed != nil || string(out) != body {
		t.Errorf("fill=false 应原样转发: %v %v %s", perr, changed, out)
	}
}

func TestVideoBodyEdgeCases(t *testing.T) {
	const gen, vid = "/v1/video/generations", "/v1/videos"
	// resolution 为 null / "" 当没写：运营商线路补 720p
	for _, b := range []string{
		`{"model":"doubao-seedance-2-0-260128","prompt":"p","metadata":{"resolution":null,"duration":4}}`,
		`{"model":"doubao-seedance-2-0-260128","prompt":"p","resolution":"","metadata":{"duration":4}}`,
	} {
		out, _, perr := normalizeVideoBody(gen, []byte(b), nil)
		if perr != nil {
			t.Errorf("null/empty resolution should not error: %+v", perr)
			continue
		}
		meta, _ := decode(t, out)["metadata"].(map[string]any)
		if meta["resolution"] != "720p" {
			t.Errorf("want default 720p, got %v", meta)
		}
	}
	// 顶层 model 写两次（第一个不是表里的）也要拦
	_, _, perr := normalizeVideoBody(gen, []byte(`{"model":"gpt-x","model":"doubao-seedance-2-0-260128","prompt":"p","resolution":"4k"}`), nil)
	if perr == nil || perr.Param != "model" {
		t.Errorf("duplicate model should be rejected: %+v", perr)
	}
	// 顶层 seconds 与 metadata.duration 同时写：以 metadata 为准，去掉顶层 seconds
	out, _, perr := normalizeVideoBody(vid, []byte(`{"model":"doubao-seedance-2-0-260128","prompt":"p","seconds":"8","metadata":{"duration":4,"resolution":"480p"}}`), nil)
	if perr != nil {
		t.Fatal(perr)
	}
	if m := decode(t, out); m["seconds"] != nil {
		t.Errorf("top seconds should be dropped: %s", out)
	}
}

func TestMultipartVideoToJSON(t *testing.T) {
	mk := func(fields [][2]string, file bool) (string, []byte) {
		var buf strings.Builder
		b := "XBOUNDARYX"
		for _, f := range fields {
			buf.WriteString("--" + b + "\r\nContent-Disposition: form-data; name=\"" + f[0] + "\"\r\n\r\n" + f[1] + "\r\n")
		}
		if file {
			buf.WriteString("--" + b + "\r\nContent-Disposition: form-data; name=\"input_reference\"; filename=\"a.png\"\r\nContent-Type: image/png\r\n\r\nPNG\r\n")
		}
		buf.WriteString("--" + b + "--\r\n")
		return "multipart/form-data; boundary=" + b, []byte(buf.String())
	}
	ct, body := mk([][2]string{{"model", "doubao-seedance-2-5-s1-nd/dx"}, {"prompt", "猫 & 狗"}, {"size", "1920x1080"}, {"seconds", "4"},
		{"generate_audio", "false"}, {"metadata", `{"ratio":"16:9"}`}}, false)
	jb, ok := multipartVideoToJSON(ct, body, nil)
	if !ok {
		t.Fatal("should convert")
	}
	m := decode(t, jb)
	if m["prompt"] != "猫 & 狗" || m["seconds"] != "4" || m["generate_audio"] != false || m["size"] != "1920x1080" {
		t.Errorf("bad conversion: %s", jb)
	}
	out, _, perr := normalizeVideoBody("/v1/videos", jb, nil)
	if perr != nil {
		t.Fatal(perr)
	}
	meta, _ := decode(t, out)["metadata"].(map[string]any)
	if meta["resolution"] != "1080p" || meta["ratio"] != "16:9" || meta["generate_audio"] != false {
		t.Errorf("after normalize: %v", meta)
	}
	if m := decode(t, out)["model"]; m != "doubao-seedance-2-5-260628/yys" {
		t.Errorf("multipart 旧名 s1-nd/dx 应换成官方名 /yys: %v", m)
	}
	// 760p 经 multipart 也报 resolution
	ct, body = mk([][2]string{{"model", "doubao-seedance-2-5-260628/yys"}, {"prompt", "p"}, {"resolution", "760p"}}, false)
	jb, _ = multipartVideoToJSON(ct, body, nil)
	if _, _, perr := normalizeVideoBody("/v1/videos", jb, nil); perr == nil || perr.Param != "resolution" {
		t.Errorf("multipart 760p: %+v", perr)
	}
	// 有文件 / 不是表里的模型 / 字段重复：不转换
	ct, body = mk([][2]string{{"model", "doubao-seedance-2-5-260628"}, {"prompt", "p"}}, true)
	if _, ok := multipartVideoToJSON(ct, body, nil); ok {
		t.Error("file part must not convert")
	}
	ct, body = mk([][2]string{{"model", "sora-2"}, {"prompt", "p"}}, false)
	if _, ok := multipartVideoToJSON(ct, body, nil); ok {
		t.Error("unknown model must not convert")
	}
	ct, body = mk([][2]string{{"model", "doubao-seedance-2-5-260628"}, {"prompt", "p"}, {"prompt", "q"}}, false)
	if _, ok := multipartVideoToJSON(ct, body, nil); ok {
		t.Error("duplicate field must not convert")
	}
}

// 运营商线路改名（2026-11-19 /dx → /yys，2026-11-20 *-s1-nd → 火山官方 model-id）：旧名照收，请求体里换成新名；新名、别的模型不动
func TestLegacyVideoModelRename(t *testing.T) {
	cases := []struct{ name, body, want string }{
		{"旧名 2.0 /dx 参数齐全也要换名", `{"model":"doubao-seedance-2-0-s1-nd/dx","prompt":"p","metadata":{"resolution":"480p","duration":4}}`, "doubao-seedance-2-0-260128/yys"},
		{"旧名 2.0 /yys", `{"model":"doubao-seedance-2-0-s1-nd/yys","prompt":"p","metadata":{"resolution":"480p","duration":4}}`, "doubao-seedance-2-0-260128/yys"},
		{"旧名 2.0 本名", `{"model":"doubao-seedance-2-0-s1-nd","prompt":"p","metadata":{"resolution":"480p","duration":4}}`, "doubao-seedance-2-0-260128"},
		{"旧名 2.5 /dx", `{"model":"doubao-seedance-2-5-s1-nd/dx","prompt":"p","metadata":{"resolution":"720p"}}`, "doubao-seedance-2-5-260628/yys"},
		{"旧名 2.5 本名", `{"model":"doubao-seedance-2-5-s1-nd","prompt":"p","metadata":{"resolution":"720p"}}`, "doubao-seedance-2-5-260628"},
	}
	for _, c := range cases {
		for _, path := range []string{"/v1/video/generations", "/v1/videos"} {
			out, changed, perr := normalizeVideoBody(path, []byte(c.body), nil)
			if perr != nil || changed == nil {
				t.Fatalf("%s %s: changed=%v perr=%+v", c.name, path, changed, perr)
			}
			m := decode(t, out)
			if m["model"] != c.want || m["prompt"] != "p" {
				t.Errorf("%s %s: %s", c.name, path, out)
			}
			if !strings.HasPrefix(string(out), `{"model":`) {
				t.Errorf("%s: model 应保持在最前（闸门按前 256KB 找 model）: %s", c.name, out)
			}
			if !strings.Contains(strings.Join(changed, ";"), "model doubao-seedance") {
				t.Errorf("%s: changed 里应记下改名: %v", c.name, changed)
			}
		}
	}
	for _, body := range []string{
		`{"model":"doubao-seedance-2-0-260128/yys","prompt":"p","metadata":{"resolution":"480p","duration":4}}`,
		`{"model":"doubao-seedance-2-0-260128","prompt":"p","metadata":{"resolution":"480p","duration":4}}`,
		`{"model":"Seedance 2.0/dx","prompt":"p","metadata":{"resolution":"480p","duration":4}}`,
	} {
		if _, changed, perr := normalizeVideoBody("/v1/video/generations", []byte(body), nil); changed != nil || perr != nil {
			t.Errorf("不该改: %s → %v %+v", body, changed, perr)
		}
	}
	// 旧名 4k：2026-12-03 起放行（由 shim 分流到官转 t 组），只把模型名换成新名
	out, _, perr := normalizeVideoBody("/v1/video/generations", []byte(`{"model":"doubao-seedance-2-0-s1-nd/dx","prompt":"p","resolution":"4k"}`), nil)
	if perr != nil {
		t.Errorf("旧名 4k 应放行: %+v", perr)
	} else if !strings.Contains(string(out), `"model":"doubao-seedance-2-0-260128/yys"`) || !strings.Contains(string(out), `"resolution":"4k"`) {
		t.Errorf("旧名 4k 改写不对: %s", out)
	}
}
