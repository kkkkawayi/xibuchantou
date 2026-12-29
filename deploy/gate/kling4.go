package main

// 可灵 4.x 官方原生任务路径（2026-12-24）：/text-to-video/{model}、/image-to-video/{model}、
// /draft-to-video/{model}、/omni-video/{model}、GET /tasks?task_ids=…
//
// 上游（灵鲸 tokease）对 kling-4.0 / 4.0-flash / 4.5-preview 只开官方原生端点：模型和操作写在路径里，
// 请求体不传 model；创建返回 {code:0,data:{id,…}}，查询走 /tasks?task_ids=，结果在 data[].outputs[]。
// 本站 nginx 把这些路径内部改写到站内 /v1/videos 与 /v1/videos/tasks（带 X-Relay-Native: kling4 / kling4-tasks、
// X-Relay-Kling-Op、X-Relay-Kling-Model），闸门在这里做双向转换，计费 / 并发 / 代理价全部照常走站内：
//   · 创建：把路径里的模型塞回请求体 model，加上 _relay_kling_op 让 upstream-video 插件知道走哪条原生端点；
//     返回给客户的是可灵原生形态 {code:0,message:SUCCEED,request_id,data:{id,status:"submitted",create_time,update_time}}。
//   · 查询：逐个问站内 /v1/videos/{id}（客户自己的 Key 鉴权），拼成 {code:0,data:[{id,status,outputs,…}]}。
//   · 样片成片：客户拿到的 outputs[].id 是 <本站 task_id>_video_1；闸门用 monitor 查到本站任务对应的上游任务号，
//     改写成 <上游 task_id>_video_1 再交给插件（上游校验输出归属），并把样片时长 / 分辨率带过去供预扣。

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"log"
	"net/http"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"
)

const (
	klingOpHeader    = "X-Relay-Kling-Op"
	klingModelHeader = "X-Relay-Kling-Model"

	klingDraftField    = "_relay_kling_draft_seconds"
	klingDraftResField = "_relay_kling_draft_resolution"
	klingOpField       = "_relay_kling_op"
)

type klingMetaKey struct{}

type klingTaskMeta struct {
	UserID     int64
	Seconds    int
	Resolution string
	ExternalID string
}

func klingNativeKind(r *http.Request) string {
	if r == nil {
		return ""
	}
	v := strings.ToLower(strings.TrimSpace(r.Header.Get(arkNativeHeader)))
	if v == "kling4" || v == "kling4-tasks" {
		return v
	}
	return ""
}

func writeKlingError(w http.ResponseWriter, r *http.Request, status int, code, msg string) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	out := map[string]any{"code": code, "message": msg, "data": nil}
	if rid := requestID(r); rid != "" {
		out["request_id"] = rid
	}
	json.NewEncoder(w).Encode(out)
}

func klingErrCode(status int) string {
	switch status {
	case http.StatusBadRequest:
		return "invalid_request"
	case http.StatusUnauthorized:
		return "unauthorized"
	case http.StatusForbidden:
		return "forbidden"
	case http.StatusNotFound:
		return "not_found"
	case http.StatusTooManyRequests:
		return "rate_limit_exceeded"
	case http.StatusServiceUnavailable:
		return "service_unavailable"
	}
	return "error"
}

var (
	klingModelRe   = regexp.MustCompile(`^[A-Za-z0-9._:\-]{1,80}$`)
	klingTaskIDRe  = regexp.MustCompile(`^task_[A-Za-z0-9]{1,64}$`)
	klingAnyTaskRe = regexp.MustCompile(`^[A-Za-z0-9._:\-]{1,128}$`)
)

// resolveKlingDraft：输出 ID（<本站 task_id>_video_1）→ 上游任务号 + 样片时长 / 分辨率。
func (g *gate) resolveKlingDraft(ctx context.Context, uid int64, draftID string) (string, klingTaskMeta, string) {
	errMsg := "draft_id 格式不对：应填查询结果 data[].outputs[].id（形如 task_…_video_1）"
	if !strings.HasSuffix(draftID, "_video_1") {
		return "", klingTaskMeta{}, errMsg
	}
	siteID := strings.TrimSuffix(draftID, "_video_1")
	if !klingTaskIDRe.MatchString(siteID) {
		return "", klingTaskMeta{}, errMsg
	}
	meta := klingTaskMeta{UserID: uid, Seconds: 5, Resolution: "1080p"}
	if v, ok := g.klingMeta.Load(siteID); ok {
		if m, ok := v.(klingTaskMeta); ok && (m.UserID == 0 || m.UserID == uid) {
			if m.Seconds > 0 {
				meta.Seconds = m.Seconds
			}
			if m.Resolution != "" {
				meta.Resolution = m.Resolution
			}
		}
	}
	upID := ""
	if g.taskBaseURL != "" {
		u := g.taskBaseURL + "/task-upstream-any?uid=" + strconv.FormatInt(uid, 10) + "&ids=" + url.QueryEscape(siteID)
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
		if err == nil {
			cl := &http.Client{Timeout: 8 * time.Second}
			if resp, err := cl.Do(req); err == nil {
				var d struct {
					Map map[string]string `json:"map"`
				}
				_ = json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&d)
				resp.Body.Close()
				upID = strings.TrimSpace(d.Map[siteID])
			}
		}
	}
	if upID == "" {
		return "", klingTaskMeta{}, "样片对应的任务不存在或不属于当前账号（draft_id 必须是本人已成功生成的 480p 样片的 outputs[].id）"
	}
	// 上游真实输出 ID 是 vt_…（不是 <task_id>_video_1）：问 monitor 查上游 /tasks 拿 outputs[].id 和实际时长
	outID := ""
	if g.taskBaseURL != "" {
		u := g.taskBaseURL + "/task-upstream-kling?task_id=" + url.QueryEscape(upID)
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
		if err == nil {
			cl := &http.Client{Timeout: 20 * time.Second}
			if resp, err := cl.Do(req); err == nil {
				var d struct {
					OutputID string          `json:"output_id"`
					Duration json.RawMessage `json:"duration"`
					Status   string          `json:"status"`
				}
				_ = json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&d)
				resp.Body.Close()
				if strings.TrimSpace(d.OutputID) != "" {
					outID = strings.TrimSpace(d.OutputID)
				}
				if n, ok := jsonNumberInt(d.Duration); ok && n > 0 {
					meta.Seconds = n
				}
			}
		}
	}
	if outID == "" {
		return "", klingTaskMeta{}, "样片还没有可用输出或上游查询失败（请确认样片状态已是 succeeded、分辨率为 480p）"
	}
	meta.Resolution = "1080p" // 成片固定 1080p
	return outID, meta, ""
}

// prepareKling4Create 在转发前把原生创建请求改写成站内 /v1/videos 请求（注入 model / 操作标记）。
func (g *gate) prepareKling4Create(r *http.Request) (int, string, string) {
	op := strings.ToLower(strings.TrimSpace(r.Header.Get(klingOpHeader)))
	switch op {
	case "text", "image", "omni", "draft":
	default:
		return http.StatusBadRequest, "invalid_request", "不支持的路径操作（可用 text-to-video / image-to-video / omni-video / draft-to-video）"
	}
	model := strings.TrimSpace(r.Header.Get(klingModelHeader))
	if !klingModelRe.MatchString(model) {
		return http.StatusBadRequest, "invalid_request", "路径里的模型名不合法"
	}
	if r.Body == nil {
		return http.StatusBadRequest, "invalid_request", "请求体为空"
	}
	raw, err := io.ReadAll(io.LimitReader(r.Body, 64<<20+1))
	if err != nil || len(raw) > 64<<20 {
		return http.StatusBadRequest, "invalid_request", "请求体过大或读取失败"
	}
	r.Body.Close()
	body := map[string]json.RawMessage{}
	if len(bytes.TrimSpace(raw)) == 0 {
		raw = []byte("{}")
	}
	if json.Unmarshal(raw, &body) != nil || body == nil {
		return http.StatusBadRequest, "invalid_request", "请求体不是合法的 JSON 对象"
	}
	base := model
	if i := strings.IndexByte(base, '/'); i > 0 {
		base = base[:i]
	}
	if strings.HasPrefix(base, "kling-4.5") && op == "omni" {
		return http.StatusBadRequest, "invalid_request", model + " 不支持 omni-video，请用 text-to-video / image-to-video / draft-to-video"
	}
	if !strings.HasPrefix(base, "kling-4.5") && op == "draft" {
		return http.StatusBadRequest, "invalid_request", model + " 不支持 draft-to-video（样片成片仅 kling-4.5-preview）"
	}
	if op == "text" {
		var prompt string
		if raw, ok := body["prompt"]; ok {
			_ = json.Unmarshal(raw, &prompt)
		}
		if strings.TrimSpace(prompt) == "" {
			return http.StatusBadRequest, "invalid_request", "prompt is required"
		}
	}
	if op == "image" || op == "omni" {
		var contents []json.RawMessage
		if raw, ok := body["contents"]; ok {
			_ = json.Unmarshal(raw, &contents)
		}
		if len(contents) == 0 {
			return http.StatusBadRequest, "invalid_request", "contents is required"
		}
	}
	if stRaw, ok := body["settings"]; ok {
		var st struct {
			Resolution string `json:"resolution"`
		}
		if json.Unmarshal(stRaw, &st) == nil && strings.TrimSpace(st.Resolution) != "" {
			rs := strings.ToLower(strings.TrimSpace(st.Resolution))
			allowed := []string{"720p", "1080p"}
			if strings.HasPrefix(base, "kling-4.5") {
				allowed = []string{"480p", "1080p"}
			} else if strings.HasPrefix(base, "kling-4.0-flash") {
				allowed = []string{"720p"}
			}
			okRes := false
			for _, a := range allowed {
				if rs == a {
					okRes = true
					break
				}
			}
			if !okRes {
				return http.StatusBadRequest, "invalid_request", "视频模型 " + model + " 不支持 " + st.Resolution + "，可用分辨率：" + strings.Join(allowed, "、")
			}
		}
	}
	uid := int64(0)
	if info, ok := g.lookup(r.Context(), apiKey(r)); ok {
		uid = info.userID
	}
	meta := klingTaskMeta{UserID: uid, Seconds: 5, Resolution: "1080p"}
	if !strings.HasPrefix(model, "kling-4.5") {
		meta.Seconds = 10
	}
	// 记录样片时长 / 分辨率（创建成功后存到内存表，样片成片时用来预扣）
	if stRaw, ok := body["settings"]; ok {
		var st struct {
			Resolution string          `json:"resolution"`
			Duration   json.RawMessage `json:"duration"`
		}
		if json.Unmarshal(stRaw, &st) == nil {
			if rs := strings.ToLower(strings.TrimSpace(st.Resolution)); rs != "" {
				meta.Resolution = rs
			}
			if n, ok := jsonNumberInt(st.Duration); ok && n > 0 {
				meta.Seconds = n
			}
		}
	}
	// 外部任务号回显
	if optRaw, ok := body["options"]; ok {
		var opt struct {
			ExternalTaskID string `json:"external_task_id"`
		}
		if json.Unmarshal(optRaw, &opt) == nil && opt.ExternalTaskID != "" && len(opt.ExternalTaskID) <= 120 {
			meta.ExternalID = opt.ExternalTaskID
		}
	}
	if op == "draft" {
		var draftID string
		if raw, ok := body["draft_id"]; ok {
			_ = json.Unmarshal(raw, &draftID)
		}
		draftID = strings.TrimSpace(draftID)
		if draftID == "" {
			return http.StatusBadRequest, "invalid_request", "缺少 draft_id（取查询结果 data[].outputs[].id）"
		}
		if uid == 0 {
			return http.StatusUnauthorized, "unauthorized", "令牌无效或已禁用"
		}
		upDraft, dmeta, emsg := g.resolveKlingDraft(r.Context(), uid, draftID)
		if emsg != "" {
			return http.StatusBadRequest, "invalid_request", emsg
		}
		body["draft_id"], _ = encodeJSON(upDraft)
		body[klingDraftField], _ = encodeJSON(dmeta.Seconds)
		body[klingDraftResField], _ = encodeJSON(dmeta.Resolution)
		meta.Seconds, meta.Resolution = dmeta.Seconds, dmeta.Resolution
	}
	body["model"], _ = encodeJSON(model)
	body[klingOpField], _ = encodeJSON(op)
	out, _ := json.Marshal(body)
	r.Body = io.NopCloser(bytes.NewReader(out))
	r.ContentLength = int64(len(out))
	r.Header.Set("Content-Length", strconv.Itoa(len(out)))
	r.Header.Set("Content-Type", "application/json")
	*r = *r.WithContext(context.WithValue(r.Context(), klingMetaKey{}, meta))
	log.Printf("kling4 native op=%s model=%s user=%d", op, model, uid)
	return 0, "", ""
}

func jsonNumberInt(raw json.RawMessage) (int, bool) {
	if len(raw) == 0 {
		return 0, false
	}
	var f float64
	if json.Unmarshal(raw, &f) == nil && f > 0 {
		return int(f), true
	}
	var s string
	if json.Unmarshal(raw, &s) == nil {
		if n, err := strconv.Atoi(strings.TrimSpace(s)); err == nil && n > 0 {
			return n, true
		}
	}
	return 0, false
}

// kling4CreateResponse：把站内 /v1/videos 的 OpenAI video 提交应答包成可灵原生 {code:0,data:{id,…}}。
func (g *gate) kling4CreateResponse(resp *http.Response) {
	req := resp.Request
	if req == nil || klingNativeKind(req) != "kling4" || resp.StatusCode != http.StatusOK ||
		resp.Header.Get("Content-Encoding") != "" || !strings.Contains(resp.Header.Get("Content-Type"), "json") {
		return
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20+1))
	if err != nil || len(body) > 1<<20 {
		resp.Body = struct {
			io.Reader
			io.Closer
		}{io.MultiReader(bytes.NewReader(body), resp.Body), resp.Body}
		return
	}
	resp.Body.Close()
	var v struct {
		ID        string `json:"id"`
		CreatedAt int64  `json:"created_at"`
	}
	if json.Unmarshal(body, &v) != nil || v.ID == "" {
		resp.Body = io.NopCloser(bytes.NewReader(body))
		return
	}
	ct := v.CreatedAt
	if ct > 0 && ct < 1e12 {
		ct *= 1000
	}
	if ct == 0 {
		ct = time.Now().UnixMilli()
	}
	meta, _ := req.Context().Value(klingMetaKey{}).(klingTaskMeta)
	if meta.UserID != 0 || meta.Seconds > 0 {
		g.klingMeta.Store(v.ID, meta)
	}
	out, _ := json.Marshal(map[string]any{
		"code":       0,
		"message":    "SUCCEED",
		"request_id": arkResponseRID(resp),
		"data": map[string]any{
			"id":          v.ID,
			"status":      "submitted",
			"external_id": meta.ExternalID,
			"create_time": ct,
			"update_time": ct,
		},
	})
	resp.Body = io.NopCloser(bytes.NewReader(out))
	resp.ContentLength = int64(len(out))
	resp.Header.Set("Content-Length", strconv.Itoa(len(out)))
	resp.Header.Set("Content-Type", "application/json")
}

// fixKlingError：可灵原生路径的 4xx/5xx 错误改成 {code,message,data:null}。
func fixKlingError(resp *http.Response) {
	req := resp.Request
	if req == nil || klingNativeKind(req) != "kling4" || resp.StatusCode < 400 ||
		resp.Header.Get("Content-Encoding") != "" || !strings.Contains(resp.Header.Get("Content-Type"), "json") {
		return
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20+1))
	if err != nil || len(body) > 1<<20 {
		resp.Body = struct {
			io.Reader
			io.Closer
		}{io.MultiReader(bytes.NewReader(body), resp.Body), resp.Body}
		return
	}
	resp.Body.Close()
	status := resp.StatusCode
	var top map[string]json.RawMessage
	code, msg := "", ""
	if json.Unmarshal(body, &top) == nil {
		if raw, ok := top["error"]; ok {
			var e map[string]json.RawMessage
			if json.Unmarshal(raw, &e) == nil {
				code, msg = jsonText(e["code"]), jsonText(e["message"])
			}
		}
		if msg == "" {
			msg = jsonText(top["message"])
			if code == "" {
				code = jsonText(top["code"])
			}
		}
	}
	if t := strings.TrimSpace(msg); strings.HasPrefix(t, "{") {
		var inner struct {
			Code    any    `json:"code"`
			Message string `json:"message"`
		}
		if json.Unmarshal([]byte(t), &inner) == nil && inner.Message != "" {
			msg = inner.Message
			if s := strings.TrimSpace(jsonAnyString(inner.Code)); s != "" {
				code = s
			}
		}
	}
	if msg == "" {
		msg = "请求失败"
	}
	if status == http.StatusServiceUnavailable && (code == "model_not_found" || strings.Contains(msg, "无可用渠道")) {
		status, code = http.StatusNotFound, "model_not_found"
		resp.StatusCode, resp.Status = status, "404 Not Found"
	}
	if code == "" || code == "new_api_error" || code == "invalid_request_error" {
		code = klingErrCode(status)
	}
	out, _ := json.Marshal(map[string]any{"code": code, "message": msg, "data": nil, "request_id": arkResponseRID(resp)})
	resp.Body = io.NopCloser(bytes.NewReader(out))
	resp.ContentLength = int64(len(out))
	resp.Header.Set("Content-Length", strconv.Itoa(len(out)))
}

// serveKlingTasks：GET /tasks?task_ids=… —— 逐个查站内 /v1/videos/{id}，拼成可灵原生查询应答。
func (g *gate) serveKlingTasks(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeKlingError(w, r, http.StatusMethodNotAllowed, "method_not_allowed", "查询任务请用 GET /tasks?task_ids=…")
		return
	}
	q := r.URL.Query()
	taskIDs, extIDs := strings.TrimSpace(q.Get("task_ids")), strings.TrimSpace(q.Get("external_task_ids"))
	if (taskIDs == "") == (extIDs == "") {
		writeKlingError(w, r, http.StatusBadRequest, "invalid_request", "task_ids 与 external_task_ids 必须且只能传一种")
		return
	}
	if extIDs != "" {
		writeKlingError(w, r, http.StatusBadRequest, "invalid_request", "external_task_ids 暂不支持，请用创建返回的 data.id 通过 task_ids 查询")
		return
	}
	parts := strings.Split(taskIDs, ",")
	ids := make([]string, 0, len(parts))
	for _, p := range parts {
		p = strings.TrimSpace(p)
		if p == "" {
			continue
		}
		if !klingAnyTaskRe.MatchString(p) {
			writeKlingError(w, r, http.StatusBadRequest, "invalid_request", "task_ids 里有不合法的任务号")
			return
		}
		ids = append(ids, p)
	}
	if len(ids) == 0 || len(ids) > 500 {
		writeKlingError(w, r, http.StatusBadRequest, "invalid_request", "task_ids 需要 1～500 个，英文逗号分隔")
		return
	}
	key := apiKey(r)
	if key == "" {
		writeKlingError(w, r, http.StatusUnauthorized, "unauthorized", "请在请求头带 Authorization: Bearer sk-你的令牌")
		return
	}
	type result struct {
		entry           map[string]any
		errSt           int
		errCode, errMsg string
	}
	results := make([]result, len(ids))
	sem := make(chan struct{}, 8)
	var wg sync.WaitGroup
	cl := &http.Client{Timeout: 15 * time.Second}
	for i, id := range ids {
		wg.Add(1)
		go func(i int, id string) {
			defer wg.Done()
			sem <- struct{}{}
			defer func() { <-sem }()
			u := strings.TrimRight(g.upstream.String(), "/") + "/v1/videos/" + url.PathEscape(id)
			req, err := http.NewRequestWithContext(r.Context(), http.MethodGet, u, nil)
			if err != nil {
				results[i] = result{errSt: 500, errCode: "error", errMsg: "内部错误"}
				return
			}
			req.Header.Set("Authorization", r.Header.Get("Authorization"))
			req.Header.Set("Accept", "application/json")
			if rid := requestID(r); rid != "" {
				req.Header.Set("X-Request-Id", rid)
			}
			resp, err := cl.Do(req)
			if err != nil {
				results[i] = result{errSt: 502, errCode: "upstream_unreachable", errMsg: "查询任务失败，请稍后重试"}
				return
			}
			defer resp.Body.Close()
			raw, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
			if resp.StatusCode != http.StatusOK {
				code, msg := "", ""
				var e struct {
					Error struct {
						Code    any    `json:"code"`
						Message string `json:"message"`
					} `json:"error"`
					Message string `json:"message"`
				}
				if json.Unmarshal(raw, &e) == nil {
					msg = e.Error.Message
					if msg == "" {
						msg = e.Message
					}
					code = strings.TrimSpace(strings.Trim(jsonAnyString(e.Error.Code), "\""))
				}
				if msg == "" {
					msg = "任务不存在或当前用户无权访问"
				}
				st := resp.StatusCode
				if st == http.StatusNotFound || st == http.StatusUnauthorized || st == http.StatusForbidden || st == http.StatusBadRequest {
					// 保留原状态码
				} else {
					st = http.StatusBadGateway
				}
				if code == "" {
					code = klingErrCode(st)
				}
				results[i] = result{errSt: st, errCode: code, errMsg: msg}
				return
			}
			var v map[string]any
			if json.Unmarshal(raw, &v) != nil {
				results[i] = result{errSt: 502, errCode: "error", errMsg: "上游返回了无法解析的应答"}
				return
			}
			status := mapKlingStatus(strings.ToLower(strings.TrimSpace(strings.TrimSpace(jsonAnyString(v["status"])))))
			ct := unixToMillis(v["created_at"])
			ut := unixToMillis(firstNonNil(v["updated_at"], v["completed_at"], v["created_at"]))
			if ct == 0 {
				ct = time.Now().UnixMilli()
			}
			if ut == 0 {
				ut = ct
			}
			entry := map[string]any{
				"id":          id,
				"status":      status,
				"external_id": "",
				"message":     "",
				"create_time": ct,
				"update_time": ut,
			}
			if m, ok := g.klingMeta.Load(id); ok {
				if km, ok := m.(klingTaskMeta); ok && km.ExternalID != "" {
					entry["external_id"] = km.ExternalID
				}
			}
			if status == "succeeded" {
				if u := strings.TrimSpace(jsonAnyString(v["video_url"])); u != "" {
					entry["outputs"] = []map[string]any{{"type": "video", "id": id + "_video_1", "url": u}}
				}
			}
			if status == "failed" {
				msg := "task failed"
				if e, ok := v["error"].(map[string]any); ok {
					if s, ok := e["message"].(string); ok && strings.TrimSpace(s) != "" {
						msg = s
					}
				}
				if s, ok := v["fail_reason"].(string); ok && strings.TrimSpace(s) != "" {
					msg = s
				}
				entry["message"] = msg
			}
			results[i] = result{entry: entry}
		}(i, id)
	}
	wg.Wait()
	data := make([]map[string]any, 0, len(results))
	for _, res := range results {
		if res.errSt != 0 {
			writeKlingError(w, r, res.errSt, res.errCode, res.errMsg)
			return
		}
		data = append(data, res.entry)
	}
	w.Header().Set("Content-Type", "application/json")
	json.NewEncoder(w).Encode(map[string]any{
		"code":       0,
		"message":    "SUCCEED",
		"request_id": requestID(r),
		"data":       data,
	})
}

func mapKlingStatus(s string) string {
	switch s {
	case "queued", "submitted", "not_start", "pending":
		return "submitted"
	case "in_progress", "running", "processing":
		return "processing"
	case "completed", "succeeded", "success":
		return "succeeded"
	case "failed", "failure", "cancelled", "canceled", "expired":
		return "failed"
	}
	return "submitted"
}

func jsonAnyString(v any) string {
	switch x := v.(type) {
	case string:
		return x
	case float64:
		if x == float64(int64(x)) {
			return strconv.FormatInt(int64(x), 10)
		}
		return strconv.FormatFloat(x, 'f', -1, 64)
	case nil:
		return ""
	}
	return ""
}

func firstNonNil(vs ...any) any {
	for _, v := range vs {
		if v != nil {
			return v
		}
	}
	return nil
}

func unixToMillis(v any) int64 {
	switch x := v.(type) {
	case float64:
		n := int64(x)
		if n > 0 && n < 1e12 {
			return n * 1000
		}
		return n
	case string:
		s := strings.TrimSpace(x)
		if n, err := strconv.ParseInt(s, 10, 64); err == nil {
			if n > 0 && n < 1e12 {
				return n * 1000
			}
			return n
		}
		if t, err := time.Parse(time.RFC3339, s); err == nil {
			return t.UnixMilli()
		}
	}
	return 0
}
