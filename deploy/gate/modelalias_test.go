package main

import "testing"

func TestModelAlias(t *testing.T) {
	tab := newAliasTable(`{"EP-20261224-abc":"Doubao-Seed-2.1-pro","HeLLo":"hello-site"}`)
	cases := map[string]string{
		"doubao-seed-2-1-pro-260915":   "Doubao-Seed-2.1-pro",
		"DOUBAO-SEED-2-1-TURBO-260628": "Doubao-Seed-2.1-turbo",
		"doubao-seed-2-1-lite-260915":  "Doubao-seed-2.1-lite",
		"ep-20261224-abc":              "Doubao-Seed-2.1-pro",
		"EP-20261224-ABC":              "Doubao-Seed-2.1-pro",
		"hello":                        "hello-site",
		"doubao-seed-2-1-pro":          "doubao-seed-2-1-pro", // 没登记的官方名不动
		"deepseek-v4-flash":            "deepseek-v4-flash",
		"":                             "",
	}
	for in, want := range cases {
		if got := tab.canonical(in); got != want {
			t.Errorf("canonical(%q)=%q want %q", in, got, want)
		}
	}
	// 坏的 GATE_MODEL_ALIASES 不崩，内置别名照常生效
	var nilTab *aliasTable
	if nilTab.canonical("x") != "x" {
		t.Error("nil aliasTable")
	}
	bad := newAliasTable(`not json`)
	if bad.canonical("doubao-seed-2-1-pro-260915") != "Doubao-Seed-2.1-pro" {
		t.Error("builtin alias lost on bad env")
	}
	g := gate{aliases: newAliasTable("")}
	if g.canonicalModel("doubao-seed-2-1-pro-260915") != "Doubao-Seed-2.1-pro" {
		t.Error("gate alias")
	}
}
