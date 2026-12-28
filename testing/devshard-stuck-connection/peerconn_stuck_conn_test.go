//go:build devshard_test

package transport_test

import (
	"bufio"
	"bytes"
	"context"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"sync/atomic"
	"testing"
	"time"

	"github.com/stretchr/testify/require"

	"common/httpguard"
	devtest "devshard/internal/testutil"
	"devshard/signing"
	"devshard/transport"
	"devshard/transport/rpcserver"
)

// Longer than three waits at the 5s backoff ceiling.
const stuckConnRecovery = 17 * time.Second

type stuckConnKey struct{}

// The proxy refuses every request on the first TCP connection and serves the
// others, so only a new connection can make the PeerConn ready.
func TestPeerConn_AttachLeavesAStuckConnection(t *testing.T) {
	for _, tc := range []struct {
		name      string
		sendClose bool
	}{
		{name: "proxy keeps the connection open"},
		{name: "proxy closes the connection", sendClose: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			httpguard.SetAllowPrivate(true)
			var conns, refused atomic.Int64
			hostAddr, host := stuckConnHost(t)
			srv := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Context().Value(stuckConnKey{}).(int64) != 1 {
					host.ServeHTTP(w, r)
					return
				}
				refused.Add(1)
				_, _ = io.Copy(io.Discard, r.Body)
				if tc.sendClose {
					w.Header().Set("Connection", "close")
				}
				w.WriteHeader(499)
			}))
			srv.Config.ConnContext = func(ctx context.Context, _ net.Conn) context.Context {
				return context.WithValue(ctx, stuckConnKey{}, conns.Add(1))
			}
			srv.Start()
			t.Cleanup(srv.Close)

			requireAttached(t, srv.URL, hostAddr, &conns, &refused)
		})
	}
}

// A relay holds the body of the first request longer than read_body_idle of the
// real Caddy, as a network loss does. The PeerConn must become ready after it.
func TestPeerConn_AttachAfterANetworkStallBehindCaddy(t *testing.T) {
	caddy, listen := os.Getenv("STUCK_CONN_CADDY"), os.Getenv("STUCK_CONN_LISTEN")
	if caddy == "" || listen == "" {
		t.Skip("needs STUCK_CONN_CADDY and STUCK_CONN_LISTEN")
	}
	httpguard.SetAllowPrivate(true)
	hostAddr, host := stuckConnHost(t)
	ln, err := net.Listen("tcp", listen)
	require.NoError(t, err)
	srv := &httptest.Server{Listener: ln, Config: &http.Server{Handler: host}}
	srv.Start()
	t.Cleanup(srv.Close)
	require.Eventually(t, func() bool {
		resp, err := http.Get("http://" + caddy)
		if err != nil {
			return false
		}
		return resp.Body.Close() == nil
	}, 30*time.Second, 100*time.Millisecond, "Caddy does not answer")

	var conns, none atomic.Int64
	relay, err := net.Listen("tcp", "127.0.0.1:0")
	require.NoError(t, err)
	t.Cleanup(func() { _ = relay.Close() })
	go func() {
		for {
			c, err := relay.Accept()
			if err != nil {
				return
			}
			go relayWithStall(c, caddy, &conns, 2500*time.Millisecond)
		}
	}()
	requireAttached(t, "http://"+relay.Addr().String(), hostAddr, &conns, &none)
	require.Greater(t, conns.Load(), int64(1), "the session came up on the connection with the held body: Caddy did not time out on it")
}

func stuckConnHost(t *testing.T) (string, http.Handler) {
	t.Helper()
	hostAddr := devtest.MustGenerateKey(t).Address()
	auth := rpcserver.NewPeerAuthHandler(signing.NewSecp256k1Verifier(), hostAddr, rpcserver.PeerAuthConfig{Heartbeat: time.Second})
	t.Cleanup(auth.Close)
	mux := rpcserver.NewMux(auth, rpcserver.NewSessionHandler(nil))
	return hostAddr, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mux.ServeHTTP(w, r.WithContext(rpcserver.WithEscrowID(r.Context(), "escrow-1")))
	})
}

func requireAttached(t *testing.T, url, hostAddr string, conns, refused *atomic.Int64) {
	t.Helper()
	pc := transport.NewPeerConn(transport.PeerConnConfig{
		BaseURL: url, HostAddress: hostAddr, Signer: devtest.MustGenerateKey(t),
		DirectMux: true, DoorEscrowID: "escrow-1", WatchStale: time.Minute,
	})
	t.Cleanup(pc.Close)
	start := time.Now()
	pc.Start()
	for !pc.Ready() && time.Since(start) < stuckConnRecovery {
		time.Sleep(10 * time.Millisecond)
	}
	t.Logf("ready=%v after %s, TCP connections opened=%d, attaches refused=%d",
		pc.Ready(), time.Since(start).Round(100*time.Millisecond), conns.Load(), refused.Load())
	require.True(t, pc.Ready(), "the peer still has no session: every attach went to the connection that refuses them")
}

// relayWithStall counts the connections that carried a request to target and
// holds the body of the first request.
func relayWithStall(client net.Conn, target string, conns *atomic.Int64, d time.Duration) {
	defer client.Close()
	up, err := net.Dial("tcp", target)
	if err != nil {
		return
	}
	defer up.Close()
	go func() {
		_, _ = io.Copy(client, up)
		_ = client.Close()
	}()
	in := bufio.NewReader(client)
	var head []byte
	for !bytes.HasSuffix(head, []byte("\r\n\r\n")) {
		line, err := in.ReadBytes('\n')
		if err != nil {
			return
		}
		head = append(head, line...)
	}
	if _, err := up.Write(head); err != nil {
		return
	}
	if conns.Add(1) == 1 {
		time.Sleep(d)
	}
	_, _ = io.Copy(up, in)
}
