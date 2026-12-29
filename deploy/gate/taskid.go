package main

// 任务 ID 对账（2026-11-18）：本站视频任务对外是 new-api 生成的 task_…，火山 / 运营商透传的官方任务 ID 是 cgt-…。
// 客户和供应商对账要用官方 ID，所以：
//   - 提交（POST /v1/video/generations、POST /v1/videos）与查询（GET /v1/video/generations/{id}）成功的应答，
//     在顶层补一个 "upstream_task_id": "cgt-…"（问 monitor 的内网接口；查不到或出错就原样返回，不影响主流程）；
//   - GET /v1/video/generations/cgt-… 也能查：先问 monitor 这个官方 ID 在本人名下对应哪个 task_…，把路径改写过去。
// 只透出 cgt- 开头的官方 ID，其他上游的内部任务号不对外。

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"time"
)

var (
	localTaskRe = regexp.MustCompile(`^task_[A-Za-z0-9]{1,64}$`)
	cgtRe       = regexp.MustCompile(`^cgt-[A-Za-z0-9\-]{1,64}$`)
	taskClient  = &http.Client{Timeout: 3 * time.Second}
)

const videoGenPrefix = "/v1/video/generations/"

func monitorJSON(ctx context.Context, rawURL string, out any) bool {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, rawURL, nil)
	if err != nil {
		return false
	}
	resp, err := taskClient.Do(req)
	if err != nil {
		return false
	}
	defer resp.Body.Close()
	return resp.StatusCode == http.StatusOK && json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(out) == nil
}

// upstreamID 问 monitor：本站 task_… 对应的官方 cgt-…；没有返回空串。
func (g *gate) upstreamID(ctx context.Context, taskID string) string {
	if g.taskBaseURL == "" || !localTaskRe.MatchString(taskID) {
		return ""
	}
	var d struct {
		Map map[string]string `json:"map"`
	}
	if !monitorJSON(ctx, g.taskBaseURL+"/task-upstream?"+url.Values{"ids": {taskID}}.Encode(), &d) {
		return ""
	}
	if v := d.Map[taskID]; cgtRe.MatchString(v) {
		return v
	}
	return ""
}

// localID 问 monitor：官方 cgt-… 在 uid 名下对应的本站 task_…；没有返回空串。
func (g *gate) localID(ctx context.Context, uid int64, cgt string) string {
	if g.taskBaseURL == "" || !cgtRe.MatchString(cgt) {
		return ""
	}
	var d struct {
		TaskID *string `json:"task_id"`
	}
	q := url.Values{"uid": {strconv.FormatInt(uid, 10)}, "id": {cgt}}
	if !monitorJSON(ctx, g.taskBaseURL+"/task-local?"+q.Encode(), &d) || d.TaskID == nil || !localTaskRe.MatchString(*d.TaskID) {
		return ""
	}
	return *d.TaskID
}

// rewriteCgtQuery：GET /v1/video/generations/cgt-… → 本人名下对应的 task_…（查不到就不改，交给 new-api 回「任务不存在」）。
func (g *gate) rewriteCgtQuery(r *http.Request, key string) {
	if r.Method != http.MethodGet || key == "" || !strings.HasPrefix(r.URL.Path, videoGenPrefix+"cgt-") {
		return
	}
	cgt := strings.TrimPrefix(r.URL.Path, videoGenPrefix)
	info, ok := g.lookup(r.Context(), key)
	if !ok {
		return
	}
	if tid := g.localID(r.Context(), info.userID, cgt); tid != "" {
		r.URL.Path = videoGenPrefix + tid
		r.URL.RawPath = ""
	}
}

// taskIDFromBody 取应答里的本站任务 ID：提交应答顶层 task_id / id，查询应答 data.task_id。
func taskIDFromBody(body []byte) string {
	var d struct {
		TaskID string `json:"task_id"`
		ID     string `json:"id"`
		Data   *struct {
			TaskID string `json:"task_id"`
		} `json:"data"`
	}
	if json.Unmarshal(body, &d) != nil {
		return ""
	}
	for _, v := range []string{d.TaskID, d.ID} {
		if localTaskRe.MatchString(v) {
			return v
		}
	}
	if d.Data != nil && localTaskRe.MatchString(d.Data.TaskID) {
		return d.Data.TaskID
	}
	return ""
}

// addTopLevel 在 JSON 对象的最后一个 } 之前插入 ,"k":"v"（不重排、不改动原有内容）。
func addTopLevel(body []byte, k, v string) []byte {
	trimmed := bytes.TrimRight(body, " \t\r\n")
	if len(trimmed) < 2 || trimmed[0] != '{' || trimmed[len(trimmed)-1] != '}' || bytes.Contains(body, []byte(`"`+k+`"`)) {
		return body
	}
	kv, _ := json.Marshal(map[string]string{k: v})
	inner := bytes.TrimSpace(trimmed[1 : len(trimmed)-1])
	var out bytes.Buffer
	out.Write(trimmed[:len(trimmed)-1])
	if len(inner) > 0 {
		out.WriteByte(',')
	}
	out.Write(kv[1 : len(kv)-1])
	out.WriteByte('}')
	return out.Bytes()
}

func isTaskResponsePath(method, path string) bool {
	switch {
	case method == http.MethodPost && (path == "/v1/video/generations" || path == "/v1/videos"):
		return true
	case method == http.MethodGet && strings.HasPrefix(path, videoGenPrefix) && !strings.Contains(path[len(videoGenPrefix):], "/"):
		return true
	}
	return false
}

// addUpstreamID 是反向代理的 ModifyResponse：给视频任务的提交 / 查询应答补官方任务 ID，
// 并把查询应答里的 NOT_START / unknown 归一成排队中（见 taskstatus.go）。任何异常都原样放行。
func (g *gate) addUpstreamID(resp *http.Response) error {
	req := resp.Request
	if req == nil || resp.StatusCode != http.StatusOK || resp.Header.Get("Content-Encoding") != "" ||
		!strings.Contains(resp.Header.Get("Content-Type"), "json") {
		return nil
	}
	withID := isTaskResponsePath(req.Method, req.URL.Path)
	generic, openAI := isTaskQueryPath(req.Method, req.URL.Path)
	if !withID && !generic && !openAI {
		return nil
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, 4<<20+1))
	if err != nil || len(body) > 4<<20 {
		// 读不完或太大：读过的部分接回剩下的流，原样转发
		resp.Body = struct {
			io.Reader
			io.Closer
		}{io.MultiReader(bytes.NewReader(body), resp.Body), resp.Body}
		return nil
	}
	resp.Body.Close()
	body = fixTaskStatus(req.Method, req.URL.Path, body)
	body = enrichTaskStatus(req.Method, req.URL.Path, body) // 2026-12-10：补中文状态说明与失败提示（见 taskstatustext.go）
	body = addAsyncComplianceHint(body)                    // 2026-12-29：敏感/版权类异步失败补合规工具指引（见 compliance.go）
	if withID {
		if tid := taskIDFromBody(body); tid != "" {
			if cgt := g.upstreamID(req.Context(), tid); cgt != "" {
				body = addTopLevel(body, "upstream_task_id", cgt)
			}
		}
	}
	resp.Body = io.NopCloser(bytes.NewReader(body))
	resp.ContentLength = int64(len(body))
	resp.Header.Set("Content-Length", strconv.Itoa(len(body)))
	return nil
}
