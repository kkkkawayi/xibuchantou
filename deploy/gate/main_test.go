package main

import (
	"io"
	"strings"
	"testing"
)

func TestTopLevelModel(t *testing.T) {
	cases := []struct{ name, body, want string }{
		{"model first", `{"model":"claude-opus-5","messages":[{"role":"user","content":"hi"}]}`, "claude-opus-5"},
		{"model last", `{"messages":[{"role":"user","content":"hi"}],"stream":true,"model":"gpt-6.1-sol"}`, "gpt-6.1-sol"},
		{"nested decoy before real", `{"metadata":{"model":"deepseek-flash"},"model":"claude-fable-5"}`, "claude-fable-5"},
		{"decoy inside message text", `{"messages":[{"role":"user","content":"\"model\":\"deepseek-flash\""}],"model":"claude-fable-5"}`, "claude-fable-5"},
		{"decoy in array of objects", `{"input":[{"model":"deepseek-flash"}],"model":"gpt-6-astra"}`, "gpt-6-astra"},
		{"no model", `{"messages":[]}`, ""},
		{"not an object", `[1,2,3]`, ""},
		{"broken json", `{"model":`, ""},
		{"non-string model", `{"model":123,"x":1}`, ""},
	}
	for _, c := range cases {
		r := strings.NewReader(c.body)
		got, scanned := topLevelModel(r, 256<<10)
		rest, _ := io.ReadAll(r)
		if got != c.want {
			t.Errorf("%s: got %q want %q", c.name, got, c.want)
		}
		if string(scanned)+string(rest) != c.body {
			t.Errorf("%s: body not preserved", c.name)
		}
	}
	// 超过扫描上限：找不到就返回空，且读走的字节仍然完整可回放
	big := `{"messages":[{"content":"` + strings.Repeat("x", 300<<10) + `"}],"model":"claude-opus-5"}`
	r := strings.NewReader(big)
	got, scanned := topLevelModel(r, 256<<10)
	rest, _ := io.ReadAll(r)
	if got != "" || string(scanned)+string(rest) != big {
		t.Errorf("over-limit body: got %q, preserved=%v", got, string(scanned)+string(rest) == big)
	}
}
