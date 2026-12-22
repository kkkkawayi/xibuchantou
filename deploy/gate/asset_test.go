package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"reflect"
	"strings"
	"testing"
)

func TestAssetRefs(t *testing.T) {
	body := []byte(`{"model":"m","metadata":{"content":[{"type":"image_url","image_url":{"url":"asset://asset-1-abc"}},{"image_url":{"url":"asset://asset-2"}},{"url":"asset://asset-1-abc"}]}}`)
	if got := assetRefs(body); !reflect.DeepEqual(got, []string{"asset-1-abc", "asset-2"}) {
		t.Fatalf("got %v", got)
	}
	if got := assetRefs([]byte(`{"model":"m","prompt":"no assets"}`)); got != nil {
		t.Fatalf("got %v", got)
	}
}

func TestAssetOwned(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		ids := strings.Split(r.URL.Query().Get("ids"), ",")
		var miss []string
		for _, id := range ids {
			if !(r.URL.Query().Get("uid") == "14" && strings.HasPrefix(id, "mine")) {
				miss = append(miss, id)
			}
		}
		json.NewEncoder(w).Encode(map[string]any{"ok": len(miss) == 0, "missing": miss})
	}))
	defer srv.Close()
	ctx := context.Background()
	if all, _, q := assetOwned(ctx, srv.URL, 14, []string{"mine-1", "mine-2"}); !all || !q {
		t.Fatal("own assets should pass")
	}
	if all, miss, q := assetOwned(ctx, srv.URL, 14, []string{"mine-1", "other"}); all || miss != "other" || !q {
		t.Fatalf("other asset should fail, miss=%q", miss)
	}
	if _, _, q := assetOwned(ctx, "http://127.0.0.1:1/x", 14, []string{"a"}); q {
		t.Fatal("unreachable monitor must report query failure")
	}
}
