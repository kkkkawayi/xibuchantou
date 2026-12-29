package main

// 视频参数归一化 + 分辨率校验（2026-11-18 起；11-19 扩到所有按 token 计费的 Seedance 模型）。
//
// 这些模型都走内置豆包插件（渠道类型 45）。插件 1.3.0 转上游时只带 metadata 里的字段和顶层 seconds；
// 顶层 duration / resolution / ratio 等、以及 /v1/videos 的 size 都会被丢掉，可提交时的预扣又是按顶层 duration、size 估的，
// 没写分辨率还按 1080p、没写时长按 30 秒估。结果是：客户写了顶层 duration=4 却拿到上游默认的 5 秒，
// 写 size=1920x1080 却拿到 720p；每条任务完成后按实际结算，把多预扣的退回来，使用记录里就是一串「异步任务退款」。
//
// 这里做四件事（metadata 里已有的字段一律不覆盖）：
//  1. 顶层 resolution/ratio/seed/generate_audio/watermark/camera_fixed/return_last_frame 挪进 metadata；
//     /v1/video/generations 的顶层 duration 也挪进去（/v1/videos 的 duration 插件会当 seconds 转发，不动）。
//  2. size 推出 metadata.resolution（同插件的分档规则），比例和支持的某一档一致时补 metadata.ratio。
//  3. 校验分辨率：写了该模型没有的档（如 760p、运营商线路的 4k）直接回 400，error.param = resolution（或 size），
//     并列出可选值。不校验的话，不在插件枚举里的值会被宿主报成看不出是哪个参数的 plugin_usage_invalid，
//     在枚举里但模型不支持的值（如 4k）要到上游才被拒、报错还被包成字符串。大小写不同（720P）、2160p 这类写法顺手改成插件写法。
//  4. 只对实测过上游默认值的线路（运营商线路 yys，fill=true）：还是没有分辨率就补 720p；Seedance 2.0 没有时长就补 5 秒，
//     出片不变，只是预扣不再按最贵估。带参考视频（视频编辑/续写要跟随原视频）或 draft 时不补。2.5 不写时长是模型自选长度，不补。
//  5. 样片模式（2026-11-20，规则见 draft.go）：draft=true 只能 480p，不写补 480p；不支持的模型直接拒。
//     metadata.content 里是 draft_task（样片转成片）时按上游规则先查写法，不写分辨率补 1080p。
//
// 管哪些模型：内置的运营商线路四个名字（另有两个旧名 */dx，见 legacyVideoModels），加上 estimates.json 里 video_params 登记的（每天同步价格时由 sync_upstream.py 写，
// 列出每个按 token 计费的 Seedance 模型 / 线路的可选分辨率）。不在表里的模型、解析不了的 JSON、metadata 不是对象等一律原样转发。

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"mime"
	"mime/multipart"
	"regexp"
	"slices"
	"strconv"
	"strings"
)

// videoModel 是一个模型的视频参数规则。
type videoModel struct {
	Res  []string `json:"res"`  // 可选分辨率（插件写法 480p / 720p / 1080p / 4k）；空 = 不校验
	Dur  int      `json:"dur"`  // fill 时不写时长补几秒（0 = 不补）
	Fill bool     `json:"fill"` // 是否补默认分辨率 / 时长（只有实测过上游默认值的线路才开）
	Note string   `json:"note"` // 报错时附加的说明（如「运营商线路不开放 4k」）
	// 样片模式（draft）：nil = 没实测过，原样转发；false = 不支持，draft / draft_task 直接拒；
	// true = 支持样片（draft=true）和样片转成片（draft_task，成片要经上游转接改写，见 draft.go）
	Draft *bool `json:"draft,omitempty"`
	// 顶层 output_format 是否挪进 metadata（2026-12-29）：支持 mov 封装、但不支持样片模式的模型（Seedance 2.5-flash）。
	// 之前只有 Draft=true 的 2.5 才挪，其它模型顶层写 output_format 会被内置插件丢掉；Draft=false 时 draft 仍会被拒。
	OutputFormat bool `json:"output_format,omitempty"`
}

var (
	draftYes = true
	draftNo  = false
)

var yysRes = []string{"480p", "720p", "1080p", "4k"}

// 运营商线路（yys）：estimates.json 没登记时用这份（2026-11-18 实测：默认 720p，2.0 默认 5 秒；
// 2026-12-03 起 4k 由 shim 分流到官转 t 组，故这里放行 4k）。2026-11-20 起对外用火山官方 model-id
var builtinVideoModels = map[string]videoModel{
	"doubao-seedance-2-0-260128":     {Res: yysRes, Dur: 5, Fill: true, Note: "4k 由官转线路出片", Draft: &draftNo},
	"doubao-seedance-2-0-260128/yys": {Res: yysRes, Dur: 5, Fill: true, Note: "4k 由官转线路出片", Draft: &draftNo},
	"doubao-seedance-2-5-260628":     {Res: yysRes, Fill: true, Note: "4k 由官转线路出片", Draft: &draftYes},
	"doubao-seedance-2-5-260628/yys": {Res: yysRes, Fill: true, Note: "4k 由官转线路出片", Draft: &draftYes},
}

// 旧模型名：运营商线路后缀 2026-11-19 从 /dx 改成 /yys，2026-11-20 模型名从电信接入点名（*-s1-nd）改成火山官方 model-id。
// 已经接入的客户还在用旧名，闸门把请求体里的旧名换成新名再转发（渠道、定价、模型列表里都只有新名，旧名不对外出现）。
var legacyVideoModels = map[string]string{
	"doubao-seedance-2-0-s1-nd":     "doubao-seedance-2-0-260128",
	"doubao-seedance-2-0-s1-nd/yys": "doubao-seedance-2-0-260128/yys",
	"doubao-seedance-2-0-s1-nd/dx":  "doubao-seedance-2-0-260128/yys",
	"doubao-seedance-2-5-s1-nd":     "doubao-seedance-2-5-260628",
	"doubao-seedance-2-5-s1-nd/yys": "doubao-seedance-2-5-260628/yys",
	"doubao-seedance-2-5-s1-nd/dx":  "doubao-seedance-2-5-260628/yys",
}

func canonicalVideoModel(model string) string {
	if n, ok := legacyVideoModels[model]; ok {
		return n
	}
	return model
}

type videoLookup func(model string) (videoModel, bool)

func builtinVideoLookup(model string) (videoModel, bool) {
	v, ok := builtinVideoModels[model]
	return v, ok
}

// paramError 是要直接回给客户的参数错误（结构化：code / param / message）。
type paramError struct {
	Status  int
	Code    string
	Param   string
	Message string
	Allowed []string
}

var videoTopParams = []string{"resolution", "ratio", "seed", "generate_audio", "watermark", "camera_fixed", "return_last_frame"}

// 只有支持样片模式的模型（videoModel.Draft=true）才挪这两个：其他模型以前顶层写了也被插件丢掉，挪进去反而可能被上游拒
var videoDraftParams = []string{"draft", "output_format"}

// 宿主 TaskSubmitReq 的字段。宿主按 Go JSON 解码，字段名不分大小写（Seconds、MODEL 也认），
// 闸门按原样认字段，大小写不同就会对不上（例如写 "Seconds":"0.01" 让预扣几乎为 0），所以大小写不对的一律拒绝。
var hostTaskFields = []string{"prompt", "model", "mode", "image", "images", "size", "duration", "seconds", "input_reference", "metadata"}

// 小请求体一律整块解析；大于这个的（几十 MB 的 base64 素材）才走「流式扫 model」的快路
const videoFullParseMax = 4 << 20

// countFold 数 pat 在 b 里出现几次（ASCII 不分大小写，不分配内存）
func countFold(b, pat []byte) int {
	n := 0
	for i := 0; i+len(pat) <= len(b); i++ {
		j := 0
		for j < len(pat) && (b[i+j]|0x20) == (pat[j]|0x20) {
			j++
		}
		if j == len(pat) {
			n++
		}
	}
	return n
}

var intLike = regexp.MustCompile(`^-?\d{1,6}$`)

// isIntValue：JSON 整数，或内容是整数的字符串（"5"）
func isIntValue(v json.RawMessage) bool {
	t := bytes.TrimSpace(v)
	if s, ok := rawString(t); ok {
		return intLike.MatchString(strings.TrimSpace(s))
	}
	return intLike.Match(t)
}

var videoRatios = []struct {
	name string
	v    float64
}{{"16:9", 16.0 / 9}, {"9:16", 9.0 / 16}, {"1:1", 1}, {"4:3", 4.0 / 3}, {"3:4", 3.0 / 4}, {"21:9", 21.0 / 9}}

// sizeTier：480p/720p/1080p/4k 原样；宽x高 按像素面积落到最近的一档（相邻两档面积的几何平均为界）。
// 不按长边：火山官方 1:1 的 720p 是 960x960、4:3 的 1080p 是 1664x1248，按长边会被降一档（审核 2026-11-19 指出）。
func sizeTier(size string) (tier string, w, h int, ok bool) {
	s := strings.ToLower(strings.TrimSpace(size))
	switch s {
	case "480p", "720p", "1080p", "4k":
		return s, 0, 0, true
	}
	parts := strings.Split(strings.Replace(s, "*", "x", 1), "x")
	if len(parts) != 2 {
		return "", 0, 0, false
	}
	w, e1 := strconv.Atoi(strings.TrimSpace(parts[0]))
	h, e2 := strconv.Atoi(strings.TrimSpace(parts[1]))
	if e1 != nil || e2 != nil || w <= 0 || h <= 0 {
		return "", 0, 0, false
	}
	switch a := w * h; {
	case a >= 4147200: // √(1920·1080 × 3840·2160)
		return "4k", w, h, true
	case a >= 1382400: // √(1280·720 × 1920·1080)
		return "1080p", w, h, true
	case a >= 614400: // √(640·640 × 1280·720)
		return "720p", w, h, true
	}
	return "480p", w, h, true
}

func sizeRatio(w, h int) string {
	if w <= 0 || h <= 0 {
		return ""
	}
	r := float64(w) / float64(h)
	for _, c := range videoRatios {
		if math.Abs(r-c.v)/c.v < 0.015 {
			return c.name
		}
	}
	return ""
}

func isBlank(v json.RawMessage) bool {
	t := string(bytes.TrimSpace(v))
	return t == "null" || t == `""`
}

func rawString(v json.RawMessage) (string, bool) {
	var s string
	if json.Unmarshal(v, &s) != nil {
		return "", false
	}
	return s, true
}

// normRes 把分辨率写法统一成插件写法：大小写、首尾空格不计，2160p 即 4k。
func normRes(s string) string {
	s = strings.ToLower(strings.TrimSpace(s))
	if s == "2160p" {
		return "4k"
	}
	return s
}

var resNum = regexp.MustCompile(`^(\d{3,4})p?$`)

// nearRes：写成 760p / 1000p 这类接近某一档的，提示「是不是 720p」。差太远不猜。
func nearRes(s string, allowed []string) string {
	m := resNum.FindStringSubmatch(normRes(s))
	if m == nil {
		return ""
	}
	n, _ := strconv.Atoi(m[1])
	best, diff := "", 1<<30
	for _, a := range allowed {
		am := resNum.FindStringSubmatch(a)
		if am == nil {
			continue
		}
		v, _ := strconv.Atoi(am[1])
		if d := abs(v - n); d < diff {
			best, diff = a, d
		}
	}
	if best != "" && diff <= 120 && best != normRes(s) {
		return best
	}
	return ""
}

func abs(x int) int {
	if x < 0 {
		return -x
	}
	return x
}

func resolutionError(param, model, value, tier string, vm videoModel) *paramError {
	allowed := strings.Join(vm.Res, "、")
	var b strings.Builder
	if param == "size" {
		if tier == "" {
			fmt.Fprintf(&b, "size 写法不对：%q。请写 宽x高（如 1280x720），或改用 resolution", value)
		} else {
			fmt.Fprintf(&b, "size %q 对应 %s，%s 不支持这一档", value, tier, model)
		}
		fmt.Fprintf(&b, "；%s 可选分辨率：%s", model, allowed)
	} else {
		fmt.Fprintf(&b, "resolution 取值 %q 无效：%s 可选 %s", value, model, allowed)
		if near := nearRes(value, vm.Res); near != "" {
			fmt.Fprintf(&b, "（是不是想写 %s？）", near)
		}
	}
	if (normRes(value) == "4k" || tier == "4k") && vm.Note != "" {
		fmt.Fprintf(&b, "。%s", vm.Note)
	}
	return &paramError{Status: 400, Code: "InvalidParameter", Param: param, Message: b.String(), Allowed: vm.Res}
}

// normalizeVideoBody 返回改写后的请求体、改了哪些字段（没改就原样返回 body 与 nil），以及要直接回给客户的参数错误。
func normalizeVideoBody(path string, body []byte, lookup videoLookup) ([]byte, []string, *paramError) {
	generations := path == "/v1/video/generations"
	if !generations && path != "/v1/videos" {
		return body, nil, nil
	}
	if lookup == nil {
		lookup = builtinVideoLookup
	}
	trimmed := bytes.TrimSpace(body)
	if len(trimmed) == 0 || trimmed[0] != '{' {
		return body, nil, nil // multipart 等不处理
	}
	// 大请求体（几十 MB 的 base64 素材）先流式扫顶层 model，不是表里的模型就不整块解析。
	// 只有确定没有歧义时才走这条快路：model 在前 256KB 里、不分大小写只出现一次（宿主取最后一个、不分大小写）、
	// 没有 \u 转义（转义写的键名流式扫和字节计数都看不出来）。其余情况都整块解析再判断。
	if len(trimmed) > videoFullParseMax && countFold(trimmed, []byte(`"model"`)) == 1 && !bytes.Contains(trimmed, []byte(`\u`)) {
		if model, _ := topLevelModel(bytes.NewReader(trimmed), 256<<10); model != "" {
			if _, known := lookup(canonicalVideoModel(model)); !known {
				return body, nil, nil
			}
		}
	}
	top, order, dups, ok := topLevelPairs(trimmed)
	if !ok {
		return body, nil, nil
	}
	if len(dups) > 0 {
		// 同名键写两次：闸门、new-api、插件取的不是同一个（一个取第一个、一个取最后一个），直接拒绝
		return body, nil, &paramError{Status: 400, Code: "InvalidParameter", Param: dups[0],
			Message: fmt.Sprintf("请求体里 %s 写了不止一次，请只保留一个", dups[0])}
	}
	for _, k := range order {
		for _, f := range hostTaskFields {
			if k != f && strings.EqualFold(k, f) {
				return body, nil, &paramError{Status: 400, Code: "InvalidParameter", Param: f,
					Message: fmt.Sprintf("字段名 %q 大小写不对，请写成 %s", k, f)}
			}
		}
	}
	model, _ := rawString(top["model"])
	vm, known := lookup(canonicalVideoModel(model))
	if !known {
		return body, nil, nil
	}
	var changed []string
	if n := canonicalVideoModel(model); n != model {
		top["model"], _ = encodeJSON(n)
		changed = append(changed, "model "+model+"→"+n)
		model = n
	}
	meta := map[string]json.RawMessage{}
	if raw, has := top["metadata"]; has && string(bytes.TrimSpace(raw)) != "null" {
		// 宿主也收「JSON 字符串形式」的 metadata（先按字符串解开再按对象解析），这里同样解开，改写后输出成对象
		if s, isStr := rawString(raw); isStr {
			if json.Unmarshal([]byte(s), &meta) != nil || meta == nil {
				return body, nil, nil // 解不开的字符串宿主也当没写，原样转发
			}
			changed = append(changed, "metadata string→object")
		} else if json.Unmarshal(raw, &meta) != nil || meta == nil {
			return body, nil, nil
		}
	}
	move := func(name string) {
		v, has := top[name]
		if !has {
			return
		}
		if _, exists := meta[name]; !exists {
			meta[name] = v
			changed = append(changed, name+"→metadata")
		} else {
			changed = append(changed, "drop top "+name)
		}
		delete(top, name)
	}
	for _, p := range videoTopParams {
		move(p)
	}
	if generations {
		move("duration")
	}
	if vm.Draft != nil && *vm.Draft {
		for _, p := range videoDraftParams {
			move(p)
		}
	} else {
		if vm.OutputFormat {
			move("output_format") // 支持 mov、不支持样片的模型（2.5-flash）：只挪 output_format，draft 照旧拒绝
		}
		if vm.Draft != nil && string(bytes.TrimSpace(top["draft"])) == "true" {
			meta["draft"] = top["draft"] // 交给下面按「不支持样片」拒绝
		}
	}
	// 时长只收整数：宿主把小数 seconds 当 0 放行，插件却按小数预扣（"0.01" 秒几乎不预扣），上游再按默认时长出片
	if v, has := top["seconds"]; has && !isBlank(v) && !isIntValue(v) {
		return body, nil, &paramError{Status: 400, Code: "InvalidParameter", Param: "seconds", Message: fmt.Sprintf("seconds 必须是整数秒（收到 %s）", bytes.TrimSpace(v))}
	}
	for _, k := range []string{"duration", "frames"} {
		if v, has := meta[k]; has && !isBlank(v) && !isIntValue(v) {
			return body, nil, &paramError{Status: 400, Code: "InvalidParameter", Param: k, Message: fmt.Sprintf("%s 必须是整数（收到 %s）", k, bytes.TrimSpace(v))}
		}
	}
	if v, has := top["duration"]; has && !generations && !isBlank(v) && !isIntValue(v) {
		return body, nil, &paramError{Status: 400, Code: "InvalidParameter", Param: "duration", Message: fmt.Sprintf("duration 必须是整数秒（收到 %s）", bytes.TrimSpace(v))}
	}
	if raw, has := meta["resolution"]; has && isBlank(raw) {
		delete(meta, "resolution") // null / "" 当没写（有的 SDK 把没填的字段序列化成 null）
		changed = append(changed, "drop empty resolution")
	}
	if raw, has := meta["resolution"]; has {
		s, isStr := rawString(raw)
		if !isStr {
			return body, nil, &paramError{Status: 400, Code: "InvalidParameter", Param: "resolution",
				Message: fmt.Sprintf("resolution 必须是字符串：%s 可选 %s", model, strings.Join(vm.Res, "、")), Allowed: vm.Res}
		}
		if n := normRes(s); len(vm.Res) > 0 {
			if !slices.Contains(vm.Res, n) {
				return body, nil, resolutionError("resolution", model, s, "", vm)
			}
			if n != s {
				meta["resolution"], _ = json.Marshal(n)
				changed = append(changed, "resolution "+n)
			}
		}
	} else if rawSize, has := top["size"]; has && string(bytes.TrimSpace(rawSize)) != "null" {
		s, isStr := rawString(rawSize)
		tier, w, h, ok := "", 0, 0, false
		if isStr {
			tier, w, h, ok = sizeTier(s)
		}
		if !ok {
			if len(vm.Res) > 0 {
				return body, nil, resolutionError("size", model, strings.Trim(string(rawSize), `"`), "", vm)
			}
		} else {
			if len(vm.Res) > 0 && !slices.Contains(vm.Res, tier) {
				return body, nil, resolutionError("size", model, s, tier, vm)
			}
			meta["resolution"], _ = json.Marshal(tier)
			changed = append(changed, "size→resolution "+tier)
			if _, hasRatio := meta["ratio"]; !hasRatio {
				if ratio := sizeRatio(w, h); ratio != "" {
					meta["ratio"], _ = json.Marshal(ratio)
					changed = append(changed, "size→ratio "+ratio)
				}
			}
		}
	}
	// 顶层 seconds 与 metadata.duration 都写了：插件会以 seconds 为准，文档写的是 metadata 优先，按文档去掉顶层 seconds
	if sec, hasSec := top["seconds"]; hasSec {
		if d, hasDur := meta["duration"]; hasDur && !isBlank(d) {
			delete(top, "seconds")
			changed = append(changed, "drop top seconds")
		} else if t := bytes.TrimSpace(sec); len(t) > 0 && (t[0] == '-' || (t[0] >= '0' && t[0] <= '9')) {
			// 宿主的 seconds 是字符串字段（OpenAI 写法 "4"），写成数字 4 会被报 cannot unmarshal number，顺手转成字符串
			top["seconds"], _ = encodeJSON(string(t))
			changed = append(changed, "seconds→string")
		}
	}
	videoInput := bytes.Contains(meta["content"], []byte(`"video_url"`))
	draft := string(bytes.TrimSpace(meta["draft"])) == "true"
	finalStage := hasDraftTask(meta["content"])
	if finalStage {
		// 样片转成片：先查写法（网络相关的归属 / 状态检查在 draft.go），成片只有 1080p，不写就补上
		if perr := checkDraftFinal(generations, model, vm, top, meta); perr != nil {
			return body, nil, perr
		}
		if _, has := meta["resolution"]; !has {
			meta["resolution"] = json.RawMessage(`"1080p"`)
			changed = append(changed, "draft final resolution 1080p")
		}
	} else if draft && vm.Draft != nil {
		if !*vm.Draft {
			return body, nil, &paramError{Status: 400, Code: "InvalidParameter", Param: "draft",
				Message: fmt.Sprintf("%s 不支持样片模式（draft），目前只有 Seedance 2.5（doubao-seedance-2-5-260628）支持", model)}
		}
		if raw, has := meta["resolution"]; has {
			if s, _ := rawString(raw); normRes(s) != "480p" {
				return body, nil, &paramError{Status: 400, Code: "InvalidParameter", Param: "resolution",
					Message: fmt.Sprintf("样片模式（draft=true）只出 480p，resolution 请写 480p 或不写（收到 %q）", s), Allowed: []string{"480p"}}
			}
		} else {
			meta["resolution"] = json.RawMessage(`"480p"`) // 上游样片默认就是 480p；写明了预扣才按 480p 算
			changed = append(changed, "draft resolution 480p")
		}
	}
	if vm.Fill && !videoInput && !draft && !finalStage {
		if _, has := meta["resolution"]; !has {
			meta["resolution"] = json.RawMessage(`"720p"`)
			changed = append(changed, "default resolution 720p")
		}
		_, d1 := meta["duration"]
		_, d2 := meta["frames"]
		_, d3 := top["seconds"]
		_, d4 := top["duration"] // 只有 /v1/videos 会留着顶层 duration
		if vm.Dur > 0 && !d1 && !d2 && !d3 && !d4 {
			meta["duration"] = json.RawMessage(strconv.Itoa(vm.Dur))
			changed = append(changed, "default duration "+strconv.Itoa(vm.Dur))
		}
	}
	if len(changed) == 0 {
		return body, nil, nil
	}
	m, err := encodeJSON(meta)
	if err != nil {
		return body, nil, nil
	}
	top["metadata"] = m
	return writePairs(top, order), changed, nil
}

var multipartBool = map[string]bool{"generate_audio": true, "watermark": true, "camera_fixed": true, "return_last_frame": true, "draft": true}
var multipartInt = map[string]bool{"duration": true, "seed": true} // seconds 宿主要字符串（OpenAI 写法 "4"），保持原样

// multipartVideoToJSON：/v1/videos 用 multipart 提交（OpenAI SDK、curl -F 的默认写法）时，表单字段换成同样内容的 JSON，
// 后面再走 normalizeVideoBody。内置豆包插件的 multipart 分支本来就不收文件（素材要写成 metadata.content 里的 URL），
// 字段与 JSON 写法一一对应，只是全是字符串：metadata 按 JSON 解析，duration/seed 是整数就写成数字（seconds 宿主要求字符串，不转），
// generate_audio 等写成布尔。有文件、同名字段多次、解析失败、不是表里的模型：原样返回 (nil, false)，交给 new-api 处理。
func multipartVideoToJSON(ctype string, body []byte, lookup videoLookup) ([]byte, bool) {
	mt, params, err := mime.ParseMediaType(ctype)
	if err != nil || mt != "multipart/form-data" || params["boundary"] == "" {
		return nil, false
	}
	if lookup == nil {
		lookup = builtinVideoLookup
	}
	mr := multipart.NewReader(bytes.NewReader(body), params["boundary"])
	vals := map[string]json.RawMessage{}
	var order []string
	for {
		part, err := mr.NextPart()
		if err == io.EOF {
			break
		}
		if err != nil || part.FileName() != "" {
			return nil, false
		}
		name := part.FormName()
		if name == "" {
			return nil, false
		}
		if _, dup := vals[name]; dup {
			return nil, false
		}
		raw, err := io.ReadAll(io.LimitReader(part, int64(len(body))+1))
		if err != nil {
			return nil, false
		}
		v := string(raw)
		var enc json.RawMessage
		switch {
		case name == "metadata":
			var m map[string]json.RawMessage
			if json.Unmarshal(raw, &m) != nil || m == nil {
				return nil, false // 插件会报 metadata must be a JSON object string
			}
			enc = json.RawMessage(bytes.TrimSpace(raw))
		case multipartBool[name] && (v == "true" || v == "false"):
			enc = json.RawMessage(v)
		case multipartInt[name] && intRe.MatchString(strings.TrimSpace(v)):
			enc = json.RawMessage(strings.TrimSpace(v))
		default:
			enc, _ = encodeJSON(v)
		}
		vals[name] = enc
		order = append(order, name)
	}
	model, _ := rawString(vals["model"])
	if _, known := lookup(canonicalVideoModel(model)); !known {
		return nil, false
	}
	return writePairs(vals, order), true
}

var intRe = regexp.MustCompile(`^-?\d{1,10}$`)

// topLevelPairs 解析顶层对象，同时记下键的原始顺序（model 在前的话闸门后面按前 256KB 找 model 还能找到）。
func topLevelPairs(b []byte) (map[string]json.RawMessage, []string, []string, bool) {
	dec := json.NewDecoder(bytes.NewReader(b))
	if t, err := dec.Token(); err != nil || t != json.Delim('{') {
		return nil, nil, nil, false
	}
	top := map[string]json.RawMessage{}
	var order, dups []string
	for dec.More() {
		t, err := dec.Token()
		if err != nil {
			return nil, nil, nil, false
		}
		k, isKey := t.(string)
		var v json.RawMessage
		if !isKey || dec.Decode(&v) != nil {
			return nil, nil, nil, false
		}
		if _, dup := top[k]; !dup {
			order = append(order, k)
		} else {
			dups = append(dups, k)
		}
		top[k] = v
	}
	if t, err := dec.Token(); err != nil || t != json.Delim('}') {
		return nil, nil, nil, false
	}
	if _, err := dec.Token(); err == nil { // 对象后面还有东西
		return nil, nil, nil, false
	}
	return top, order, dups, true
}

// writePairs 按原顺序写回（删掉的键跳过，新加的 metadata 放最后），没动过的值原样输出。
func writePairs(top map[string]json.RawMessage, order []string) []byte {
	if !slices.Contains(order, "metadata") {
		order = append(order, "metadata")
	}
	var buf bytes.Buffer
	buf.WriteByte('{')
	n := 0
	for _, k := range order {
		v, has := top[k]
		if !has {
			continue
		}
		if n > 0 {
			buf.WriteByte(',')
		}
		n++
		kb, _ := encodeJSON(k)
		buf.Write(kb)
		buf.WriteByte(':')
		buf.Write(v)
	}
	buf.WriteByte('}')
	return buf.Bytes()
}

// encodeJSON 不转义 < > &（json.Marshal 会改成 <，语义一样但没必要改客户的原文）
func encodeJSON(v any) ([]byte, error) {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(v); err != nil {
		return nil, err
	}
	return bytes.TrimRight(buf.Bytes(), "\n"), nil
}
