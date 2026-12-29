package main

// 上游转接（2026-11-19）：运营商网关查询「已失败」的视频任务时，HTTP 状态码跟着错误码走
// （InvalidParameter → 400，OutputVideoSensitiveContentDetected → 502 …），应答体照样是一条 status=failed 的任务。
// new-api 轮询把 5xx 当成「暂时查不到」，连续 20 次（约 8 分钟）后才把任务记成
// "Failed to query the upstream task status"，真实原因（如输出视频疑似涉及版权）丢失，客户还要多等 8 分钟。
// 客户 21 的 task 119（cgt-20261119133922-q7j3z）就是这样。火山官方查询失败任务回的是 200。
//
// 做法：运营商渠道的 base_url 指向这里（GATE_SHIM_LISTEN，只在容器网络里监听，nginx 不转发），原样转发到上游
// （GATE_SHIM_UPSTREAM）；只有「GET 单个任务、上游回非 2xx、应答体是一条已结束的任务」时把状态码改成 200，
// 让 new-api 按应答里的 status / error 记下真实原因并退款。
//
// 2026-11-20 起另有一处改写：样片转成片的提交（content 里有闸门签过名的 relay_draft_task，见 draft.go）
// 改回火山的 draft_task 写法再发出去。2026-11-25 起再加两处（见 inline.go）：删掉「不写文字」时的占位文字；
// 请求体超过运营商网关上限（约 1MB）时把 base64 素材换成本站临时地址。其余请求（提交、列表、报错）一字不改。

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
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"
)

var shimTaskGet = regexp.MustCompile(`^/api/v3/contents/generations/tasks/[A-Za-z0-9._:\-]{1,160}$`)

// 火山任务的结束状态（running / queued 之类的非 2xx 不动，交给 new-api 按原规则重试）
var shimDone = map[string]bool{"failed": true, "cancelled": true, "expired": true}

// 样片转成片的请求体很小（只有一个 draft_task 和几个参数），只在这么大以内找签名标记
const shimDraftMaxBody = 256 << 10

// 提交请求体最多读这么多（闸门入口上限 64MB，宿主组装后略大）；更大的原样转发
const shimSubmitMaxBody = 80 << 20

// base64 素材转存接口（monitor，容器网络内）；main 里按 GATE_BLOB_URL 设置，空则不转存
var shimBlobStore blobStore

// ---- 4K 分流（2026-12-03）----
// p 组（s1-nd）不支持 4K，t 组（ndyjy4）支持。提交请求 resolution=4k 时把模型名换成 t 组接入点、
// Authorization 换成 t 组 key；4K 任务的查询/取消/下载也走 t 组。没配置 t key 时全部原样转发。
// 注意：渠道的 model_mapping 已经把对外名换成上游名（s1-nd），所以这里映射的是上游名。
var (
	shim4KKey   string
	shim4KMap   map[string]string // 渠道映射后的上游名（s1-nd）→ t 组模型名（ndyjy4）
	shim4KMu    sync.Mutex
	shim4KTasks = map[string]time.Time{} // 4K 任务 id → 创建时间（重启丢失，之后查询会按 p 组 404）
)

const shim4KTaskTTL = 48 * time.Hour

var (
	shim4KTaskPath         = regexp.MustCompile(`^/api/v3/contents/generations/tasks/([A-Za-z0-9._:\-]{1,160})$`)
	shim4KVideoTaskPath    = regexp.MustCompile(`^/v1/videos/generations/task/([A-Za-z0-9._:\-]{1,160})$`)
	shim4KVideoContentPath = regexp.MustCompile(`^/v1/videos/([A-Za-z0-9._:\-]{1,160})/content$`)
)

type shim4KMark struct{}

// shim4KIsModel：应答里的 model 是否 t 组模型（创建响应会原样带回上游模型名）
func shim4KIsModel(model string) bool {
	for _, v := range shim4KMap {
		if model == v {
			return true
		}
	}
	return false
}

func shim4KConfigure(key, modelsJSON string) {
	key = strings.TrimSpace(key)
	if key == "" || strings.TrimSpace(modelsJSON) == "" {
		return
	}
	var m map[string]string
	if err := json.Unmarshal([]byte(modelsJSON), &m); err != nil || len(m) == 0 {
		log.Printf("upshim: 4k routing disabled: bad GATE_SHIM_4K_MODELS: %v", err)
		return
	}
	shim4KKey, shim4KMap = key, m
	log.Printf("upshim: 4k routing enabled for %d models", len(m))
}

// shim4KSubmit：提交请求里 resolution=4k（顶层或 metadata）且模型有 t 组映射时，把顶层 model 换掉。
func shim4KSubmit(body []byte) ([]byte, bool) {
	if shim4KKey == "" || len(shim4KMap) == 0 {
		return body, false
	}
	top, _, dups, ok := topLevelPairs(body)
	if !ok || len(dups) > 0 {
		return body, false
	}
	model, _ := rawString(top["model"])
	if model == "" {
		return body, false
	}
	res, _ := rawString(top["resolution"])
	if res == "" {
		if md, ok := top["metadata"]; ok {
			var m map[string]json.RawMessage
			if json.Unmarshal(md, &m) == nil {
				res, _ = rawString(m["resolution"])
			}
		}
	}
	if normRes(res) != "4k" {
		return body, false
	}
	target, ok := shim4KMap[model]
	if !ok {
		return body, false
	}
	_, scanned, start, end := topLevelModelSpan(bytes.NewReader(body), int64(len(body)))
	nb, ok := replaceSpan(scanned, start, end, target)
	if !ok {
		return body, false
	}
	log.Printf("upshim: 4k submit %s -> %s (t group)", model, target)
	return nb, true
}

func shim4KTaskID(path string) string {
	for _, re := range []*regexp.Regexp{shim4KTaskPath, shim4KVideoTaskPath, shim4KVideoContentPath} {
		if m := re.FindStringSubmatch(path); m != nil {
			return m[1]
		}
	}
	return ""
}

func shim4KKeyForTask(id string) string {
	if shim4KKey == "" || id == "" {
		return ""
	}
	shim4KMu.Lock()
	defer shim4KMu.Unlock()
	if at, ok := shim4KTasks[id]; ok && time.Since(at) <= shim4KTaskTTL {
		return shim4KKey
	}
	return ""
}

func shim4KRemember(id string) {
	if id == "" || shim4KKey == "" {
		return
	}
	shim4KMu.Lock()
	defer shim4KMu.Unlock()
	now := time.Now()
	for k, at := range shim4KTasks {
		if now.Sub(at) > shim4KTaskTTL {
			delete(shim4KTasks, k)
		}
	}
	shim4KTasks[id] = now
}

// shim4KRecord 在创建响应里记下 4K 任务 id，查询/取消时据此选 t 组 key。
func shim4KRecord(resp *http.Response) {
	// 不依赖 context/自定义请求头（ReverseProxy 克隆请求后不一定保留）：按「创建任务 + 应答里的
	// model 是 t 组模型」判断。非 4K 的创建请求只多读几百字节的应答，开销可忽略。
	if resp.Request == nil {
		return
	}
	if resp.Request.Method != http.MethodPost || resp.Request.URL.Path != "/api/v3/contents/generations/tasks" ||
		resp.StatusCode != http.StatusOK {
		return
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if err != nil {
		return
	}
	resp.Body.Close()
	resp.Body = io.NopCloser(bytes.NewReader(body))
	var t struct {
		ID     string `json:"id"`
		Model  string `json:"model"`
		Output struct {
			TaskID string `json:"task_id"`
		} `json:"output"`
	}
	if json.Unmarshal(body, &t) != nil || !shim4KIsModel(t.Model) {
		return
	}
	id := t.ID
	if id == "" {
		id = t.Output.TaskID
	}
	if id != "" {
		shim4KRemember(id)
		log.Printf("upshim: 4k task %s", id)
	}
}


func newUpShim(target *url.URL) http.Handler {
	rp := newUpShimProxy(target)
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		// new-api 渠道「连接测试」发的 /api/v3/chat/completions（视频模型没有对话接口，改为零成本探测，见 chattest.go）
		if shimHandleChatTest(w, r, target) {
			return
		}
		if r.Method == http.MethodPost && r.URL.Path == "/api/v3/contents/generations/tasks" &&
			r.ContentLength > 0 && r.ContentLength <= shimSubmitMaxBody {
			body, err := io.ReadAll(io.LimitReader(r.Body, shimSubmitMaxBody+1))
			r.Body.Close()
			if err != nil {
				w.Header().Set("Content-Type", "application/json")
				w.WriteHeader(http.StatusBadRequest)
				w.Write([]byte(`{"error":{"code":"invalid_body","message":"读取请求体失败","type":"BadRequest"}}`))
				return
			}
			if len(body) <= shimDraftMaxBody {
				nb, notes, st := shimDraftFinal(body)
				switch st {
				case 1:
					log.Printf("upshim: draft final submit rewritten: %s", strings.Join(notes, "; "))
					body = nb
				case -1:
					log.Printf("upshim: draft final marker invalid or expired, rejected locally")
					w.Header().Set("Content-Type", "application/json")
					w.WriteHeader(http.StatusBadRequest)
					w.Write([]byte(`{"error":{"code":"InvalidParameter","message":"样片转成片的内部标记无效或已过期，请重新提交","param":"content","type":"BadRequest"}}`))
					return
				}
			}
			if nb, ok := shimStripNoText(body); ok {
				log.Printf("upshim: placeholder text removed (request had no text prompt)")
				body = nb
			}
			if len(body) > shimInlineMax {
				size := len(body)
				nb, n, err := body, 0, error(nil)
				if shimBlobStore != nil {
					nb, n, err = shimOffloadInline(r.Context(), body, shimInlineMax, shimBlobStore)
				}
				if n > 0 {
					log.Printf("upshim: %d inline media stored as URLs, body %d -> %d bytes", n, size, len(nb))
					body = nb
				}
				if err != nil || len(body) > shimInlineMax {
					msg := fmt.Sprintf("请求体 %.1fMB，超过上游上限（约 1MB）。base64 素材请改成公网 URL、素材库 asset://，或先用 /v1/api/asset/upload 上传换地址", float64(size)/1e6)
					if err != nil {
						msg += "（自动转存失败：" + err.Error() + "）"
					}
					log.Printf("upshim: body too large for upstream (%d bytes): %v", len(body), err)
					w.Header().Set("Content-Type", "application/json")
					w.WriteHeader(http.StatusBadRequest)
					b, _ := encodeJSON(map[string]any{"error": map[string]string{"code": "InvalidParameter", "message": msg, "param": "content", "type": "BadRequest"}})
					w.Write(b)
					return
				}
			}
			r.Body = io.NopCloser(bytes.NewReader(body))
			r.ContentLength = int64(len(body))
			r.Header.Set("Content-Length", strconv.Itoa(len(body)))
			// 4K 分流：模型 + resolution 都是 t 组支持的，换成 t 组模型名和 key
			if nb, ok := shim4KSubmit(body); ok {
				body = nb
				r.Body = io.NopCloser(bytes.NewReader(body))
				r.ContentLength = int64(len(body))
				r.Header.Set("Content-Length", strconv.Itoa(len(body)))
				r.Header.Set("Authorization", "Bearer "+shim4KKey)
				r.Header.Del("x-api-key")
				r.Header.Set("X-Relay-4K", "1")
				r = r.WithContext(context.WithValue(r.Context(), shim4KMark{}, true))
			}
		}
		// 4K 任务的查询/取消/下载：按创建时记录的任务 id 选 t 组 key；
		// 记录丢失（闸门重启/创建应答被压缩）时先按原 key 查，404 再用 t key 重查（见 shim4KProxyTask）。
		if id := shim4KTaskID(r.URL.Path); id != "" {
			if k := shim4KKeyForTask(id); k != "" {
				r.Header.Set("Authorization", "Bearer "+k)
				r.Header.Del("x-api-key")
			} else if shim4KProxyTask(w, r, target, shim4KKey) {
				return
			}
		}
		rp.ServeHTTP(w, r)
	})
}

// shim4KProxyTask：单任务 GET/DELETE 的「先 p 后 t」兜底。p 组查 t 组任务会回 404 ResourceNotFound，
// 这时用 t 组 key 重发。其它响应原样流式写回（视频内容是流，不整块缓冲）。
func shim4KProxyTask(w http.ResponseWriter, r *http.Request, target *url.URL, tkey string) bool {
	if tkey == "" || (r.Method != http.MethodGet && r.Method != http.MethodDelete) {
		return false
	}
	if shim4KTaskID(r.URL.Path) == "" {
		return false
	}
	u := *target
	u.Path = r.URL.Path
	u.RawQuery = r.URL.RawQuery
	cli := &http.Client{Timeout: 180 * time.Second}
	do := func(key string) (*http.Response, error) {
		req, err := http.NewRequestWithContext(r.Context(), r.Method, u.String(), nil)
		if err != nil {
			return nil, err
		}
		req.Header = r.Header.Clone()
		if key != "" {
			req.Header.Set("Authorization", "Bearer "+key)
			req.Header.Del("x-api-key")
		}
		return cli.Do(req)
	}
	resp, err := do("")
	if err != nil {
		return false
	}
	if resp.StatusCode == http.StatusNotFound {
		body, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
		resp.Body.Close()
		if bytes.Contains(body, []byte("ResourceNotFound")) {
			if resp2, err2 := do(tkey); err2 == nil {
				resp = resp2
				if resp.StatusCode != http.StatusNotFound {
					return shimWriteResp(w, r, resp, nil)
				}
				b2, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
				resp.Body.Close()
				return shimWriteResp(w, r, resp, b2)
			}
		}
		resp.Body = io.NopCloser(bytes.NewReader(body))
	}
	defer resp.Body.Close()
	return shimWriteResp(w, r, resp, nil)
}

// shimWriteResp 把上游响应写回；单任务查询的非 2xx 已结束任务改成 200（与 fixTaskPollStatus 一致）。
func shimWriteResp(w http.ResponseWriter, r *http.Request, resp *http.Response, body []byte) bool {
	status := resp.StatusCode
	if status >= 300 && r.Method == http.MethodGet && shimTaskGet.MatchString(r.URL.Path) &&
		resp.Header.Get("Content-Encoding") == "" {
		if body == nil {
			b, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
			resp.Body.Close()
			body = b
		}
		var t struct {
			ID     string `json:"id"`
			Status string `json:"status"`
			Error  *struct {
				Code string `json:"code"`
			} `json:"error"`
		}
		if json.Unmarshal(body, &t) == nil && t.ID != "" && shimDone[strings.ToLower(t.Status)] {
			log.Printf("upshim: task %s http %d -> 200 (status=%s)", t.ID, status, t.Status)
			w.Header().Set("X-Relay-Upstream-Status", strconv.Itoa(status))
			status = http.StatusOK
		}
	}
	for k, vv := range resp.Header {
		for _, v := range vv {
			w.Header().Add(k, v)
		}
	}
	w.Header().Del("Content-Length")
	w.WriteHeader(status)
	if body != nil {
		w.Write(body)
	} else {
		io.Copy(w, resp.Body)
	}
	return true
}

func newUpShimProxy(target *url.URL) *httputil.ReverseProxy {
	tr := http.DefaultTransport.(*http.Transport).Clone()
	tr.ResponseHeaderTimeout = 180 * time.Second
	return &httputil.ReverseProxy{
		// Rewrite（不是 Director）：不自动加 X-Forwarded-For，内网地址不外带；Host 换成上游域名
		Rewrite: func(pr *httputil.ProxyRequest) {
			pr.SetURL(target)
			pr.Out.Host = target.Host
		},
		Transport:      tr,
		FlushInterval:  -1,
		ModifyResponse: func(resp *http.Response) error {
			shim4KRecord(resp)
			return fixTaskPollStatus(resp)
		},
		ErrorHandler: func(w http.ResponseWriter, r *http.Request, err error) {
			log.Printf("upshim: %s %s: %v", r.Method, r.URL.Path, err)
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusBadGateway)
			w.Write([]byte(`{"error":{"code":"upstream_unreachable","message":"上游暂时连不上","type":"upstream_error"}}`))
		},
	}
}

// fixTaskPollStatus 是转接的 ModifyResponse：只改「查询单个任务 + 非 2xx + 应答是已结束的任务」的状态码。任何异常都原样放行。
func fixTaskPollStatus(resp *http.Response) error {
	req := resp.Request
	if req == nil || req.Method != http.MethodGet || resp.StatusCode < 300 || !shimTaskGet.MatchString(req.URL.Path) ||
		resp.Header.Get("Content-Encoding") != "" {
		return nil
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20+1))
	if err != nil || len(body) > 1<<20 {
		resp.Body = struct {
			io.Reader
			io.Closer
		}{io.MultiReader(bytes.NewReader(body), resp.Body), resp.Body}
		return nil
	}
	resp.Body.Close()
	resp.Body = io.NopCloser(bytes.NewReader(body))
	var t struct {
		ID     string `json:"id"`
		Status string `json:"status"`
		Error  *struct {
			Code string `json:"code"`
		} `json:"error"`
	}
	if json.Unmarshal(body, &t) != nil || t.ID == "" || !shimDone[strings.ToLower(t.Status)] {
		return nil
	}
	code := ""
	if t.Error != nil {
		code = t.Error.Code
	}
	log.Printf("upshim: task %s http %d -> 200 (status=%s code=%s)", t.ID, resp.StatusCode, t.Status, code)
	resp.Header.Set("X-Relay-Upstream-Status", strconv.Itoa(resp.StatusCode))
	resp.StatusCode, resp.Status = http.StatusOK, "200 OK"
	resp.ContentLength = int64(len(body))
	resp.Header.Set("Content-Length", strconv.Itoa(len(body)))
	return nil
}
