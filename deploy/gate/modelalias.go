package main

// 官方模型名 → 站内模型名（2026-12-24）。
//
// 客户按火山方舟官方接口写代码时，model 字段填的是官方 model id（如 doubao-seed-2-1-pro-260915）
// 或自己在方舟上建的推理接入点（ep-…）；站内渠道/定价用的是自己的模型名（Doubao-Seed-2.1-pro 等）。
// 闸门在进 new-api 之前把顶层 model 换成站内名，之后的余额并发预估、代理价换名、new-api 路由
// 和计费都按站内名走。
//
// 内置的是火山方舟官方 model id（2026-12 实测返回的实际型号，见 reports/model-test-20261108.md）；
// 还可以用环境变量 GATE_MODEL_ALIASES 追加（JSON 对象，{"官方名":"站内名"}，如自家 ep- 接入点），
// 键不区分大小写。

import (
	"encoding/json"
	"log"
	"strings"
)

var builtinModelAliases = map[string]string{
	"doubao-seed-2-1-pro-260915":   "Doubao-Seed-2.1-pro",
	"doubao-seed-2-1-turbo-260628": "Doubao-Seed-2.1-turbo",
	"doubao-seed-2-1-lite-260915":  "Doubao-seed-2.1-lite",
}

type aliasTable struct {
	m map[string]string // lower(alias) -> 站内模型名
}

func newAliasTable(extraJSON string) *aliasTable {
	t := &aliasTable{m: make(map[string]string, len(builtinModelAliases))}
	for k, v := range builtinModelAliases {
		if k = strings.ToLower(strings.TrimSpace(k)); k != "" && v != "" {
			t.m[k] = v
		}
	}
	if raw := strings.TrimSpace(extraJSON); raw != "" {
		var extra map[string]string
		if err := json.Unmarshal([]byte(raw), &extra); err != nil {
			log.Printf("GATE_MODEL_ALIASES invalid, ignored: %v", err)
		} else {
			for k, v := range extra {
				if k = strings.ToLower(strings.TrimSpace(k)); k != "" && v != "" {
					t.m[k] = strings.TrimSpace(v)
				}
			}
		}
	}
	if len(t.m) > 0 {
		log.Printf("model aliases: %d entries", len(t.m))
	}
	return t
}

// canonical 返回站内模型名；没有别名时原样返回。
func (t *aliasTable) canonical(model string) string {
	if t == nil || model == "" {
		return model
	}
	if v, ok := t.m[strings.ToLower(strings.TrimSpace(model))]; ok && v != "" {
		return v
	}
	return model
}

func (g *gate) canonicalModel(model string) string {
	return g.aliases.canonical(model)
}
