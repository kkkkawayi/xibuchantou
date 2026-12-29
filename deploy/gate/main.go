// gate：按余额限制并发的闸门，放在 Caddy 和 new-api 之间，只处理带 API Key 的模型调用。
//
// 要解决的问题：new-api 的预扣只按"输入"估算，输出要等请求结束才结算。余额很少的账户可以同时发起
// 很多"短输入、长输出"的请求，等结算时余额才变负（并发透支）。
//
// 规则（站长 2026-10-11 定）：每个在途请求按"该模型一次请求的平均花费"占一份额度，
// 同一把 Key 的在途占用合计不能超过它所属账户的余额：
//
//	已在途的占用 + 本次请求的占用 > 余额  →  拒绝（HTTP 429）
//
// 例外：没有在途请求时总是放行第一笔（余额够不够由 new-api 自己判断），避免余额很少的用户一笔都发不出去。
//
// 余额和归属怎么来：用一个只读数据库账号（gate_ro，只能读 tokens 的 key/user_id/group 和 users 的 id/quota/group）
// 按 Key 查出所属账户和余额，结果缓存几秒。在途占用按"账户"累计，所以同一个人建多把 Key 也共用一个上限。
// 闸门不持有管理员凭据，也不能写库。数据库查不通时放行并记日志，交给 new-api 自己判断。
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"log"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgxpool"
)

// userState 是一个账户的在途占用。
type userState struct {
	mu       sync.Mutex
	inflight int
	reserved float64 // 在途请求的预估占用
	lastUsed time.Time

	// 余额是每 3 秒才从库里刷新一次，而结算要等请求结束才落库。
	// 如果不补这一项，余额很低时可以在同一个刷新窗口里连续放行多笔
	// （红队 RT-01 复测：余额 4000、单笔 3000，连放 3 笔打成 -5000）。
	// spent 记"上次读库之后已经放出去的花费预估"，用低估的有效余额做判断。
	spent          float64
	balanceFetched time.Time
}

// keyInfo 是按 Key 缓存的查询结果。
type keyInfo struct {
	userID  int64
	balance float64 // 额度单位
	group   string  // 这把 Key 实际用的分组（令牌选了分组用令牌的，否则用户的），代理价用（见 agent.go）
	// 令牌开了「模型限制」时的可用模型（nil = 没开）：换成的代理价名不在里面就不换，否则宿主回 403
	limits    map[string]bool
	found     bool
	fetchedAt time.Time
}

type gate struct {
	upstream     *url.URL
	proxy        *httputil.ReverseProxy
	db           *pgxpool.Pool
	ttl          time.Duration
	maxPerUser   int
	quotaPerUnit float64
	estMu        sync.RWMutex
	estimates    map[string]float64
	videoCfg     map[string]videoModel // 视频参数规则（estimates.json 的 video_params，见 videoparams.go）
	agent        *agentTable           // 代理价模型表（estimates.json 的 agent，见 agent.go）
	aliases      *aliasTable           // 官方模型名 → 站内模型名（见 modelalias.go）
	klingMeta    sync.Map              // 本站任务 ID → 可灵 4.x 原生创建的时长/分辨率/外部号（见 kling4.go）
	estDefault   float64
	estFile      string
	estMod       time.Time
	keys         sync.Map // key -> keyInfo
	users        sync.Map // userID -> *userState
	lastDBErrLog time.Time
	// 数据库查不通时进入降级：同一把 Key 只允许 1 个在途请求。
	// 之前这里是"查不通就全放行"，等于并发透支防护静默失效（红队 RT-02 实测透支到 -17000）。
	degraded sync.Map // key -> *int32（在途计数）
	dbDown   atomic.Bool
	// 素材归属检查（见 asset.go）：monitor 的内部接口
	assetCheckURL string
	// 素材签名 URL（多上游 key 时把 asset:// 换成 URL，见 asset.go）
	assetURLsURL string
	// 任务 ID 对账（见 taskid.go）：monitor 内部接口前缀
	taskBaseURL string
	// 图片结果暂存 / 取回（见 imgres.go）：monitor 的内部接口、/files/ 存储、缓冲并发闸门
	imageResultURL string
	imgBlob        blobStore
	imgSem         chan struct{}
	// 只读账号还没授权读分组列（新版闸门先于数据库授权上线）时退回老查询，不至于整个闸门降级
	noGroupCol atomic.Bool
}

// topLevelModel 流式解析 JSON，返回顶层 "model" 的字符串值，以及已经从 body 读走的全部字节（调用方要接回去）。
func topLevelModel(body io.Reader, limit int64) (string, []byte) {
	var buf bytes.Buffer
	dec := json.NewDecoder(io.TeeReader(io.LimitReader(body, limit), &buf))
	tok, err := dec.Token()
	if d, ok := tok.(json.Delim); err != nil || !ok || d != '{' {
		return "", buf.Bytes()
	}
	depth, expectKey, key := 1, true, ""
	for {
		tok, err := dec.Token()
		if err != nil {
			return "", buf.Bytes()
		}
		d, isDelim := tok.(json.Delim)
		if depth == 1 {
			if expectKey {
				if isDelim { // 顶层对象结束
					return "", buf.Bytes()
				}
				key, _ = tok.(string)
				expectKey = false
				continue
			}
			if isDelim && (d == '{' || d == '[') {
				depth++
				continue
			}
			if v, ok := tok.(string); ok && key == "model" {
				return v, buf.Bytes()
			}
			expectKey = true
			continue
		}
		if isDelim {
			if d == '{' || d == '[' {
				depth++
			} else {
				depth--
				if depth == 1 {
					expectKey = true
				}
			}
		}
	}
}

func env(name, def string) string {
	if v := os.Getenv(name); v != "" {
		return v
	}
	return def
}

// apiKey 取出请求携带的 API Key（new-api 认的几种写法）。
func apiKey(r *http.Request) string {
	if h := r.Header.Get("Authorization"); h != "" {
		h = strings.TrimSpace(h)
		if len(h) > 7 && strings.EqualFold(h[:7], "bearer ") {
			return strings.TrimSpace(h[7:])
		}
		return h
	}
	for _, name := range []string{"x-api-key", "x-goog-api-key", "mj-api-secret"} {
		if h := r.Header.Get(name); h != "" {
			return strings.TrimSpace(h)
		}
	}
	return r.URL.Query().Get("key")
}

func (g *gate) loadEstimates() {
	st, err := os.Stat(g.estFile)
	if err != nil {
		return
	}
	g.estMu.RLock()
	same := st.ModTime().Equal(g.estMod)
	g.estMu.RUnlock()
	if same {
		return
	}
	raw, err := os.ReadFile(g.estFile)
	if err != nil {
		return
	}
	var cfg struct {
		Default     float64               `json:"default"`
		Models      map[string]float64    `json:"models"`
		VideoParams map[string]videoModel `json:"video_params"`
		Agent       *agentConfig          `json:"agent"`
	}
	if err := json.Unmarshal(raw, &cfg); err != nil || cfg.Default <= 0 {
		log.Printf("estimates file invalid, keeping previous table: %v", err)
		return
	}
	g.estMu.Lock()
	g.estimates, g.estDefault, g.estMod, g.videoCfg = cfg.Models, cfg.Default, st.ModTime(), cfg.VideoParams
	g.agent = newAgentTable(cfg.Agent)
	g.estMu.Unlock()
	nAgent := 0
	if cfg.Agent != nil {
		nAgent = len(cfg.Agent.Models)
	}
	log.Printf("loaded estimates: %d models, default %.4f, video params %d, agent models %d", len(cfg.Models), cfg.Default, len(cfg.VideoParams), nAgent)
}

// videoModel：estimates.json 登记的视频参数规则优先，没登记的用内置的运营商 dx 规则。
func (g *gate) videoModel(model string) (videoModel, bool) {
	g.estMu.RLock()
	v, ok := g.videoCfg[model]
	g.estMu.RUnlock()
	if ok {
		if v.Draft == nil { // estimates.json 没写样片规则（旧版 sync 不写这个键）时沿用内置表
			if b, has := builtinVideoLookup(model); has {
				v.Draft = b.Draft
			}
		}
		return v, true
	}
	return builtinVideoLookup(model)
}

func (g *gate) estimate(model string) float64 {
	g.estMu.RLock()
	defer g.estMu.RUnlock()
	if v, ok := g.estimates[model]; ok && v > 0 {
		return v
	}
	return g.estDefault
}

// lookup 按 Key 查所属账户和余额（带缓存）。ok=false 表示查不到或查询失败，调用方应放行。
func (g *gate) lookup(ctx context.Context, key string) (keyInfo, bool) {
	key = strings.TrimPrefix(key, "sk-")
	if v, hit := g.keys.Load(key); hit {
		if info := v.(keyInfo); time.Since(info.fetchedAt) < g.ttl {
			return info, info.found
		}
	}
	ctx, cancel := context.WithTimeout(ctx, 2*time.Second)
	defer cancel()
	info := keyInfo{fetchedAt: time.Now()}
	var quota int64
	var err error
	if !g.noGroupCol.Load() {
		var ug, tg, lim string
		var limOn bool
		err = g.db.QueryRow(ctx,
			`SELECT u.id, u.quota, coalesce(u."group", ''), coalesce(t."group", ''), coalesce(t.model_limits_enabled, false), coalesce(t.model_limits, '')
			 FROM tokens t JOIN users u ON u.id = t.user_id WHERE t.key = $1 AND t.deleted_at IS NULL`,
			key).Scan(&info.userID, &quota, &ug, &tg, &limOn, &lim)
		info.group = usingGroup(ug, tg)
		if limOn {
			info.limits = parseLimits(lim)
		}
		var pgErr *pgconn.PgError
		if err != nil && errors.As(err, &pgErr) && pgErr.Code == "42501" {
			// gate_ro 还没授权读 group / model_limits 列（db-init.sh 新加的授权没跑）：退回只查余额，代理价暂时不生效；
			// janitor 每 5 分钟重试一次（补了授权不用重启），/gate/readyz 里 agent_pricing=false
			g.noGroupCol.Store(true)
			log.Printf("gate_ro cannot read users/tokens group columns, agent pricing disabled until granted: %v", err)
		}
	}
	if g.noGroupCol.Load() {
		err = g.db.QueryRow(ctx,
			`SELECT u.id, u.quota FROM tokens t JOIN users u ON u.id = t.user_id WHERE t.key = $1 AND t.deleted_at IS NULL`,
			key).Scan(&info.userID, &quota)
	}
	if errors.Is(err, pgx.ErrNoRows) {
		g.keys.Store(key, info) // 不存在的 Key 也缓存一下，避免被拿来刷数据库
		return info, false
	}
	if err != nil { // 数据库故障：不缓存，降级处理（见 ServeHTTP），限频记日志
		g.dbDown.Store(true)
		if time.Since(g.lastDBErrLog) > 30*time.Second {
			g.lastDBErrLog = time.Now()
			log.Printf("balance lookup failed, DEGRADED (1 inflight per key): %v", err)
		}
		return info, false
	}
	g.dbDown.Store(false)
	info.found = true
	info.balance = float64(quota) / g.quotaPerUnit
	g.keys.Store(key, info)
	return info, true
}

func (g *gate) user(id int64) *userState {
	if v, ok := g.users.Load(id); ok {
		return v.(*userState)
	}
	v, _ := g.users.LoadOrStore(id, &userState{})
	return v.(*userState)
}

// acquireDegraded / releaseDegraded 是账务库不可用时的兜底：同一把 Key 只放一个请求。
func (g *gate) acquireDegraded(key string) bool {
	c, _ := g.degraded.LoadOrStore(key, new(int32))
	n := atomic.AddInt32(c.(*int32), 1)
	if n > 1 {
		atomic.AddInt32(c.(*int32), -1)
		return false
	}
	return true
}

func (g *gate) releaseDegraded(key string) {
	if c, ok := g.degraded.Load(key); ok {
		atomic.AddInt32(c.(*int32), -1)
	}
}

func reject(w http.ResponseWriter, r *http.Request, msg string) {
	if r != nil && isVideoPath(r.URL.Path) { // 视频接口统一错误结构（见 apierror.go）
		writeAPIError(w, r, http.StatusTooManyRequests, "concurrency_limited_by_balance", "", msg, nil)
		return
	}
	if arkNativeKind(r) != "" { // 官方原生路径（见 arknative.go）
		w.Header().Set("Retry-After", "3")
		writeArkError(w, r, http.StatusTooManyRequests, "concurrency_limited_by_balance", "", msg)
		return
	}
	if klingNativeKind(r) != "" {
		w.Header().Set("Retry-After", "3")
		writeKlingError(w, r, http.StatusTooManyRequests, "rate_limit_exceeded", msg)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Retry-After", "3")
	w.WriteHeader(http.StatusTooManyRequests)
	e := map[string]any{
		"type":    "rate_limit_error",
		"code":    "concurrency_limited_by_balance",
		"message": msg,
	}
	if rid := requestID(r); rid != "" {
		e["request_id"] = rid
	}
	json.NewEncoder(w).Encode(map[string]any{"type": "error", "error": e})
}

func (g *gate) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.URL.Path == "/gate/healthz" {
		w.Write([]byte("ok"))
		return
	}
	// readyz 会真的探一下账务库：库不通时闸门仍能转发，但已降级为串行。
	if r.URL.Path == "/gate/readyz" {
		ctx, cancel := context.WithTimeout(r.Context(), 2*time.Second)
		defer cancel()
		if err := g.db.Ping(ctx); err != nil {
			g.dbDown.Store(true)
			w.WriteHeader(http.StatusServiceUnavailable)
			json.NewEncoder(w).Encode(map[string]any{"ready": false, "degraded": true, "error": "账务库不可用"})
			return
		}
		g.dbDown.Store(false)
		json.NewEncoder(w).Encode(map[string]any{"ready": true, "degraded": false, "agent_pricing": !g.noGroupCol.Load()})
		return
	}
	// 客户端自己带的内部标记一律清掉（插件兼容应答转换只认闸门自己写的）
	if r.Header.Get(videoGenPluginHeader) != "" {
		r.Header.Del(videoGenPluginHeader)
	}
	key := apiKey(r)
	// 只管"会花钱的调用"：带 Key 的 POST。查模型列表、查余额这类 GET 直接放行。
	// 用官方任务 ID（cgt-…）查询时，改写成本人名下的本站任务 ID（见 taskid.go）
	g.rewriteCgtQuery(r, key)
	// 可灵 4.x 官方原生任务查询：GET /tasks?task_ids=…（nginx 改写到 /v1/videos/tasks，见 kling4.go）
	if klingNativeKind(r) == "kling4-tasks" {
		g.serveKlingTasks(w, r)
		return
	}
	// 图片结果取回：GET /v1/images/generations/{请求 ID}（见 imgres.go）
	if rid, ok := imageResultRid(r); ok {
		g.serveImageResult(w, r, rid)
		return
	}
	if key == "" || r.Method != http.MethodPost {
		g.proxy.ServeHTTP(w, r)
		return
	}
	// 火山方舟原生 TTS 路径（/api/v3/tts/unidirectional 经 nginx 改写到 /v1/audio/speech）：把方舟请求体转成站内写法（见 ttsark.go）
	if arkNativeKind(r) == "ark-tts" && r.URL.Path == "/v1/audio/speech" {
		if param, emsg := translateArkTTS(r); param != "" || emsg != "" {
			writeArkError(w, r, http.StatusBadRequest, "MissingParameter", param, emsg)
			return
		}
	}
	// 可灵 4.x 官方原生创建路径（/text-to-video/{model} 等经 nginx 改写到 /v1/videos，见 kling4.go）
	if klingNativeKind(r) == "kling4" {
		if r.Method != http.MethodPost {
			writeKlingError(w, r, http.StatusMethodNotAllowed, "method_not_allowed", "创建视频任务请用 POST")
			return
		}
		if st, code, emsg := g.prepareKling4Create(r); st != 0 {
			writeKlingError(w, r, st, code, emsg)
			return
		}
	}
	// 视频请求：先检查请求体里 asset:// 素材是不是本人的（见 asset.go）。
	// 火山原生提交（POST /api/v3/contents/generations/tasks）也走这里：4K 请求可能被转接到另一个
	// 上游 key，素材按 key 隔离，必须先把 asset:// 换成签名 URL 才能跨 key 使用。
	estMin := 0.0 // 样片转成片按样片时长 × 1080p 估的占用（见 draft.go），比模型通用预估大时用它
	if strings.HasPrefix(r.URL.Path, "/v1/video") ||
		(r.Method == http.MethodPost && r.URL.Path == "/api/v3/contents/generations/tasks") {
		ok, release, est := g.checkAssets(w, r, key)
		if !ok {
			return
		}
		defer release()
		estMin = est
	}
	// 找出请求体**顶层**的 model 字段（嵌套对象里的同名字段不算，防止用假字段压低占用），
	// 然后把读过的部分接回去。最多扫描 256KB，扫不到就按最高档占用算。
	rest := r.Body
	model, scanned, mStart, mEnd := topLevelModelSpan(rest, 256<<10)
	setBody(r, scanned, rest, 0)
	// 官方原生调用：官方 model id（如 doubao-seed-2-1-pro-260915）换成站内模型名（见 modelalias.go）
	if canon := g.canonicalModel(model); canon != "" && canon != model && mStart >= 0 && isJSONRequest(r) {
		if nb, ok := replaceSpan(scanned, mStart, mEnd, canon); ok {
			delta := len(nb) - len(scanned)
			setBody(r, nb, rest, delta)
			scanned = nb
			mEnd += delta
			log.Printf("model alias %s→%s", model, canon)
			model = canon
		}
	}
	est := g.estimate(model)
	if estMin > est {
		est = estMin
	}

	info, ok := g.lookup(r.Context(), key)
	if !ok {
		if g.dbDown.Load() {
			// 降级：余额未知时不能放行任意并发，否则一次 DB 抖动就能把额度打穿。
			// 退回"每把 Key 串行"，吞吐受影响但账不会烂。Key 不存在时 new-api 自己会拒。
			if !g.acquireDegraded(key) {
				reject(w, r, "服务正在降级运行（账务库暂不可用），同一密钥同时只允许一个请求，请稍后重试。")
				return
			}
			defer g.releaseDegraded(key)
		}
		g.proxy.ServeHTTP(w, r)
		return
	}
	st := g.user(info.userID)
	st.mu.Lock()
	st.lastUsed = time.Now()
	// 拿到更新鲜的余额就重置累计；同一笔余额快照内则一直扣减
	if info.fetchedAt.After(st.balanceFetched) {
		st.balanceFetched = info.fetchedAt
		st.spent = 0
	}
	effBalance := info.balance - st.spent
	// 首笔也检查余额：之前只在 inflight>0 时检查，导致每轮第一笔无条件放行，
	// 小额账户可以在结算前把余额打成负数（红队 RT-01 实测 4000 → -2000）。
	if st.inflight >= g.maxPerUser {
		st.mu.Unlock()
		reject(w, r, "同一账户的并发请求数已达上限（"+strconv.Itoa(g.maxPerUser)+"），请等前面的请求结束。")
		return
	}
	if st.reserved+est > effBalance {
		inflight, reserved := st.inflight, st.reserved
		st.mu.Unlock()
		log.Printf("reject user=%d model=%q inflight=%d reserved=%.4f est=%.4f balance=%.4f effective=%.4f",
			info.userID, model, inflight, reserved, est, info.balance, effBalance)
		reject(w, r, "当前余额不足以支撑更多并发请求：已有 "+strconv.Itoa(inflight)+" 个请求在进行中。请等它们结束，或充值后再试。")
		return
	}
	st.inflight++
	st.reserved += est
	st.mu.Unlock()
	// 代理价：agent 分组的 Key 把模型名换成「名字~agent」（见 agent.go）
	g.rewriteAgent(r, info, model, scanned, rest, mStart, mEnd)
	// /v1/video/generations 直调任务插件模型（万相/HappyWan/HappyHorse/magi-2/Kling 等）：new-api 在这条路径认不到插件，
	// 改走 /v1/videos（响应在 ModifyResponse 里包成上游文档的 video.generation 形态，见 videogen.go）
	if r.Method == http.MethodPost && r.URL.Path == "/v1/video/generations" && model != "" && !g.isType45VideoModel(model) {
		r.URL.Path = "/v1/videos"
		r.URL.RawPath = ""
		r.Header.Set(videoGenPluginHeader, "1")
		log.Printf("video-gen fallback → /v1/videos model=%s", model)
	}
	defer func() {
		st.mu.Lock()
		st.inflight--
		st.reserved -= est
		if st.inflight == 0 {
			st.reserved = 0 // 清掉浮点累计误差
		}
		st.spent += est // 这笔已经花出去了，等下次读库前都算占用
		st.mu.Unlock()
	}()
	g.proxy.ServeHTTP(w, r)
}

func (g *gate) janitor() {
	n := 0
	for range time.Tick(time.Minute) {
		g.loadEstimates()
		if n++; n%5 == 0 && g.noGroupCol.Load() {
			g.noGroupCol.Store(false) // 重试读分组列（可能已经补了授权）
		}
		cutoff := time.Now().Add(-10 * time.Minute)
		g.users.Range(func(k, v any) bool {
			st := v.(*userState)
			st.mu.Lock()
			idle := st.inflight == 0 && st.lastUsed.Before(cutoff)
			st.mu.Unlock()
			if idle {
				g.users.Delete(k)
			}
			return true
		})
		g.keys.Range(func(k, v any) bool {
			if v.(keyInfo).fetchedAt.Before(cutoff) {
				g.keys.Delete(k)
			}
			return true
		})
	}
}

func main() {
	target, err := url.Parse(env("GATE_UPSTREAM", "http://new-api:3000"))
	if err != nil {
		log.Fatal(err)
	}
	ttl, _ := time.ParseDuration(env("GATE_BALANCE_TTL", "3s"))
	maxPerUser, _ := strconv.Atoi(env("GATE_MAX_INFLIGHT_PER_USER", "200"))
	qpu, _ := strconv.ParseFloat(env("GATE_QUOTA_PER_UNIT", "500000"), 64)
	cfg, err := pgxpool.ParseConfig(os.Getenv("GATE_DB_DSN"))
	if err != nil {
		log.Fatalf("GATE_DB_DSN invalid: %v", err)
	}
	cfg.MaxConns = 4
	db, err := pgxpool.NewWithConfig(context.Background(), cfg) // 连接是惰性的：数据库暂时不可用不影响启动
	if err != nil {
		log.Fatal(err)
	}
	g := &gate{
		upstream:       target,
		db:             db,
		ttl:            ttl,
		maxPerUser:     maxPerUser,
		quotaPerUnit:   qpu,
		estimates:      map[string]float64{},
		estDefault:     0.05,
		estFile:        env("GATE_ESTIMATES_FILE", "/etc/gate/estimates.json"),
		aliases:        newAliasTable(os.Getenv("GATE_MODEL_ALIASES")),
		assetCheckURL:  env("GATE_ASSET_CHECK_URL", "http://monitor:8093/internal/asset-owned"),
		assetURLsURL:   env("GATE_ASSET_URLS_URL", "http://monitor:8093/internal/asset-urls"),
		taskBaseURL:    env("GATE_TASK_ID_URL", "http://monitor:8093/internal"),
		imageResultURL: env("GATE_IMAGE_RESULT_URL", "http://monitor:8093/internal/image-result"),
		imgSem:         make(chan struct{}, 2),
	}
	g.imgBlob = monitorBlobStore(env("GATE_BLOB_URL", "http://monitor:8093/internal/blob"))
	g.proxy = httputil.NewSingleHostReverseProxy(target) // 保留原 Host 头；自动在 X-Forwarded-For 末尾追加对端地址
	g.proxy.FlushInterval = -1                           // 流式输出不缓冲
	g.proxy.ModifyResponse = func(resp *http.Response) error {
		fixVideoError(resp)  // 视频接口错误统一结构（见 apierror.go）
		fixArkError(resp)    // 火山官方原生路径错误改方舟写法（见 arknative.go）
		arkTTSResponse(resp) // 火山原生 TTS：音频二进制包成方舟 NDJSON（见 ttsark.go）
		fixKlingError(resp)  // 可灵 4.x 官方原生路径错误改 {code,message,data:null}（见 kling4.go）
		hideAgentNames(resp) // 模型列表 / 任务应答不露出代理价模型名（见 agent.go）
		if err := g.addUpstreamID(resp); err != nil {
			return err
		}
		g.cacheImageResult(resp)      // 图片结果暂存，供 GET /v1/images/generations/{请求ID} 取回（见 imgres.go）
		g.kling4CreateResponse(resp)  // 可灵 4.x 官方原生创建：/v1/videos 应答包成 {code:0,data:{id,…}}（见 kling4.go）
		convertVideoGenResponse(resp) // /v1/video/generations 插件模型应答改成 video.generation 形态（见 videogen.go）
		return nil
	}
	g.proxy.ErrorHandler = func(w http.ResponseWriter, r *http.Request, err error) {
		log.Printf("upstream error: %v", err)
		writeAPIError(w, r, http.StatusBadGateway, "bad_gateway", "", "服务暂时不可用，请稍后重试", nil)
	}
	g.loadEstimates()
	go g.janitor()
	// 上游转接（见 upshim.go）：只给 new-api 的渠道用，不经过 nginx；两个变量都设了才开
	if shimAddr, shimUp := env("GATE_SHIM_LISTEN", ""), env("GATE_SHIM_UPSTREAM", ""); shimAddr != "" && shimUp != "" {
		up, err := url.Parse(shimUp)
		if err != nil || up.Scheme == "" || up.Host == "" {
			log.Fatalf("GATE_SHIM_UPSTREAM invalid: %q", shimUp)
		}
		if blob := env("GATE_BLOB_URL", "http://monitor:8093/internal/blob"); blob != "" {
			shimBlobStore = monitorBlobStore(blob)
		}
		// 4K 分流（见 upshim.go）：t 组 key + 模型映射，两个都配了才生效
		if kf := env("GATE_SHIM_4K_KEY_FILE", ""); kf != "" {
			if b, err := os.ReadFile(kf); err != nil {
				log.Printf("upshim: 4k key file %s: %v", kf, err)
			} else {
				shim4KConfigure(string(b), env("GATE_SHIM_4K_MODELS", ""))
			}
		}
		shim := &http.Server{Addr: shimAddr, Handler: newUpShim(up), ReadHeaderTimeout: 30 * time.Second}
		go func() { log.Fatal(shim.ListenAndServe()) }()
		log.Printf("upstream shim listening on %s → %s", shimAddr, up)
	}
	// 灵鲸（tokease）type45 Seedance 渠道转接（见 tokease_shim.go）：渠道 base_url = http://gate:8082；
	// 只拦渠道测试的 /api/v3/chat/completions（用 /v1/models 零成本校验），其余原样转发 tokease.cn
	if tkAddr, tkUp := env("GATE_TOKEASE_SHIM_LISTEN", ""), env("GATE_TOKEASE_SHIM_UPSTREAM", ""); tkAddr != "" && tkUp != "" {
		up, err := url.Parse(tkUp)
		if err != nil || up.Scheme == "" || up.Host == "" {
			log.Fatalf("GATE_TOKEASE_SHIM_UPSTREAM invalid: %q", tkUp)
		}
		tk := &http.Server{Addr: tkAddr, Handler: newTokeaseShim(up), ReadHeaderTimeout: 30 * time.Second}
		go func() { log.Fatal(tk.ListenAndServe()) }()
		log.Printf("tokease shim listening on %s → %s", tkAddr, up)
	}
	addr := env("GATE_LISTEN", ":8080")
	log.Printf("gate listening on %s → %s (balance ttl %s)", addr, target, ttl)
	srv := &http.Server{Addr: addr, Handler: g, ReadHeaderTimeout: 30 * time.Second}
	log.Fatal(srv.ListenAndServe())
}
