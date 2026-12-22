package main

// 上游转接里的两处请求体改写（2026-11-25，对照火山方舟官方文档逐项对拍后补的）：
//
// 1. 不写文字只传素材。官方 content 里的文字是可选的（「文本（可选）+ 图片 / 视频 / 音频」），但宿主
//    /v1/video/generations 要求 prompt 非空（连只有空格都拒）。火山原生写法（monitor 翻译）遇到没有文字的请求，
//    给宿主一个占位 prompt；豆包插件会把它当一段文字追加到 content 末尾，这里再删掉，上游收到的和官方写法一致。
//
// 2. base64 素材。官方请求体上限 64MB（单图 < 30MB），运营商网关只收约 1MB（2026-11-25 实测 1,048,577 字节过、
//    1,048,600 字节回 413 HTML，被包成 fail_to_fetch_task 还被 new-api 换渠道重试 4 次）。请求体超过 shimInlineMax 时，
//    把 content 里的 data: 素材（从大到小）存成本站 72 小时有效的 /files/ 地址（monitor /internal/blob），换成 URL 再发。
//    存不下 / monitor 不通时回 400，说明原因，不再发给上游。

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"sort"
	"strings"
	"time"
)

const (
	// 与 monitor/asset.py 的 NO_TEXT_PROMPT 一字不差
	noTextPrompt = "[relay:no-text-prompt]"
	// 运营商网关请求体上限约 1MiB；留出余量
	shimInlineMax = 1000000
	// 小于这个的 data: 素材不值得换（换成地址也省不了多少）
	shimInlineMinItem = 4 << 10
)

var mediaKeys = []string{"image_url", "video_url", "audio_url"}

// shimStripNoText 删掉 content 里文字正好是占位 prompt 的项。没有就原样返回（第二个返回值 false）。
func shimStripNoText(body []byte) ([]byte, bool) {
	if !bytes.Contains(body, []byte(noTextPrompt)) {
		return body, false
	}
	top, order, _, ok := topLevelPairs(bytes.TrimSpace(body))
	if !ok {
		return body, false
	}
	var items []json.RawMessage
	if json.Unmarshal(top["content"], &items) != nil {
		return body, false
	}
	kept := items[:0:0]
	for _, raw := range items {
		var it struct {
			Type string `json:"type"`
			Text string `json:"text"`
		}
		if json.Unmarshal(raw, &it) == nil && it.Type == "text" && strings.TrimSpace(it.Text) == noTextPrompt {
			continue
		}
		kept = append(kept, raw)
	}
	if len(kept) == len(items) {
		return body, false
	}
	top["content"], _ = encodeJSON(kept)
	return writePairs(top, order), true
}

// blobStore 把一段素材存成公网可下载的地址（生产里是 monitor 的 /internal/blob）。
type blobStore func(ctx context.Context, data []byte, mime string) (string, error)

type inlineRef struct {
	item, size int
	key        string
}

// parseDataURI 只认 base64 写法：data:<mime>;base64,<数据>
func parseDataURI(s string) (mime string, data []byte, ok bool) {
	if !strings.HasPrefix(s, "data:") {
		return "", nil, false
	}
	comma := strings.IndexByte(s, ',')
	if comma < 0 || !strings.HasSuffix(strings.ToLower(s[:comma]), ";base64") {
		return "", nil, false
	}
	mime = strings.ToLower(strings.TrimSuffix(strings.TrimSuffix(s[5:comma], ";base64"), ";BASE64"))
	payload := strings.Map(func(r rune) rune {
		if r == '\n' || r == '\r' || r == ' ' || r == '\t' {
			return -1
		}
		return r
	}, s[comma+1:])
	data, err := base64.StdEncoding.DecodeString(payload)
	if err != nil {
		if data, err = base64.RawStdEncoding.DecodeString(strings.TrimRight(payload, "=")); err != nil {
			return "", nil, false
		}
	}
	return mime, data, true
}

// shimOffloadInline：请求体超过 limit 时，从大到小把 content 里的 data: 素材换成 store 给的地址，直到不超过 limit。
// 返回 (新请求体, 换了几个, 错误)。没超 / 不是 JSON / 没有可换的素材时原样返回、n=0。
func shimOffloadInline(ctx context.Context, body []byte, limit int, store blobStore) ([]byte, int, error) {
	if len(body) <= limit || !bytes.Contains(body, []byte(`"data:`)) {
		return body, 0, nil
	}
	top, order, _, ok := topLevelPairs(bytes.TrimSpace(body))
	if !ok {
		return body, 0, nil
	}
	var items []map[string]json.RawMessage
	if json.Unmarshal(top["content"], &items) != nil {
		return body, 0, nil
	}
	var refs []inlineRef
	objs := make([]map[string]map[string]json.RawMessage, len(items))
	for i, it := range items {
		for _, k := range mediaKeys {
			var obj map[string]json.RawMessage
			if it[k] == nil || json.Unmarshal(it[k], &obj) != nil {
				continue
			}
			u, _ := rawString(obj["url"])
			if strings.HasPrefix(u, "data:") && len(u) >= shimInlineMinItem {
				if objs[i] == nil {
					objs[i] = map[string]map[string]json.RawMessage{}
				}
				objs[i][k] = obj
				refs = append(refs, inlineRef{item: i, key: k, size: len(u)})
			}
		}
	}
	if len(refs) == 0 {
		return body, 0, nil
	}
	sort.SliceStable(refs, func(a, b int) bool { return refs[a].size > refs[b].size })
	est, n := len(body), 0
	for _, ref := range refs {
		if est <= limit {
			break
		}
		obj := objs[ref.item][ref.key]
		u, _ := rawString(obj["url"])
		mime, data, ok := parseDataURI(u)
		if !ok {
			return body, n, fmt.Errorf("content[%d].%s.url 不是合法的 base64 data URI", ref.item, ref.key)
		}
		addr, err := store(ctx, data, mime)
		if err != nil {
			return body, n, fmt.Errorf("content[%d].%s 转存失败：%v", ref.item, ref.key, err)
		}
		obj["url"], _ = encodeJSON(addr)
		items[ref.item][ref.key], _ = encodeJSON(obj)
		est -= ref.size - len(addr)
		n++
	}
	top["content"], _ = encodeJSON(items)
	return writePairs(top, order), n, nil
}

// monitorBlobStore：POST 原始字节到 monitor 的 /internal/blob（容器网络内），拿回 https://<站点>/files/<id>。
func monitorBlobStore(endpoint string) blobStore {
	cl := &http.Client{Timeout: 90 * time.Second}
	return func(ctx context.Context, data []byte, mime string) (string, error) {
		req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(data))
		if err != nil {
			return "", err
		}
		req.Header.Set("Content-Type", "application/octet-stream")
		req.Header.Set("X-Blob-Type", mime)
		resp, err := cl.Do(req)
		if err != nil {
			return "", err
		}
		defer resp.Body.Close()
		b, _ := io.ReadAll(io.LimitReader(resp.Body, 64<<10))
		var out struct {
			URL   string `json:"url"`
			Error string `json:"error"`
		}
		_ = json.Unmarshal(b, &out)
		if resp.StatusCode != http.StatusOK || !strings.HasPrefix(out.URL, "http") {
			if out.Error == "" {
				out.Error = fmt.Sprintf("HTTP %d", resp.StatusCode)
			}
			return "", errors.New(out.Error)
		}
		return out.URL, nil
	}
}
