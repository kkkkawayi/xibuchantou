package main

// 代理价（2026-11-20）：用户分组 agent 的客户（代理）按代理价计费。
//
// new-api 一个模型名只能有一个价，按用户分组改价只有分组倍率（整体乘一个数），做不到「每条线路比普通价再低 0.1 折」。
// 所以代理价写在另一组模型名上：「模型名~agent」（sync_upstream.py / yys_channels.py 写价格，并建只在 agent 分组可用的孪生渠道）。
// 代理照常写原模型名，闸门查到 Key 属于 agent 分组就把请求体顶层的 model 换成带后缀的名字。
// 2026-12-16 起：只要账号（users.group）是 agent，它的所有 Key 都按代理价——不管令牌自己选了什么分组
// （数据库触发器会把 agent 账号令牌的 group 统一改成空串=跟随用户分组，new-api 才会按 agent 分组路由；
// 闸门这里的 usingGroup 也以用户分组 agent 优先）。
// 普通客户的令牌在 default 分组，孪生渠道对他们不可见，自己写「~agent」也只会报无可用渠道。
//
// 只改 JSON 请求体顶层的 model（对话、生图、视频，含火山原生写法转过来的请求）；multipart（语音识别、图片编辑）
// 和 Gemini 路径里的模型名不改，这些请求代理按普通价走（孪生渠道里也挂着原名）。
// 模型列表（/v1/models）里去掉带后缀的名字，视频任务查询应答里的模型名去掉后缀。

import (
	"bytes"
	"encoding/json"
	"io"
	"log"
	"net/http"
	"strconv"
	"strings"
)

// agentConfig 是 estimates.json 的 agent 段：哪个分组、后缀是什么、哪些模型有代理价。
type agentConfig struct {
	Group  string   `json:"group"`
	Suffix string   `json:"suffix"`
	Models []string `json:"models"`
}

type agentTable struct {
	group, suffix string
	models        map[string]bool
}

func newAgentTable(c *agentConfig) *agentTable {
	if c == nil || c.Group == "" || c.Suffix == "" {
		return nil
	}
	t := &agentTable{group: c.Group, suffix: c.Suffix, models: make(map[string]bool, len(c.Models))}
	for _, m := range c.Models {
		t.models[m] = true
	}
	return t
}

// usingGroup 返回代理价判定用的分组：
// 用户分组是 agent（代理账号）时一律返回 agent —— 该账号的所有 Key 都按代理价，令牌分组不再影响；
// 否则与 new-api 一致：令牌选了分组用令牌的，没选用用户的。
func usingGroup(userGroup, tokenGroup string) string {
	ug := strings.TrimSpace(userGroup)
	if ug == "agent" {
		return "agent"
	}
	if tg := strings.TrimSpace(tokenGroup); tg != "" {
		return tg
	}
	return ug
}

// agentModel：这个分组的这次请求该换成哪个模型名；不换返回 ""
func (t *agentTable) agentModel(group, model string) string {
	if t == nil || group != t.group || model == "" || strings.HasSuffix(model, t.suffix) || !t.models[model] {
		return ""
	}
	return model + t.suffix
}

// parseLimits：令牌「模型限制」列（逗号分隔）→ 集合
func parseLimits(s string) map[string]bool {
	m := map[string]bool{}
	for _, x := range strings.Split(s, ",") {
		if x = strings.TrimSpace(x); x != "" {
			m[x] = true
		}
	}
	return m
}

// stripAgent 去掉模型名里的代理后缀（样片转成片比对模型、给客户看的应答里用）
func stripAgent(model string) string {
	return strings.TrimSuffix(model, defaultAgentSuffix)
}

const defaultAgentSuffix = "~agent"

// topLevelModelSpan 同 topLevelModel，另外返回顶层 model 的值（含引号）在已读字节里的起止位置；没找到时 start = -1
func topLevelModelSpan(body io.Reader, limit int64) (model string, scanned []byte, start, end int) {
	var buf bytes.Buffer
	dec := json.NewDecoder(io.TeeReader(io.LimitReader(body, limit), &buf))
	start, end = -1, -1
	tok, err := dec.Token()
	if d, ok := tok.(json.Delim); err != nil || !ok || d != '{' {
		return "", buf.Bytes(), -1, -1
	}
	depth, expectKey, key, keyEnd := 1, true, "", int64(0)
	for {
		tok, err := dec.Token()
		if err != nil {
			return "", buf.Bytes(), -1, -1
		}
		d, isDelim := tok.(json.Delim)
		if depth == 1 {
			if expectKey {
				if isDelim {
					return "", buf.Bytes(), -1, -1
				}
				key, _ = tok.(string)
				keyEnd = dec.InputOffset()
				expectKey = false
				continue
			}
			if isDelim && (d == '{' || d == '[') {
				depth++
				continue
			}
			if v, ok := tok.(string); ok && key == "model" {
				b := buf.Bytes()
				valEnd := int(dec.InputOffset())
				if valEnd > len(b) || int(keyEnd) > valEnd {
					return v, b, -1, -1
				}
				q := bytes.IndexByte(b[keyEnd:valEnd], '"')
				if q < 0 {
					return v, b, -1, -1
				}
				return v, b, int(keyEnd) + q, valEnd
			}
			expectKey = true
			continue
		}
		if isDelim {
			if d == '{' || d == '[' {
				depth++
			} else {
				depth--
				if depth == 1 {
					expectKey = true
				}
			}
		}
	}
}

// replaceSpan 把 scanned[start:end]（顶层 model 的值）换成新名字的 JSON 字符串
func replaceSpan(scanned []byte, start, end int, name string) ([]byte, bool) {
	if start < 0 || end > len(scanned) || start >= end {
		return nil, false
	}
	tok, err := encodeJSON(name)
	if err != nil {
		return nil, false
	}
	out := make([]byte, 0, len(scanned)+len(tok))
	out = append(out, scanned[:start]...)
	out = append(out, tok...)
	out = append(out, scanned[end:]...)
	return out, true
}

// isJSONRequest：只改 JSON 请求体（multipart / 表单不动）
func isJSONRequest(r *http.Request) bool {
	ct := strings.ToLower(r.Header.Get("Content-Type"))
	return ct == "" || strings.HasPrefix(ct, "application/json") || strings.Contains(ct, "+json")
}

// setBody 换请求体，长度已知时同步 Content-Length
func setBody(r *http.Request, head []byte, rest io.ReadCloser, delta int) {
	r.Body = struct {
		io.Reader
		io.Closer
	}{io.MultiReader(bytes.NewReader(head), rest), rest}
	if r.ContentLength >= 0 {
		r.ContentLength += int64(delta)
		r.Header.Set("Content-Length", strconv.FormatInt(r.ContentLength, 10))
	}
}

// stripAgentModelList：/v1/models 应答里去掉带后缀的模型（代理看到的还是原名）
func stripAgentModelList(body []byte, suffix string) ([]byte, bool) {
	if suffix == "" || !bytes.Contains(body, []byte(suffix)) {
		return body, false
	}
	var d map[string]json.RawMessage
	if json.Unmarshal(body, &d) != nil {
		return body, false
	}
	var items []json.RawMessage
	if json.Unmarshal(d["data"], &items) != nil {
		return body, false
	}
	kept := items[:0]
	for _, it := range items {
		var m struct {
			ID string `json:"id"`
		}
		if json.Unmarshal(it, &m) == nil && strings.HasSuffix(m.ID, suffix) {
			continue
		}
		kept = append(kept, it)
	}
	raw, err := json.Marshal(kept)
	if err != nil {
		return body, false
	}
	d["data"] = raw
	out, err := json.Marshal(d)
	if err != nil {
		return body, false
	}
	return out, true
}

// rewriteAgent：agent 分组的 Key 请求有代理价的模型时，把请求体顶层 model 换成「名字~agent」。
// scanned / rest 是 topLevelModelSpan 读过的前缀和剩下的流，start / end 是 model 值在前缀里的位置
func (g *gate) rewriteAgent(r *http.Request, info keyInfo, model string, scanned []byte, rest io.ReadCloser, start, end int) bool {
	g.estMu.RLock()
	at := g.agent
	g.estMu.RUnlock()
	am := at.agentModel(info.group, model)
	if am == "" || !isJSONRequest(r) {
		return false
	}
	if info.limits != nil && !info.limits[am] {
		// 令牌开了模型限制、里面没有代理价名：换了宿主会回 403，不换（按普通价）。monitor 在代理保存令牌时会自动补上代理价名
		log.Printf("agent price skipped user=%d model %s: token model limits lack %s", info.userID, model, am)
		return false
	}
	nb, ok := replaceSpan(scanned, start, end, am)
	if !ok {
		return false
	}
	setBody(r, nb, rest, len(nb)-len(scanned))
	log.Printf("agent price user=%d model %s→%s", info.userID, model, am)
	return true
}

// hideAgentNames 是反向代理的 ModifyResponse：/v1/models 去掉带后缀的模型；视频接口应答里的模型名去掉后缀
// （任务记录里存的是换过名的「名字~agent」）。任何异常都原样放行。
func hideAgentNames(resp *http.Response) {
	req := resp.Request
	if req == nil || resp.StatusCode != http.StatusOK || resp.Header.Get("Content-Encoding") != "" ||
		!strings.Contains(resp.Header.Get("Content-Type"), "json") {
		return
	}
	models := req.Method == http.MethodGet && (req.URL.Path == "/v1/models" || req.URL.Path == "/v1/models/")
	if !models && !isVideoPath(req.URL.Path) {
		return
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, 8<<20+1))
	if err != nil || len(body) > 8<<20 {
		resp.Body = struct {
			io.Reader
			io.Closer
		}{io.MultiReader(bytes.NewReader(body), resp.Body), resp.Body}
		return
	}
	resp.Body.Close()
	if models {
		body, _ = stripAgentModelList(body, defaultAgentSuffix)
	} else if bytes.Contains(body, []byte(defaultAgentSuffix+`"`)) {
		body = bytes.ReplaceAll(body, []byte(defaultAgentSuffix+`"`), []byte(`"`))
	}
	resp.Body = io.NopCloser(bytes.NewReader(body))
	resp.ContentLength = int64(len(body))
	resp.Header.Set("Content-Length", strconv.Itoa(len(body)))
}
