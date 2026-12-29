package main

// 灵鲸（tokease.cn）type 45（Seedance 按 token 视频）渠道的「渠道测试」兼容（2026-12-28）
//
// 背景：new-api 渠道测试对 type 45（VolcEngine）渠道发的是 POST {base_url}/api/v3/chat/completions。
// 灵鲸是 new-api 二开，没有 /api/v3/chat/completions 这个路径，会回 404 Invalid URL；而真实视频请求
// （POST /api/v3/contents/generations/tasks 及查询）是正常的。所以灵鲸 Seedance 渠道的 base_url 改指到
// 这里的转接（http://gate:8082，见 ops/sync_upstream.py --video-shim-base），由转接层处理测试请求：
//   · 只有 POST /api/v3/chat/completions + 模型名含 seedance + 带 messages 才拦（渠道测试的特征）；
//   · 用同一个 Authorization 向灵鲸 GET /v1/models（免费、不建任务），确认 key 有效且基础模型名存在
//     （模型名去掉线路后缀 /... 和 ~agent 后比对，例如 Seedance 2.0/fp2 → Seedance 2.0）；
//   · 通过就回一个标准 OpenAI 对话 200（支持 stream SSE），渠道测试显示成功；失败把上游错误原样带回；
//   · 其余所有请求（任务提交、查询等）原样反向代理到 https://tokease.cn，不做任何改写。

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/http/httputil"
	"net/url"
	"strings"
	"sync"
	"time"
)

func newTokeaseShim(target *url.URL) http.Handler {
	tr := http.DefaultTransport.(*http.Transport).Clone()
	tr.ResponseHeaderTimeout = 180 * time.Second
	rp := &httputil.ReverseProxy{
		Rewrite: func(pr *httputil.ProxyRequest) {
			pr.SetURL(target)
			pr.Out.Host = target.Host
		},
		Transport:     tr,
		FlushInterval: -1,
		ErrorHandler: func(w http.ResponseWriter, r *http.Request, err error) {
			log.Printf("tokease-shim: %s %s: %v", r.Method, r.URL.Path, err)
			shimChatError(w, http.StatusBadGateway, "upstream_unreachable", "灵鲸上游暂时连不上")
		},
	}
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if tokeaseHandleChatTest(w, r, target) {
			return
		}
		rp.ServeHTTP(w, r)
	})
}

func tokeaseVideoModel(model string) bool {
	return strings.Contains(strings.ToLower(model), "seedance")
}

// tokeaseModelBase：渠道里的模型名去掉「~agent」和「/线路」后缀，得到灵鲸 /v1/models 里的模型名
// （例如 Seedance 2.0/fp2~agent → Seedance 2.0）。
func tokeaseModelBase(model string) string {
	m := strings.TrimSuffix(strings.TrimSpace(model), "~agent")
	if i := strings.IndexByte(m, '/'); i > 0 {
		m = m[:i]
	}
	return m
}

// /v1/models 结果缓存 15 秒，避免批量测试几十个渠道时重复拉（同一个 key 结果相同）。
var (
	tokeaseModelsMu     sync.Mutex
	tokeaseModelsAuth   string
	tokeaseModelsAt     time.Time
	tokeaseModelsIDs    map[string]bool
	tokeaseModelsStatus int
	tokeaseModelsBody   []byte
)

func tokeaseListModels(ctx context.Context, target *url.URL, auth, apiKey string) (int, map[string]bool, []byte, error) {
	ck := auth + "|" + apiKey
	tokeaseModelsMu.Lock()
	if time.Since(tokeaseModelsAt) < 15*time.Second && tokeaseModelsAuth == ck && tokeaseModelsIDs != nil {
		st, ids, body := tokeaseModelsStatus, tokeaseModelsIDs, tokeaseModelsBody
		tokeaseModelsMu.Unlock()
		return st, ids, body, nil
	}
	tokeaseModelsMu.Unlock()

	u := *target
	u.Path = "/v1/models"
	u.RawQuery = ""
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u.String(), nil)
	if err != nil {
		return 0, nil, nil, err
	}
	if strings.TrimSpace(auth) != "" {
		req.Header.Set("Authorization", auth)
	} else if strings.TrimSpace(apiKey) != "" {
		req.Header.Set("x-api-key", apiKey)
	}
	resp, err := shimChatClient.Do(req)
	if err != nil {
		return 0, nil, nil, err
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 2<<20))
	ids := map[string]bool{}
	if resp.StatusCode == http.StatusOK {
		var d struct {
			Data []struct {
				ID string `json:"id"`
			} `json:"data"`
		}
		if json.Unmarshal(body, &d) == nil {
			for _, m := range d.Data {
				ids[m.ID] = true
			}
			if len(ids) > 0 {
				tokeaseModelsMu.Lock()
				tokeaseModelsAuth, tokeaseModelsAt, tokeaseModelsIDs, tokeaseModelsStatus, tokeaseModelsBody = ck, time.Now(), ids, resp.StatusCode, body
				tokeaseModelsMu.Unlock()
			}
		}
	}
	return resp.StatusCode, ids, body, nil
}

// tokeaseHandleChatTest 拦截渠道测试的 POST /api/v3/chat/completions。返回 false 表示放行（已还原 r.Body）。
func tokeaseHandleChatTest(w http.ResponseWriter, r *http.Request, target *url.URL) bool {
	if r.Method != http.MethodPost || r.URL.Path != "/api/v3/chat/completions" || target == nil {
		return false
	}
	if r.ContentLength > shimChatMaxBody {
		return false
	}
	body, err := io.ReadAll(io.LimitReader(r.Body, shimChatMaxBody+1))
	if err != nil {
		return false
	}
	restore := func(b []byte) {
		r.Body = io.NopCloser(bytes.NewReader(b))
		r.ContentLength = int64(len(b))
		r.Header.Set("Content-Length", fmt.Sprintf("%d", len(b)))
	}
	if len(body) > shimChatMaxBody {
		restore(body)
		return false
	}
	var cr shimChatReq
	if json.Unmarshal(body, &cr) != nil {
		restore(body)
		return false
	}
	model := strings.TrimSpace(cr.Model)
	if !tokeaseVideoModel(model) || len(bytes.TrimSpace(cr.Messages)) == 0 {
		restore(body)
		return false
	}

	status, ids, rbody, perr := tokeaseListModels(r.Context(), target, r.Header.Get("Authorization"), r.Header.Get("x-api-key"))
	if perr != nil {
		log.Printf("tokease-shim: chat-test probe %s failed: %v", model, perr)
		shimChatError(w, http.StatusBadGateway, "upstream_unreachable", "灵鲸连接测试失败："+perr.Error())
		return true
	}
	if status != http.StatusOK {
		log.Printf("tokease-shim: chat-test probe %s /v1/models upstream %d: %s", model, status, shimLogSnippet(rbody))
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(status)
		w.Write(rbody)
		return true
	}
	base := tokeaseModelBase(model)
	if !ids[base] {
		log.Printf("tokease-shim: chat-test probe %s: base model %q not in /v1/models (%d models)", model, base, len(ids))
		shimChatError(w, http.StatusNotFound, "model_not_found",
			fmt.Sprintf("灵鲸上游模型列表里没有 %s（检查渠道模型名 / 映射）", base))
		return true
	}
	log.Printf("tokease-shim: chat-test probe ok model=%s base=%s", model, base)
	shimWriteChatOK(w, model, cr.Stream)
	return true
}
