package main

// 火山方舟原生语音合成路径 /api/v3/tts/unidirectional（2026-12-24）。
//
// nginx 把它内部改写到站内 /v1/audio/speech（带 X-Relay-Native: ark-tts），闸门在这里做双向转换：
// 请求：方舟写法 {"user":{"uid":"…"},"req_params":{"text":"…","speaker":"…","audio_params":{"format":"mp3",…}}}
//       → 站内 OpenAI 写法 {"model":"seed-tts-2.0","input":text,"voice":speaker,"response_format":fmt}，
//       这样 new-api 的 TTS 渠道、按字符计费、余额并发限制都照常生效（monitor/tts.py 再转上游）。
// 应答：站内返回音频二进制 → 方舟流式写法（多行 JSON，每行一个 base64 音频块，最后一行 code=20000000 + usage）。
//
// 只处理带 X-Relay-Native: ark-tts 的请求；普通 /v1/audio/speech 不受影响。

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"io"
	"net/http"
	"strconv"
	"strings"
	"unicode/utf8"
)

const arkTTSOutHeader = "X-Relay-Ark-TTS-Out"
const arkTTSWordsHeader = "X-Relay-Ark-TTS-Words"

type arkTTSRequest struct {
	Model     string          `json:"model"`
	Input     string          `json:"input"`
	Text      string          `json:"text"`
	Voice     string          `json:"voice"`
	Speaker   string          `json:"speaker"`
	User      json.RawMessage `json:"user"`
	ReqParams *struct {
		Model   string `json:"model"`
		Text    string `json:"text"`
		Speaker string `json:"speaker"`
		Voice   string `json:"voice"`
		Audio   *struct {
			Format     string `json:"format"`
			SampleRate int    `json:"sample_rate"`
		} `json:"audio_params"`
	} `json:"req_params"`
}

// translateArkTTS 把方舟 TTS 请求体换成站内 /v1/audio/speech 请求体。
// 成功返回 ("", "")；失败返回 (param, message)。
func translateArkTTS(r *http.Request) (string, string) {
	if r.Body == nil {
		return "req_params.text", "请求体为空：缺少 req_params.text"
	}
	raw, err := io.ReadAll(io.LimitReader(r.Body, 2<<20+1))
	if err != nil || len(raw) > 2<<20 {
		return "", "请求体过大或读取失败（TTS 请求体上限 2MB）"
	}
	r.Body.Close()
	var in arkTTSRequest
	if json.Unmarshal(raw, &in) != nil {
		return "", "请求体不是合法的 JSON"
	}
	text := ""
	model := strings.TrimSpace(in.Model)
	speaker := ""
	format := ""
	if in.ReqParams != nil {
		text = in.ReqParams.Text
		if model == "" {
			model = strings.TrimSpace(in.ReqParams.Model)
		}
		speaker = strings.TrimSpace(in.ReqParams.Speaker)
		if speaker == "" {
			speaker = strings.TrimSpace(in.ReqParams.Voice)
		}
		if in.ReqParams.Audio != nil {
			format = strings.ToLower(strings.TrimSpace(in.ReqParams.Audio.Format))
		}
	}
	if strings.TrimSpace(text) == "" {
		text = in.Input
	}
	if strings.TrimSpace(text) == "" {
		text = in.Text
	}
	if strings.TrimSpace(text) == "" {
		return "req_params.text", "缺少要合成的文字：请传 req_params.text（非空字符串）"
	}
	if model == "" {
		model = "seed-tts-2.0"
	}
	if speaker == "" {
		speaker = strings.TrimSpace(in.Speaker)
	}
	if speaker == "" {
		speaker = strings.TrimSpace(in.Voice)
	}
	if speaker == "" {
		speaker = env("GATE_TTS_DEFAULT_SPEAKER", "saturn_zh_female_keainvsheng_tob")
	}
	switch format {
	case "mp3", "wav", "pcm", "ogg_opus":
	default:
		format = "mp3"
	}
	body, _ := json.Marshal(map[string]any{
		"model":           model,
		"input":           text,
		"voice":           speaker,
		"response_format": format,
	})
	r.Body = io.NopCloser(bytes.NewReader(body))
	r.ContentLength = int64(len(body))
	r.Header.Set("Content-Length", strconv.Itoa(len(body)))
	r.Header.Set("Content-Type", "application/json")
	r.Header.Set(arkTTSOutHeader, "1")
	r.Header.Set(arkTTSWordsHeader, strconv.Itoa(utf8.RuneCountInString(text)))
	return "", ""
}

type arkTTSLine struct {
	Code    int            `json:"code"`
	Message string         `json:"message"`
	Data    *string        `json:"data"`
	Usage   map[string]int `json:"usage,omitempty"`
}

const arkTTSChunkBytes = 4096

// arkTTSResponse 是 ModifyResponse 的一段：把站内 TTS 的音频二进制包成方舟 NDJSON。
func arkTTSResponse(resp *http.Response) {
	req := resp.Request
	if req == nil || req.Header.Get(arkTTSOutHeader) != "1" {
		return
	}
	if resp.StatusCode != http.StatusOK || resp.Header.Get("Content-Encoding") != "" {
		return
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, 64<<20+1))
	if err != nil || len(body) > 64<<20 {
		resp.Body = struct {
			io.Reader
			io.Closer
		}{io.MultiReader(bytes.NewReader(body), resp.Body), resp.Body}
		return
	}
	resp.Body.Close()
	words, _ := strconv.Atoi(req.Header.Get(arkTTSWordsHeader))
	var out bytes.Buffer
	enc := json.NewEncoder(&out)
	enc.SetEscapeHTML(false)
	for off := 0; off < len(body); off += arkTTSChunkBytes {
		end := off + arkTTSChunkBytes
		if end > len(body) {
			end = len(body)
		}
		s := base64.StdEncoding.EncodeToString(body[off:end])
		_ = enc.Encode(arkTTSLine{Code: 0, Message: "", Data: &s})
	}
	_ = enc.Encode(arkTTSLine{Code: 20000000, Message: "OK", Data: nil, Usage: map[string]int{"text_words": words}})
	nb := out.Bytes()
	resp.Body = io.NopCloser(bytes.NewReader(nb))
	resp.ContentLength = int64(len(nb))
	resp.Header.Set("Content-Length", strconv.Itoa(len(nb)))
	resp.Header.Set("Content-Type", "text/plain; charset=utf-8")
}
