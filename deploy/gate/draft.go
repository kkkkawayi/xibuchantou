package main

// 样片模式（draft，2026-11-20）。火山 Seedance 2.5 的两步出片：
//  1. 样片：请求带 draft=true，只出 480p，便宜；
//  2. 转成片：content 里只放 {"type":"draft_task","draft_task":{"id":"cgt-…"}}，上游沿用样片的提示词、素材、时长、
//     比例、种子、声音，出 1080p。duration / ratio / seed / generate_audio / camera_fixed 都不能再传，也不能带文字或其他素材，
//     resolution 必须写 1080p（运营商线路不写也报错）。以上都是 2026-11-20 对运营商线路逐项实测的。
//
// 第 1 步本来就能走（draft 在 metadata 里会被豆包插件原样转发）。第 2 步宿主走不通：
//   - /v1/video/generations 要求 prompt 非空（宿主自己校验，报 prompt is required）；
//   - 内置豆包插件（1.3.0）见到 draft_task 会去「宿主记录的原任务」里换上游 ID，只有插件自带的 /doubao/… 原生路由
//     才会填原任务，而那条路由只认官方模型名（s1-nd 回 not served by this plugin），所以一律报 origin task is unavailable。
//
// 做法（只对 videoModel.Draft=true 的模型，即运营商线路 2.5；它的渠道 base_url 指向本进程的上游转接 upshim）：
//   - 闸门（这里）：确认样片任务属于本人、已成功、确实是样片、和成片同一个模型、没过有效期（火山官方：2026-10-28 10:00
//     北京时间及之后创建的样片 14 天，之前的 7 天）；然后**按白名单重建请求体**
//     （顶层只有 model / 占位 prompt / metadata，客户写的其它字段一律不带，防止用 "Seconds" 这类宿主认、闸门不认的写法压低预扣），
//     draft_task 换成插件不认识的 relay_draft_task（带 HMAC 签名和 10 分钟有效期，密钥只在本进程内存或 GATE_DRAFT_KEY 里），
//     metadata.duration 写成样片的实际时长（只为让宿主按真实时长预扣，不然 2.5 没写时长按 30 秒 1080p 预扣约 ¥74）。
//   - 上游转接（upshim.go）：提交请求里出现签名正确、没过期的 relay_draft_task 时，content 只留这一项并改回 draft_task，
//     删掉插件补的占位文字和 duration 等，再发给上游；签名不对或过期的直接在本地回 400，不发上游。
//     客户自己写 relay_draft_task 闸门直接拒（就算绕过了也没有签名）。
//
// 所有客户共用一个上游 key，上游只校验「样片属于这个 key」，所以归属必须由本站按账号查。

import (
	"bytes"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"math"
	"net/http"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// 样片有效期从 7 天改为 14 天的分界（火山官方文档，2026-11-24 版）
var draftAgeSwitch = time.Date(2026, 10, 28, 2, 0, 0, 0, time.UTC)

func draftValidFor(created time.Time) time.Duration {
	if created.Before(draftAgeSwitch) {
		return draftMaxAgeOld
	}
	return draftMaxAge
}

const (
	draftMarker    = "relay_draft_task"
	draftPrompt    = "draft_task"        // 占位 prompt：只为过宿主的非空校验，上游转接会删掉
	draftMaxAge    = 14 * 24 * time.Hour // 官方：2026-10-28 10:00（UTC+8）及之后创建的样片 14 天有效
	draftMaxAgeOld = 7 * 24 * time.Hour  // 此前创建的仍是 7 天
	draftMarkerTTL = 10 * time.Minute
	// 1080p 每秒 token（官方公式 宽×高×24÷1024；上游成片比请求时长多 1 帧）与闸门预估表的口径（108,900 token = 720p·5 秒 16:9，按最贵档）
	draftTokensPerSec1080 = 1920 * 1080 * 24 / 1024
	draftFrameTokens1080  = 1920 * 1080 / 1024
	estTokensBasis        = 108900
)

// 样片转成片时不能再传的字段（2026-11-20 运营商线路实测，上游逐个回 "<字段> is not supported for draft_task"）
var draftFinalForbidden = []string{"duration", "ratio", "seed", "generate_audio", "camera_fixed", "frames"}

// 成片可以带上的 metadata 字段（其余一律不转发）
var draftFinalAllowed = []string{"watermark", "return_last_frame", "output_format", "service_tier", "execution_expires_after",
	"callback_url", "priority", "safety_identifier"}

var (
	draftIDRe   = regexp.MustCompile(`^(cgt-[A-Za-z0-9\-]{1,64}|task_[A-Za-z0-9]{1,64})$`)
	draftKey    = newDraftKey()
	draftClient = &http.Client{Timeout: 8 * time.Second}
)

func newDraftKey() []byte {
	if k := os.Getenv("GATE_DRAFT_KEY"); len(k) >= 16 {
		return []byte(k)
	}
	b := make([]byte, 32)
	if _, err := rand.Read(b); err != nil {
		panic(err)
	}
	return b
}

func draftSig(id string, exp int64) string {
	m := hmac.New(sha256.New, draftKey)
	fmt.Fprintf(m, "%s|%d", id, exp)
	return hex.EncodeToString(m.Sum(nil))[:32]
}

func contentItems(raw json.RawMessage) ([]map[string]json.RawMessage, bool) {
	if len(bytes.TrimSpace(raw)) == 0 || !bytes.Contains(raw, []byte(`"draft_task"`)) && !bytes.Contains(raw, []byte(draftMarker)) {
		return nil, false
	}
	var items []map[string]json.RawMessage
	if json.Unmarshal(raw, &items) != nil {
		return nil, false
	}
	return items, true
}

func itemType(it map[string]json.RawMessage) string {
	t, _ := rawString(it["type"])
	return t
}

// hasDraftTask：metadata.content 里有没有 type=draft_task 的项。
func hasDraftTask(raw json.RawMessage) bool {
	items, ok := contentItems(raw)
	if !ok {
		return false
	}
	for _, it := range items {
		if itemType(it) == "draft_task" {
			return true
		}
	}
	return false
}

func draftErr(param, msg string) *paramError {
	return &paramError{Status: 400, Code: "InvalidParameter", Param: param, Message: msg}
}

// checkDraftFinal 按上游规则检查样片转成片的写法（不联网）。meta 是已经把顶层参数挪进去之后的 metadata。
func checkDraftFinal(generations bool, model string, vm videoModel, top, meta map[string]json.RawMessage) *paramError {
	if !generations {
		return draftErr("content", "样片转成片（draft_task）请用 POST /v1/video/generations 或 POST /api/v3/contents/generations/tasks")
	}
	if vm.Draft == nil {
		return draftErr("content", fmt.Sprintf("%s 这条线路暂不支持样片转成片（draft_task），目前只有 doubao-seedance-2-5-260628 支持", model))
	}
	if !*vm.Draft {
		return draftErr("content", fmt.Sprintf("%s 不支持样片模式（draft / draft_task），目前只有 Seedance 2.5（doubao-seedance-2-5-260628）支持", model))
	}
	only := "使用 draft_task 时 content 里只能有这一项：成片会沿用样片的提示词和素材，不能再带文字、图片、视频或音频（要改请重新生成样片）"
	items, _ := contentItems(meta["content"])
	if len(items) != 1 || itemType(items[0]) != "draft_task" {
		return draftErr("content", only)
	}
	var dt struct {
		ID string `json:"id"`
	}
	if json.Unmarshal(items[0]["draft_task"], &dt) != nil || strings.TrimSpace(dt.ID) == "" {
		return draftErr("content[0].draft_task.id", "draft_task.id 必填：填样片任务的 ID（cgt-… 或 task_…）")
	}
	if !draftIDRe.MatchString(strings.TrimSpace(dt.ID)) {
		return draftErr("content[0].draft_task.id", fmt.Sprintf("draft_task.id 写法不对：%q，应为样片任务的 cgt-… 或 task_…", dt.ID))
	}
	for _, k := range []string{"images", "image", "input_reference"} {
		if v, has := top[k]; has && !isBlank(v) && string(bytes.TrimSpace(v)) != "[]" {
			return draftErr(k, only)
		}
	}
	if p, has := top["prompt"]; has {
		if s, _ := rawString(p); strings.TrimSpace(s) != "" {
			return draftErr("prompt", "样片转成片会沿用样片的提示词，不要再传 prompt（要改提示词请重新生成样片）")
		}
	}
	if v, has := top["size"]; has && !isBlank(v) {
		return draftErr("size", "样片转成片固定出 1080p、比例沿用样片，不要写 size（可以写 resolution: 1080p 或不写）")
	}
	// null 按「没写」处理（官方 SDK 会把没传的参数都发成 null）
	if v, has := top["seconds"]; has && !isBlank(v) {
		return draftErr("seconds", "样片转成片会沿用样片的时长，不能再传 seconds / duration（要改请重新生成样片）")
	}
	for _, k := range draftFinalForbidden {
		if v, has := meta[k]; has && string(bytes.TrimSpace(v)) != "null" {
			return draftErr(k, fmt.Sprintf("样片转成片会沿用样片的 %s，不能再传（要改请重新生成样片）", k))
		}
	}
	if string(bytes.TrimSpace(meta["draft"])) == "true" {
		return draftErr("draft", "转成片时不要写 draft: true（draft: true 是生成样片用的）")
	}
	if raw, has := meta["resolution"]; has && !isBlank(raw) {
		if s, _ := rawString(raw); normRes(s) != "1080p" {
			return &paramError{Status: 400, Code: "InvalidParameter", Param: "resolution",
				Message: fmt.Sprintf("样片转成片只出 1080p，resolution 请写 1080p 或不写（收到 %q）", s), Allowed: []string{"1080p"}}
		}
	}
	return nil
}

// parseMeta 取 metadata：对象，或宿主同样接受的「JSON 字符串形式」。没写返回空对象；解不开返回 ok=false。
func parseMeta(raw json.RawMessage) (map[string]json.RawMessage, bool) {
	meta := map[string]json.RawMessage{}
	if len(bytes.TrimSpace(raw)) == 0 || string(bytes.TrimSpace(raw)) == "null" {
		return meta, true
	}
	if s, isStr := rawString(raw); isStr {
		raw = json.RawMessage(s)
	}
	if json.Unmarshal(raw, &meta) != nil || meta == nil {
		return nil, false
	}
	return meta, true
}

// draftFinalRequest：/v1/video/generations 请求体里的样片转成片信息（model、样片 ID）。不是样片转成片返回 ok=false。
func draftFinalRequest(body []byte) (model, id string, ok bool) {
	if !bytes.Contains(body, []byte("draft_task")) {
		return "", "", false
	}
	top, _, _, parsed := topLevelPairs(bytes.TrimSpace(body))
	if !parsed {
		return "", "", false
	}
	meta, mok := parseMeta(top["metadata"])
	if !mok {
		return "", "", false
	}
	items, _ := contentItems(meta["content"])
	for _, it := range items {
		if itemType(it) != "draft_task" {
			continue
		}
		var dt struct {
			ID string `json:"id"`
		}
		json.Unmarshal(it["draft_task"], &dt)
		model, _ = rawString(top["model"])
		return model, strings.TrimSpace(dt.ID), true
	}
	return "", "", false
}

// draftInfo 是宿主 GET /v1/video/generations/{task_id} 应答里用得到的部分（字段类型宽松解析）。
type draftInfo struct {
	TaskID, Status, UpstreamModel, OriginModel, CGT string
	UserID                                          int64
	Draft                                           bool
	Seconds                                         int
	Created                                         int64 // unix 秒
}

func anyInt(v any) (int64, bool) {
	switch x := v.(type) {
	case json.Number:
		f, err := x.Float64()
		return int64(math.Round(f)), err == nil
	case string:
		f, err := strconv.ParseFloat(strings.TrimSpace(x), 64)
		return int64(math.Round(f)), err == nil
	}
	return 0, false
}

func anyStr(v any) string {
	s, _ := v.(string)
	return s
}

func anyMap(v any) map[string]any {
	m, _ := v.(map[string]any)
	return m
}

func unixSec(v int64) int64 {
	if v > 1e12 { // 毫秒
		return v / 1000
	}
	return v
}

func parseDraftTask(b []byte) (*draftInfo, bool) {
	dec := json.NewDecoder(bytes.NewReader(b))
	dec.UseNumber()
	var root map[string]any
	if dec.Decode(&root) != nil || anyStr(root["code"]) != "success" {
		return nil, false
	}
	d := anyMap(root["data"])
	if d == nil {
		return nil, false
	}
	info := &draftInfo{TaskID: anyStr(d["task_id"]), Status: anyStr(d["status"])}
	info.UserID, _ = anyInt(d["user_id"])
	if p := anyMap(d["properties"]); p != nil {
		info.UpstreamModel, info.OriginModel = anyStr(p["upstream_model_name"]), anyStr(p["origin_model_name"])
	}
	up := anyMap(d["data"])
	if up == nil {
		up = map[string]any{}
	}
	info.CGT = anyStr(up["id"])
	switch x := up["draft"].(type) {
	case bool:
		info.Draft = x
	case string:
		info.Draft = strings.EqualFold(x, "true")
	}
	if s, ok := anyInt(up["duration"]); ok && s > 0 {
		info.Seconds = int(s)
	} else if s, ok := anyInt(anyMap(up["usage"])["duration"]); ok && s > 0 {
		info.Seconds = int(s)
	}
	if c, ok := anyInt(up["created_at"]); ok && c > 0 {
		info.Created = unixSec(c)
	} else if c, ok := anyInt(d["submit_time"]); ok && c > 0 {
		info.Created = unixSec(c)
	} else if c, ok := anyInt(d["created_at"]); ok && c > 0 {
		info.Created = unixSec(c)
	}
	return info, true
}

// fetchDraft 用客户自己的 key 向宿主查任务（宿主只返回本人的任务；带上客户来源 IP，令牌设了 IP 白名单也能查）。
// 返回 (任务, 0) 或 (nil, 401 / 404 / 429 / 503)。
func (g *gate) fetchDraft(r *http.Request, key, taskID string) (*draftInfo, int) {
	req, err := http.NewRequestWithContext(r.Context(), http.MethodGet, strings.TrimRight(g.upstream.String(), "/")+videoGenPrefix+taskID, nil)
	if err != nil {
		return nil, 503
	}
	req.Header.Set("Authorization", "Bearer "+key)
	for _, h := range []string{"X-Real-IP", "X-Forwarded-For", "X-Request-Id"} {
		if v := r.Header.Get(h); v != "" {
			req.Header.Set(h, v)
		}
	}
	resp, err := draftClient.Do(req)
	if err != nil {
		return nil, 503
	}
	defer resp.Body.Close()
	switch {
	case resp.StatusCode == http.StatusUnauthorized || resp.StatusCode == http.StatusForbidden:
		return nil, 401
	case resp.StatusCode == http.StatusTooManyRequests:
		return nil, 429
	case resp.StatusCode >= 500:
		return nil, 503
	}
	b, _ := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	info, ok := parseDraftTask(b)
	if !ok {
		return nil, 404
	}
	return info, 0
}

func baseVideoModel(model string) string {
	// 代理用的「名字~agent」、改名前的旧名、「/yys」写法都算同一个模型
	return strings.TrimSuffix(canonicalVideoModel(stripAgent(strings.TrimSpace(model))), "/yys")
}

// prepareDraftFinal：确认样片归属与状态，按白名单重建能穿过宿主与插件的请求体（见文件头）。
// 另返回这次请求的余额占用估计（样片时长 × 1080p，口径同闸门预估表）。
func (g *gate) prepareDraftFinal(r *http.Request, key string, body []byte, model, id string) ([]byte, float64, *paramError) {
	ctx := r.Context()
	vm, known := g.videoModel(canonicalVideoModel(model))
	if !known || vm.Draft == nil || !*vm.Draft {
		return nil, 0, draftErr("content", fmt.Sprintf("%s 不支持样片转成片（draft_task），目前只有 doubao-seedance-2-5-260628 支持", model))
	}
	top, order, dups, ok := topLevelPairs(bytes.TrimSpace(body))
	if !ok {
		return nil, 0, draftErr("content", "请求体不是合法的 JSON 对象")
	}
	if len(dups) > 0 {
		return nil, 0, draftErr(dups[0], fmt.Sprintf("请求体里 %s 写了不止一次，请只保留一个", dups[0]))
	}
	for _, k := range order {
		for _, f := range hostTaskFields {
			if k != f && strings.EqualFold(k, f) {
				return nil, 0, draftErr(f, fmt.Sprintf("字段名 %q 大小写不对，请写成 %s", k, f))
			}
		}
	}
	meta, mok := parseMeta(top["metadata"])
	if !mok {
		return nil, 0, draftErr("metadata", "metadata 必须是 JSON 对象")
	}
	// 顶层写的生成参数与 metadata 合在一起检查（不依赖前面的归一化有没有跑过）
	merged := map[string]json.RawMessage{}
	for k, v := range meta {
		merged[k] = v
	}
	for _, k := range append(append(append([]string{}, videoTopParams...), videoDraftParams...), "duration") {
		if v, has := top[k]; has {
			if _, exists := merged[k]; !exists {
				merged[k] = v
			}
		}
	}
	if perr := checkDraftFinal(true, model, vm, top, merged); perr != nil {
		return nil, 0, perr
	}
	if !draftIDRe.MatchString(id) {
		return nil, 0, draftErr("content[0].draft_task.id", fmt.Sprintf("draft_task.id 写法不对：%q，应为样片任务的 cgt-… 或 task_…", id))
	}

	notFound := draftErr("content[0].draft_task.id", fmt.Sprintf("样片任务 %s 不存在或不属于当前账号", id))
	info, found := g.lookup(ctx, key)
	if !found {
		if g.dbDown.Load() {
			return nil, 0, &paramError{Status: 503, Code: "draft_check_unavailable", Message: "暂时无法确认样片任务归属，请稍后重试"}
		}
		return nil, 0, &paramError{Status: 401, Code: "invalid_token", Message: "令牌无效或已禁用"}
	}
	taskID := id
	if strings.HasPrefix(id, "cgt-") {
		if taskID = g.localID(ctx, info.userID, id); taskID == "" {
			return nil, 0, notFound
		}
	}
	t, code := g.fetchDraft(r, key, taskID)
	switch code {
	case 0:
	case 401:
		return nil, 0, &paramError{Status: 401, Code: "invalid_token", Message: "令牌无效或已禁用，查不到样片任务"}
	case 429:
		return nil, 0, &paramError{Status: 429, Code: "rate_limited", Message: "查询样片任务过于频繁，请稍后重试"}
	case 503:
		return nil, 0, &paramError{Status: 503, Code: "draft_check_unavailable", Message: "暂时查不到样片任务，请稍后重试"}
	default:
		return nil, 0, notFound
	}
	if t.TaskID != taskID || t.UserID != info.userID || !cgtRe.MatchString(t.CGT) || (strings.HasPrefix(id, "cgt-") && t.CGT != id) {
		return nil, 0, notFound
	}
	if !t.Draft {
		return nil, 0, draftErr("content[0].draft_task.id", fmt.Sprintf("任务 %s 不是样片（生成时没带 draft: true），不能转成片", id))
	}
	switch t.Status {
	case "SUCCESS":
	case "FAILURE":
		return nil, 0, draftErr("content[0].draft_task.id", fmt.Sprintf("样片任务 %s 生成失败了，不能转成片", id))
	default:
		return nil, 0, draftErr("content[0].draft_task.id", fmt.Sprintf("样片任务 %s 还没生成完，等它成功后再提交成片", id))
	}
	draftModel := t.OriginModel
	if draftModel == "" {
		draftModel = t.UpstreamModel
	}
	if baseVideoModel(draftModel) != baseVideoModel(model) {
		return nil, 0, draftErr("model", fmt.Sprintf("样片是用 %s 生成的，转成片要用同一个模型（这次写的是 %s）", draftModel, model))
	}
	if t.Created > 0 {
		created := time.Unix(t.Created, 0)
		if valid := draftValidFor(created); time.Since(created) > valid {
			return nil, 0, draftErr("content[0].draft_task.id", fmt.Sprintf("样片任务 %s 已超过有效期（%d 天），不能再转成片，请重新生成样片", id, int(valid.Hours()/24)))
		}
	}

	// 按白名单重建：顶层只有 model / prompt / metadata；metadata 只有标记项、1080p、样片时长和允许重设的字段
	exp := time.Now().Add(draftMarkerTTL).Unix()
	item, _ := encodeJSON([]map[string]any{{"type": draftMarker, draftMarker: map[string]any{"id": t.CGT, "exp": exp, "sig": draftSig(t.CGT, exp)}}})
	out := map[string]json.RawMessage{"content": item, "resolution": json.RawMessage(`"1080p"`)}
	if t.Seconds > 0 {
		out["duration"], _ = encodeJSON(t.Seconds)
	}
	for _, k := range draftFinalAllowed {
		if v, has := merged[k]; has && !isBlank(v) {
			out[k] = v
		}
	}
	mb, _ := encodeJSON(out)
	nm, _ := encodeJSON(canonicalVideoModel(model))
	np, _ := encodeJSON(draftPrompt)
	rebuilt := writePairs(map[string]json.RawMessage{"model": nm, "prompt": np, "metadata": mb}, []string{"model", "prompt", "metadata"})
	sec := t.Seconds
	if sec <= 0 {
		sec = 30
	}
	est := g.estimate(canonicalVideoModel(model)) * float64(sec*draftTokensPerSec1080+draftFrameTokens1080) / estTokensBasis
	log.Printf("draft final user=%d draft=%s duration=%d est=%.2f", info.userID, t.CGT, t.Seconds, est)
	return rebuilt, est, nil
}

// shimDraftFinal 是上游转接对提交请求的改写：签名正确、没过期的 relay_draft_task → 只留这一项、改回 draft_task，
// 并删掉 duration 等成片不能带的字段。返回 (请求体, 说明, 状态)：状态 0 = 不是样片转成片（原样转发），
// 1 = 已改写，-1 = 有标记但签名不对或已过期（调用方应在本地拒绝，不发上游）。
func shimDraftFinal(body []byte) ([]byte, []string, int) {
	if !bytes.Contains(body, []byte(draftMarker)) {
		return body, nil, 0
	}
	top, order, _, parsed := topLevelPairs(bytes.TrimSpace(body))
	if !parsed {
		return body, nil, 0
	}
	items, _ := contentItems(top["content"])
	marked, cgt := false, ""
	for _, it := range items {
		if itemType(it) != draftMarker {
			continue
		}
		marked = true
		var m struct {
			ID  string `json:"id"`
			Exp int64  `json:"exp"`
			Sig string `json:"sig"`
		}
		now := time.Now().Unix()
		if json.Unmarshal(it[draftMarker], &m) == nil && cgtRe.MatchString(m.ID) && m.Exp >= now &&
			m.Exp <= now+int64((draftMarkerTTL+time.Minute)/time.Second) && hmac.Equal([]byte(m.Sig), []byte(draftSig(m.ID, m.Exp))) {
			cgt = m.ID
			break
		}
	}
	if !marked {
		return body, nil, 0
	}
	if cgt == "" {
		return body, nil, -1
	}
	notes := []string{fmt.Sprintf("content %d→1 draft_task", len(items))}
	top["content"], _ = encodeJSON([]map[string]any{{"type": "draft_task", "draft_task": map[string]string{"id": cgt}}})
	for _, k := range append(append([]string{}, draftFinalForbidden...), "draft") {
		if _, has := top[k]; has {
			delete(top, k)
			notes = append(notes, "drop "+k)
		}
	}
	return writePairs(top, order), notes, 1
}
