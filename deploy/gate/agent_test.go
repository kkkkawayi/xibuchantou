package main

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func agentGate() *gate {
	return &gate{agent: newAgentTable(&agentConfig{Group: "agent", Suffix: "~agent",
		Models: []string{"doubao-seedance-2-0-260128", "doubao-seedance-2-0-260128/yys", "deepseek-v4-flash", "deepseek-v4-flash/xy2"}})}
}

func TestTopLevelModelSpan(t *testing.T) {
	cases := []struct{ body, want string }{
		{`{"model":"deepseek-v4-flash","messages":[]}`, "deepseek-v4-flash"},
		{`{ "messages":[{"model":"fake"}], "model" :  "deepseek-v4-flash" , "stream":true}`, "deepseek-v4-flash"},
		{`{"metadata":{"model":"x"},"model":"doubao-seedance-2-0-260128"}`, "doubao-seedance-2-0-260128"},
		{"{\n  \"model\":\"deepseek-v4-flash\"\n}", "deepseek-v4-flash"},
	}
	for _, c := range cases {
		m, scanned, s, e := topLevelModelSpan(strings.NewReader(c.body), 256<<10)
		if m != c.want || s < 0 || string(scanned[s:e]) != `"`+c.want+`"` {
			t.Fatalf("%s: model=%q span=%q", c.body, m, func() string {
				if s < 0 {
					return ""
				}
				return string(scanned[s:e])
			}())
		}
		nb, ok := replaceSpan(scanned, s, e, c.want+"~agent")
		var d map[string]any
		if !ok || json.Unmarshal(nb, &d) != nil || d["model"] != c.want+"~agent" {
			t.Errorf("replace %s → %s", c.body, nb)
		}
	}
	// 转义写法：整段替换，替换后仍是合法 JSON
	body := `{"model":"deepseek-v4-\u0066lash","x":1}`
	m, scanned, s, e := topLevelModelSpan(strings.NewReader(body), 256<<10)
	if m != "deepseek-v4-flash" {
		t.Fatalf("escaped model = %q", m)
	}
	nb, _ := replaceSpan(scanned, s, e, "deepseek-v4-flash~agent")
	if !bytes.Contains(nb, []byte(`"model":"deepseek-v4-flash~agent","x":1`)) {
		t.Errorf("escaped replace: %s", nb)
	}
	if m, _, s, _ := topLevelModelSpan(strings.NewReader(`{"messages":[]}`), 1024); m != "" || s != -1 {
		t.Error("no model must give -1")
	}
}

func TestAgentModelRules(t *testing.T) {
	at := agentGate().agent
	if at.agentModel("agent", "deepseek-v4-flash") != "deepseek-v4-flash~agent" {
		t.Error("agent should rewrite")
	}
	for _, c := range [][2]string{{"default", "deepseek-v4-flash"}, {"", "deepseek-v4-flash"}, {"agent", "unknown-model"},
		{"agent", "deepseek-v4-flash~agent"}, {"vip", "doubao-seedance-2-0-260128"}} {
		if got := at.agentModel(c[0], c[1]); got != "" {
			t.Errorf("%v should not rewrite, got %q", c, got)
		}
	}
	var nilT *agentTable
	if nilT.agentModel("agent", "deepseek-v4-flash") != "" {
		t.Error("nil table must not rewrite")
	}
	// 2026-12-16：代理账号（userGroup=agent）不管令牌分组写什么都按 agent；其他用户沿用令牌分组优先
	if usingGroup("agent", "") != "agent" || usingGroup("agent", "default") != "agent" || usingGroup("agent", "vip") != "agent" ||
		usingGroup("default", " ") != "default" || usingGroup("default", "vip") != "vip" || usingGroup("vip", "") != "vip" {
		t.Error("usingGroup")
	}
	if baseVideoModel("doubao-seedance-2-5-260628/yys~agent") != "doubao-seedance-2-5-260628" ||
		baseVideoModel("doubao-seedance-2-5-s1-nd/dx") != "doubao-seedance-2-5-260628" {
		t.Errorf("baseVideoModel: %q", baseVideoModel("doubao-seedance-2-5-260628/yys~agent"))
	}
}

func TestRewriteAgentRequest(t *testing.T) {
	g := agentGate()
	body := `{"model":"doubao-seedance-2-0-260128","prompt":"猫","metadata":{"resolution":"480p","duration":4}}`
	r := httptest.NewRequest(http.MethodPost, "/v1/video/generations", strings.NewReader(body))
	r.Header.Set("Content-Type", "application/json")
	rest := r.Body
	model, scanned, s, e := topLevelModelSpan(rest, 256<<10)
	setBody(r, scanned, rest, 0)
	if !g.rewriteAgent(r, keyInfo{userID: 7, group: "agent"}, model, scanned, rest, s, e) {
		t.Fatal("should rewrite")
	}
	got, _ := io.ReadAll(r.Body)
	want := strings.Replace(body, `260128"`, `260128~agent"`, 1)
	if string(got) != want || r.ContentLength != int64(len(want)) || r.Header.Get("Content-Length") != itoa(len(want)) {
		t.Errorf("got %s (len %d, header %s)", got, r.ContentLength, r.Header.Get("Content-Length"))
	}
	// 令牌开了模型限制、里面没有代理价名：不换（换了宿主回 403）；有就换
	for _, c := range []struct {
		limits map[string]bool
		want   bool
	}{{map[string]bool{"deepseek-v4-flash": true}, false}, {map[string]bool{"deepseek-v4-flash": true, "deepseek-v4-flash~agent": true}, true}} {
		r := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", strings.NewReader(`{"model":"deepseek-v4-flash"}`))
		r.Header.Set("Content-Type", "application/json")
		rest := r.Body
		model, scanned, s, e := topLevelModelSpan(rest, 256<<10)
		setBody(r, scanned, rest, 0)
		if got := g.rewriteAgent(r, keyInfo{group: "agent", limits: c.limits}, model, scanned, rest, s, e); got != c.want {
			t.Errorf("limits %v: rewrite=%v want %v", c.limits, got, c.want)
		}
	}
	if l := parseLimits(" a, b ,,c"); !l["a"] || !l["b"] || !l["c"] || len(l) != 3 {
		t.Errorf("parseLimits %v", l)
	}
	// 普通客户 / multipart：不改
	for _, c := range []struct {
		group, ctype string
	}{{"default", "application/json"}, {"agent", "multipart/form-data; boundary=x"}} {
		r := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", strings.NewReader(`{"model":"deepseek-v4-flash"}`))
		r.Header.Set("Content-Type", c.ctype)
		rest := r.Body
		model, scanned, s, e := topLevelModelSpan(rest, 256<<10)
		setBody(r, scanned, rest, 0)
		if g.rewriteAgent(r, keyInfo{group: c.group}, model, scanned, rest, s, e) {
			t.Errorf("%v must not rewrite", c)
		}
		got, _ := io.ReadAll(r.Body)
		if string(got) != `{"model":"deepseek-v4-flash"}` {
			t.Errorf("%v body changed: %s", c, got)
		}
	}
}

func itoa(n int) string { b, _ := json.Marshal(n); return string(b) }

func TestHideAgentNames(t *testing.T) {
	mk := func(method, path, body string) *http.Response {
		req := httptest.NewRequest(method, path, nil)
		return &http.Response{StatusCode: 200, Request: req, Header: http.Header{"Content-Type": {"application/json"}},
			Body: io.NopCloser(strings.NewReader(body)), ContentLength: int64(len(body))}
	}
	resp := mk("GET", "/v1/models", `{"data":[{"id":"deepseek-v4-flash","object":"model"},{"id":"deepseek-v4-flash~agent","object":"model"}],"object":"list","success":true}`)
	hideAgentNames(resp)
	b, _ := io.ReadAll(resp.Body)
	if strings.Contains(string(b), "~agent") || !strings.Contains(string(b), `"deepseek-v4-flash"`) || resp.ContentLength != int64(len(b)) {
		t.Errorf("models: %s", b)
	}
	resp = mk("GET", "/v1/video/generations/task_abc", `{"code":"success","data":{"task_id":"task_abc","model":"doubao-seedance-2-0-260128~agent","status":"SUCCESS"}}`)
	hideAgentNames(resp)
	b, _ = io.ReadAll(resp.Body)
	if !strings.Contains(string(b), `"model":"doubao-seedance-2-0-260128"`) {
		t.Errorf("task: %s", b)
	}
	// 其它路径原样
	body := `{"choices":[{"message":{"content":"a~agent\"b"}}]}`
	resp = mk("POST", "/v1/chat/completions", body)
	hideAgentNames(resp)
	b, _ = io.ReadAll(resp.Body)
	if string(b) != body {
		t.Errorf("chat changed: %s", b)
	}
}
