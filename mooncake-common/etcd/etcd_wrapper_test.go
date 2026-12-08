package main

import (
	"testing"
	"time"
)

func TestStoreIdleKeepaliveConfig(t *testing.T) {
	cfg := newStoreClientConfig([]string{"127.0.0.1:2379"})
	if cfg.PermitWithoutStream {
		t.Fatal("idle clients must not send keepalive PINGs without an active stream")
	}
	if cfg.DialKeepAliveTime != 10*time.Second || cfg.DialKeepAliveTimeout != 3*time.Second {
		t.Fatal("active-stream keepalive settings changed")
	}
}
