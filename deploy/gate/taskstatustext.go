package main

// 视频任务状态的中文说明（2026-12-10）：
// 客户只看 status（SUBMITTED / SUCCESS / FAILURE…）太模糊，尤其是创建成功时不知道其实只是「已受理、在排队」。
// 这里在视频任务的提交 / 查询应答里补：
//   - status_text：当前状态的中文解释（排队中 / 生成中 / 已完成可下载 / 失败…）
//   - error.hint：失败原因的可操作中文提示（内容审核、分辨率、图片尺寸、限流…）
// 只处理 200 + JSON 的视频任务应答；解析失败、没有 status 字段的按原样返回，不影响主流程。
// 字段顺序会变（map 重新序列化），数值与其余内容原样保留。

import (
	"encoding/json"
	"strings"
)

// taskStatusText 把状态值翻成中文说明（忽略大小写）。
func taskStatusText(st string) string {
	switch strings.ToUpper(st) {
	case "SUBMITTED", "QUEUED", "NOT_START", "PENDING", "CREATED":
		return "排队中：任务已提交、等待上游开始生成，请继续轮询"
	case "IN_PROGRESS", "RUNNING", "PROCESSING":
		return "生成中：上游正在生成视频，请继续轮询（一般 1–3 分钟）"
	case "SUCCESS", "SUCCEEDED", "COMPLETED":
		return "已完成：视频可下载（见 video_url / content.video_url）"
	case "FAILURE", "FAILED":
		return "失败：视频没有生成，原因见 error / hint；预扣费用会按实际退还"
	case "CANCELLED", "CANCELED":
		return "已取消：任务已取消，预扣费用会按实际退还"
	case "EXPIRED":
		return "已过期：任务过期未完成，预扣费用会按实际退还"
	}
	return ""
}

// taskErrorHint 把常见失败原因翻成可操作的中文提示。
func taskErrorHint(code, msg string) string {
	s := strings.ToLower(code + " " + msg)
	switch {
	case strings.Contains(s, "sensitivecontent") || strings.Contains(s, "policyviolation") ||
		strings.Contains(s, "sensitive information") || strings.Contains(s, "sensitive content") ||
		strings.Contains(s, "色情词") || strings.Contains(s, "不允许生成") ||
		strings.Contains(s, "违禁") || strings.Contains(s, "审核未通过") ||
		strings.Contains(s, "内容违规") || strings.Contains(s, "敏感"):
		return "内容安全审核未通过（提示词 / 图片 / 视频），本次预扣会全退；请修改内容后重试（可用 Prompt 合规助手获取合规改写）"
	case strings.Contains(s, "tasktypeconstraint"):
		return "该任务类型与参数组合不被支持（例如视频编辑要求比例 / 时长跟随原视频），请调整参数"
	case strings.Contains(s, "unsupportedresolution") ||
		(strings.Contains(s, "resolution") && (strings.Contains(s, "not support") || strings.Contains(s, "unsupported"))):
		return "分辨率不支持，请改用 480p / 720p / 1080p / 4k"
	case strings.Contains(s, "dimensions are too small"):
		return "参考图尺寸太小（最小 14 像素），请换分辨率更高的图片"
	case strings.Contains(s, "draft_task") || strings.Contains(s, "draft task"):
		return "样片 / 成片参数不符合要求（成片只能带 draft_task、必须 1080p），请对照文档样片模式一节"
	case strings.Contains(s, "copyright"):
		return "输出视频可能涉及版权限制，本次预扣会全退；请更换提示词 / 素材"
	case strings.Contains(s, "ratelimit") || strings.Contains(s, "rpm") || strings.Contains(s, "too many"):
		return "上游限流（并发 / 频率），请稍后重试"
	case strings.Contains(s, "timeout") || strings.Contains(s, "timed out"):
		return "上游处理超时，请稍后重试；预扣费用按实际退还"
	case strings.Contains(s, "upstream task not found") || strings.Contains(s, "task not exist"):
		return "上游找不到该任务（可能任务已过期或被上游清理）；如有预扣，费用会按实际退回"
	}
	return ""
}

func rawJSON(v any) json.RawMessage {
	b, _ := json.Marshal(v)
	return b
}

// enrichTaskStatus 给视频任务应答补 status_text / error.hint。提交应答加「已提交、请轮询」的提示。
func enrichTaskStatus(method, path string, body []byte) []byte {
	queryGeneric, queryOpenAI := isTaskQueryPath(method, path)
	isSubmit := isTaskResponsePath(method, path) && !queryGeneric && !queryOpenAI
	if !queryGeneric && !queryOpenAI && !isSubmit {
		return body
	}
	var root map[string]json.RawMessage
	if json.Unmarshal(body, &root) != nil {
		return body
	}
	target := root
	if queryGeneric {
		raw, ok := root["data"]
		if !ok {
			return body
		}
		var d map[string]json.RawMessage
		if json.Unmarshal(raw, &d) != nil || d == nil {
			return body
		}
		target = d
	}
	var st string
	if raw, ok := target["status"]; ok {
		_ = json.Unmarshal(raw, &st)
	}
	if st == "" {
		if isSubmit {
			// 创建成功 = 只是受理，明确告诉客户下一步怎么查
			root["status_text"] = rawJSON("已提交：任务已进入队列（status 原值见 status 字段），请用 GET /v1/video/generations/{id} 轮询；status_text 会从「排队中」变成「生成中」「已完成」或「失败」")
			if b, err := encodeJSON(root); err == nil {
				return b
			}
		}
		return body
	}
	text := taskStatusText(st)
	if text == "" {
		return body
	}
	if up := strings.ToUpper(st); up == "FAILURE" || up == "FAILED" {
		var code, msg string
		hasErr := false
		if raw, ok := target["error"]; ok {
			var e map[string]any
			if json.Unmarshal(raw, &e) == nil {
				hasErr = true
				code, _ = e["code"].(string)
				msg, _ = e["message"].(string)
				hint := taskErrorHint(code, msg)
				if hint == "" && msg != "" {
					hint = "失败原因：" + msg + "；如有预扣，费用会按实际退回"
				}
				if hint != "" {
					e["hint"] = hint
					target["error"] = rawJSON(e)
				}
			}
		}
		if !hasErr {
			// 宿主查询应答里失败原因在 fail_reason（没有 error 对象）：给客户补出结构化 error + hint
			if raw, ok := target["fail_reason"]; ok {
				_ = json.Unmarshal(raw, &msg)
			}
			if msg != "" {
				code = "TaskFailed"
				e := map[string]any{"code": code, "message": msg}
				if hint := taskErrorHint(code, msg); hint != "" {
					e["hint"] = hint
				} else {
					e["hint"] = "失败原因：" + msg + "；如有预扣，费用会按实际退回"
				}
				target["error"] = rawJSON(e)
			}
		}
	}
	target["status_text"] = rawJSON(text)
	if queryGeneric {
		root["data"] = rawJSON(target)
	}
	if b, err := encodeJSON(root); err == nil {
		return b
	}
	return body
}
