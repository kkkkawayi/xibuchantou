package main

// 任务状态归一（2026-11-20）：new-api 建任务时状态是 NOT_START，要等后台轮询（15 秒一轮）问过上游才变成 QUEUED / IN_PROGRESS。
// 这几秒里查询会拿到文档没写的值：
//   - GET /v1/video/generations/{id}：data.status = "NOT_START"
//   - GET /v1/videos/{id}：status = "unknown"（宿主 ToVideoStatus 没映射 NOT_START）
// 客户端按文档只认已列出的状态，会当成异常停止轮询（11-20 客户报「平台返回未知状态：not_start」）。
// 这里把它们改成排队中：前者 → SUBMITTED，后者 → queued。只替换这一个值，其余字节原样。

import (
	"encoding/json"
	"net/http"
	"regexp"
	"strings"
)

const openAIVideoPrefix = "/v1/videos/"

var (
	notStartRe     = regexp.MustCompile(`"status"\s*:\s*"NOT_START"`)
	videoUnknownRe = regexp.MustCompile(`"status"\s*:\s*"(?:unknown|not_start|NOT_START)"`)
)

// isTaskQueryPath：单个任务的查询（不含 /v1/videos/{id}/content 下载）。
func isTaskQueryPath(method, path string) (generic, openAI bool) {
	if method != http.MethodGet {
		return false, false
	}
	single := func(prefix string) bool {
		return strings.HasPrefix(path, prefix) && len(path) > len(prefix) && !strings.Contains(path[len(prefix):], "/")
	}
	return single(videoGenPrefix), single(openAIVideoPrefix)
}

// replaceFirst 只换第一处匹配（顶层 / data 层的 status 都排在任务原始数据之前）。
func replaceFirst(re *regexp.Regexp, body []byte, repl string) []byte {
	loc := re.FindIndex(body)
	if loc == nil {
		return body
	}
	out := make([]byte, 0, len(body)+len(repl))
	out = append(out, body[:loc[0]]...)
	out = append(out, repl...)
	return append(out, body[loc[1]:]...)
}

// fixTaskStatus 先按 JSON 确认确实是那一层的 status，再做字节替换；解析不了或不是目标值就原样返回。
func fixTaskStatus(method, path string, body []byte) []byte {
	generic, openAI := isTaskQueryPath(method, path)
	switch {
	case generic:
		var d struct {
			Data *struct {
				Status string `json:"status"`
			} `json:"data"`
		}
		if json.Unmarshal(body, &d) == nil && d.Data != nil && d.Data.Status == "NOT_START" {
			return replaceFirst(notStartRe, body, `"status":"SUBMITTED"`)
		}
	case openAI:
		var d struct {
			Status string `json:"status"`
		}
		if json.Unmarshal(body, &d) == nil && (d.Status == "unknown" || strings.EqualFold(d.Status, "not_start")) {
			return replaceFirst(videoUnknownRe, body, `"status":"queued"`)
		}
	}
	return body
}
