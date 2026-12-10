package main

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestClientLog_PostLogAndDiagnosticsHeader(t *testing.T) {
	patchRuntime(t)

	var mu sync.Mutex
	type receivedReq struct {
		path        string
		clientID    string
		clientVer   string
		firmware    string
		mode        string
		contentType string
		body        string
	}
	received := make([]receivedReq, 0)
	reqCh := make(chan struct{}, 10)

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		bodyBytes, _ := io.ReadAll(r.Body)
		mu.Lock()
		received = append(received, receivedReq{
			path:        r.URL.Path,
			clientID:    r.Header.Get("X-FolioCast-Client-ID"),
			clientVer:   r.Header.Get("X-FolioCast-Client-Version"),
			firmware:    r.Header.Get("X-FolioCast-Firmware"),
			mode:        r.Header.Get("X-FolioCast-Mode"),
			contentType: r.Header.Get("Content-Type"),
			body:        string(bodyBytes),
		})
		mu.Unlock()
		reqCh <- struct{}{}
		w.WriteHeader(http.StatusOK)
	}))
	defer srv.Close()

	tc := NewTrackerClient(srv.URL, "auto")
	tc.setClientID("device-test-log-client-id")

	// 1. Test postLog
	tc.postLog(context.Background(), "test diagnostic message")
	select {
	case <-reqCh:
	case <-time.After(2 * time.Second):
		t.Fatal("timed out waiting for postLog request")
	}

	mu.Lock()
	r0 := received[0]
	mu.Unlock()
	if r0.path != "/log" || r0.clientID != "device-test-log-client-id" || r0.clientVer != Version || r0.mode == "" || r0.contentType != "text/plain" || r0.body != "test diagnostic message" {
		t.Fatalf("unexpected /log request: %+v", r0)
	}

	// 2. Test postDiagnostics (passive)
	tc.postDiagnostics(context.Background(), false)
	tc.Wait()
	select {
	case <-reqCh:
	case <-time.After(2 * time.Second):
		t.Fatal("timed out waiting for postDiagnostics(false)")
	}

	mu.Lock()
	r1 := received[1]
	mu.Unlock()
	if r1.path != "/diag" || r1.contentType != "application/json" {
		t.Fatalf("unexpected /diag passive request: path=%q ct=%q", r1.path, r1.contentType)
	}
	var env1 DiagnosticsEnvelope
	if err := json.Unmarshal([]byte(r1.body), &env1); err != nil {
		t.Fatalf("failed to parse structured diagnostics JSON: %v", err)
	}
	if !strings.Contains(env1.Report, "=== DIAGNOSTICS") {
		t.Errorf("expected diagnostics header in report, got %q", env1.Report)
	}

	// 3. Test postDiagnostics (active=true)
	tc.postDiagnostics(context.Background(), true)
	tc.Wait()
	select {
	case <-reqCh:
	case <-time.After(2 * time.Second):
		t.Fatal("timed out waiting for postDiagnostics(true)")
	}

	mu.Lock()
	r2 := received[2]
	mu.Unlock()
	var env2 DiagnosticsEnvelope
	if err := json.Unmarshal([]byte(r2.body), &env2); err != nil {
		t.Fatalf("failed to parse active diagnostics JSON: %v", err)
	}
	if !strings.Contains(env2.Report, "=== ACTIVE PROBE") {
		t.Errorf("expected active probe in report, got %q", env2.Report)
	}
}

func TestClientLog_LogRemoteAndSender(t *testing.T) {
	patchRuntime(t)

	msgCh := make(chan string, 10)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		msgCh <- string(body)
		w.WriteHeader(http.StatusOK)
	}))
	defer srv.Close()

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	tc := NewTrackerClient(srv.URL, "auto")
	tc.startLogSender(ctx)
	tc.logRemote("hello log sender")

	select {
	case msg := <-msgCh:
		if msg != "hello log sender" {
			t.Errorf("got %q, want 'hello log sender'", msg)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("timed out waiting for message through log sender")
	}

	cancel()
	tc.Wait()
}

func TestClientLog_QueueFullDrop(t *testing.T) {
	patchRuntime(t)
	tc := NewTrackerClient("http://127.0.0.1:8000", "auto")
	for i := 0; i < cap(tc.logCh); i++ {
		tc.logRemote("fill")
	}
	tc.logRemote("overflow message")
	if len(tc.logCh) != cap(tc.logCh) {
		t.Errorf("channel len = %d, want cap %d", len(tc.logCh), cap(tc.logCh))
	}
}

func TestClientLog_PostTextErrors(t *testing.T) {
	patchRuntime(t)
	tcBad := NewTrackerClient("http://[invalid-url", "auto")
	tcBad.postText(context.Background(), "/bad", "msg")
	tcUnreachable := NewTrackerClient("http://127.0.0.1:1", "auto")
	tcUnreachable.postText(context.Background(), "/unreachable", "msg")

	tcPoll := NewTrackerClient("http://127.0.0.1:8000", "auto")
	tcPoll.handleNetworkError(context.Background())
	if tcPoll.consecutiveFailures != 1 {
		t.Errorf("expected consecutiveFailures=1, got %d", tcPoll.consecutiveFailures)
	}
}

func TestClientLog_PostDiagnosticsTruncation(t *testing.T) {
	patchRuntime(t)
	huge := strings.Repeat("X", maxDiagReportBytes+5000)
	osReadFile = func(path string) ([]byte, error) {
		return []byte(huge), nil
	}

	bodyCh := make(chan string, 1)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/diag" {
			b, _ := io.ReadAll(r.Body)
			bodyCh <- string(b)
		}
		w.WriteHeader(http.StatusOK)
	}))
	defer srv.Close()

	tc := NewTrackerClient(srv.URL, "auto")
	tc.postDiagnostics(context.Background(), true)
	tc.Wait()

	select {
	case got := <-bodyCh:
		var env DiagnosticsEnvelope
		if err := json.Unmarshal([]byte(got), &env); err != nil {
			t.Fatalf("expected valid JSON envelope: %v", err)
		}
		if !strings.HasSuffix(env.Report, "\n...[truncated]") {
			t.Errorf("expected truncated suffix on report, len=%d", len(env.Report))
		}
		if len(got) > 65536 {
			t.Errorf("diagnostic payload len=%d exceeds server 64 KiB cap", len(got))
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for truncated /diag post")
	}
}

func TestClientLog_FlushLogsAndJSONEscapingSizeCap(t *testing.T) {
	patchRuntime(t)

	var mu sync.Mutex
	var logs []string
	var diagBody string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		b, _ := io.ReadAll(r.Body)
		mu.Lock()
		switch r.URL.Path {
		case "/log":
			for _, ln := range strings.Split(string(b), "\n") {
				if ln != "" {
					logs = append(logs, ln)
				}
			}
		case "/diag":
			diagBody = string(b)
		}
		mu.Unlock()
		w.WriteHeader(http.StatusOK)
	}))
	defer srv.Close()

	// 1. flushLogs delivers queued messages synchronously before return
	ctx, cancel := context.WithCancel(context.Background())
	tc := NewTrackerClient(srv.URL, "auto")
	tc.startLogSender(ctx)
	tc.logRemote("pre-suspend-1")
	tc.logRemote("pre-suspend-2")
	tc.flushLogs(ctx)
	mu.Lock()
	if len(logs) != 2 || logs[0] != "pre-suspend-1" || logs[1] != "pre-suspend-2" {
		t.Errorf("flushLogs delivered %v, want [pre-suspend-1 pre-suspend-2]", logs)
	}
	mu.Unlock()
	cancel()
	tc.Wait()

	// 2. HTML-escaped characters (<>&") that expand 6x in JSON still stay <= 64 KiB
	osReadFile = func(path string) ([]byte, error) {
		return []byte(strings.Repeat(`<>&"`, 8000)), nil
	}
	tc2 := NewTrackerClient(srv.URL, "auto")
	tc2.postDiagnostics(context.Background(), true)
	tc2.waitPendingDiagnostics(context.Background())
	tc2.Wait()
	mu.Lock()
	defer mu.Unlock()
	if len(diagBody) == 0 || len(diagBody) > 65536 {
		t.Fatalf("diag payload size = %d, want 1..65536", len(diagBody))
	}
}

func TestClientLog_RetryBufferDeliversAfterOutage(t *testing.T) {
	patchRuntime(t)

	var mu sync.Mutex
	failServer := true
	var delivered []string
	var okPosts int
	var failAttempts int

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		b, _ := io.ReadAll(r.Body)
		mu.Lock()
		defer mu.Unlock()
		if failServer {
			failAttempts++
			w.WriteHeader(http.StatusServiceUnavailable)
			return
		}
		okPosts++
		for _, ln := range strings.Split(string(b), "\n") {
			if ln != "" {
				delivered = append(delivered, ln)
			}
		}
		w.WriteHeader(http.StatusOK)
	}))
	defer srv.Close()

	ctx, cancel := context.WithCancel(context.Background())
	tc := NewTrackerClient(srv.URL, "auto")
	tc.startLogSender(ctx)

	// Queue logs while the server is unavailable; flushLogs should stop on
	// the first failure and retain every entry in order.
	tc.logRemote("offline-1")
	tc.logRemote("offline-2")
	tc.flushLogs(ctx)

	mu.Lock()
	gotDelivered := len(delivered)
	gotFailAttempts := failAttempts
	mu.Unlock()
	if gotDelivered != 0 {
		t.Fatalf("expected 0 delivered logs while server returns 503, got %d", gotDelivered)
	}
	if gotFailAttempts == 0 {
		t.Fatal("expected at least one send attempt while offline")
	}

	// Restore connectivity: the next log + flushLogs must batch and deliver
	// offline-1, offline-2, and online-3 in strict FIFO order.
	mu.Lock()
	failServer = false
	mu.Unlock()

	tc.logRemote("online-3")
	tc.flushLogs(ctx)

	mu.Lock()
	got := append([]string(nil), delivered...)
	posts := okPosts
	mu.Unlock()
	want := []string{"offline-1", "offline-2", "online-3"}
	if len(got) != len(want) || got[0] != want[0] || got[1] != want[1] || got[2] != want[2] {
		t.Fatalf("delivered = %v, want %v", got, want)
	}
	if posts != 1 {
		t.Errorf("expected 3 buffered logs to batch into 1 HTTP POST, got %d", posts)
	}

	// Verify flushLogBuf splits oversized batches exceeding maxLogBatchSize.
	big := strings.Repeat("Z", maxLogBatchSize-10)
	if rem := tc.flushLogBuf(ctx, []string{big, big}); len(rem) != 0 {
		t.Errorf("expected oversized batch to flush in 2 chunks, rem=%d", len(rem))
	}

	cancel()
	tc.Wait()

	// Verify appendLogRetry drops oldest entries once maxBufferedLogs is exceeded.
	var buf []string
	for i := 0; i < maxBufferedLogs+5; i++ {
		buf = appendLogRetry(buf, "m"+string(rune('A'+i%26)))
	}
	if len(buf) != maxBufferedLogs {
		t.Fatalf("appendLogRetry len = %d, want %d", len(buf), maxBufferedLogs)
	}
}
