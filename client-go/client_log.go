package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"strings"
	"time"
)

var logFlushTimeout = 1500 * time.Millisecond

const (
	maxBufferedLogs = 32
	maxLogBatchSize = 48 * 1024
)

func appendLogRetry(buf []string, msg string) []string {
	if len(buf) >= maxBufferedLogs {
		copy(buf, buf[len(buf)-maxBufferedLogs+1:])
		buf = buf[:maxBufferedLogs-1]
	}
	return append(buf, msg)
}

func (tc *TrackerClient) logRemote(msg string) {
	select {
	case tc.logCh <- msg:
	default:
	}
}

func (tc *TrackerClient) collectQueuedLogs(buf []string) []string {
	for {
		select {
		case msg := <-tc.logCh:
			buf = appendLogRetry(buf, msg)
		default:
			return buf
		}
	}
}

// flushLogBuf delivers buffered log messages in FIFO order, batching consecutive
// lines into a single newline-delimited POST /log (up to maxLogBatchSize) to
// minimize radio TX bursts. On the first failed send it stops immediately and
// returns the remaining unsent slice so ordering is preserved without burning
// timeouts across every queued entry.
func (tc *TrackerClient) flushLogBuf(ctx context.Context, buf []string) []string {
	for len(buf) > 0 {
		end := 1
		size := len(buf[0])
		for end < len(buf) && size+1+len(buf[end]) <= maxLogBatchSize {
			size += 1 + len(buf[end])
			end++
		}
		if !tc.postLog(ctx, strings.Join(buf[:end], "\n")) {
			return buf
		}
		buf = buf[end:]
	}
	return nil
}

func (tc *TrackerClient) startLogSender(ctx context.Context) {
	tc.logStarted.Do(func() {
		tc.logRunning.Store(true)
		tc.wg.Add(1)
		go func() {
			defer tc.wg.Done()
			defer tc.logRunning.Store(false)
			var retryBuf []string
			for {
				select {
				case <-ctx.Done():
					flushCtx, cancel := context.WithTimeout(context.Background(), logFlushTimeout)
					retryBuf = tc.collectQueuedLogs(retryBuf)
					tc.flushLogBuf(flushCtx, retryBuf)
					cancel()
					return
				case done := <-tc.logFlushCh:
					retryBuf = tc.collectQueuedLogs(retryBuf)
					retryBuf = tc.flushLogBuf(ctx, retryBuf)
					close(done)
				case msg := <-tc.logCh:
					retryBuf = appendLogRetry(retryBuf, msg)
					retryBuf = tc.flushLogBuf(ctx, retryBuf)
				}
			}
		}()
	})
}

// flushLogs blocks until all queued remote log entries have been sent by
// startLogSender (bounded by logFlushTimeout), preventing logs queued right
// before suspend or syscall.Exec from being dropped or delayed.
func (tc *TrackerClient) flushLogs(ctx context.Context) {
	if !tc.logRunning.Load() {
		return
	}
	done := make(chan struct{})
	timer := time.NewTimer(logFlushTimeout)
	defer timer.Stop()
	select {
	case tc.logFlushCh <- done:
	case <-ctx.Done():
		return
	case <-timer.C:
		return
	}
	select {
	case <-done:
	case <-ctx.Done():
	case <-timer.C:
	}
}

// waitPendingDiagnostics waits for any in-flight diagnostics upload (notably
// active RTC probes) to finish before suspending or dropping Wi-Fi.
func (tc *TrackerClient) waitPendingDiagnostics(ctx context.Context) bool {
	done := make(chan struct{})
	go func() {
		tc.diagWg.Wait()
		close(done)
	}()
	select {
	case <-done:
		return true
	case <-ctx.Done():
		return false
	}
}

func (tc *TrackerClient) postLog(ctx context.Context, msg string) bool {
	return tc.postText(ctx, "/log", msg)
}

const (
	maxDiagReportBytes  = 56000
	maxDiagPayloadBytes = 64000
)

// DiagnosticsEnvelope is the structured JSON payload uploaded to POST /diag.
type DiagnosticsEnvelope struct {
	ClientVersion   string `json:"client_version"`
	FirmwareVersion string `json:"firmware_version"`
	Mode            string `json:"mode"`
	Battery         int    `json:"battery"`
	Charging        bool   `json:"charging"`
	PanelWidth      int    `json:"panel_width"`
	PanelHeight     int    `json:"panel_height"`
	Report          string `json:"report"`
}

// postDiagnostics gathers device diagnostics synchronously and uploads structured
// JSON asynchronously under tc.wg using a cancellable context.
func (tc *TrackerClient) postDiagnostics(ctx context.Context, active bool) {
	report := GatherDiagnostics().Format()
	batt := GetBatteryInfo()
	panel := tc.getPanelSize()
	fw := GetFirmwareVersion()
	mode := currentModeName()

	tc.wg.Add(1)
	tc.diagWg.Add(1)
	go func() {
		defer tc.wg.Done()
		defer tc.diagWg.Done()
		if active {
			report += "\n\n" + RunActiveProbe().Format()
		}
		if len(report) > maxDiagReportBytes {
			report = report[:maxDiagReportBytes] + "\n...[truncated]"
		}
		env := DiagnosticsEnvelope{
			ClientVersion:   Version,
			FirmwareVersion: fw,
			Mode:            mode,
			Battery:         batt.Level,
			Charging:        batt.IsCharging,
			PanelWidth:      panel.LandscapeW,
			PanelHeight:     panel.LandscapeH,
			Report:          report,
		}
		payload, err := json.Marshal(env)
		if err != nil {
			tc.postText(ctx, "/diag", report)
			return
		}
		// JSON escaping of <, >, &, ", \n can expand the envelope past the
		// server's 64 KiB /diag body cap; trim proportionally if needed.
		const truncSuffix = "\n...[truncated]"
		for len(payload) > maxDiagPayloadBytes && len(env.Report) > len(truncSuffix)+64 {
			excess := len(payload) - maxDiagPayloadBytes
			cut := len(env.Report) - excess - 256
			if cut < 64 {
				cut = 64
			}
			env.Report = env.Report[:cut] + truncSuffix
			payload, err = json.Marshal(env)
			if err != nil {
				return
			}
		}
		tc.postPayload(ctx, "/diag", "application/json", payload)
	}()
}

func (tc *TrackerClient) postText(ctx context.Context, path, msg string) bool {
	return tc.postPayload(ctx, path, "text/plain", []byte(msg))
}

func (tc *TrackerClient) postPayload(ctx context.Context, path, contentType string, body []byte) bool {
	server := tc.getServerURL()
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, server+path, bytes.NewReader(body))
	if err != nil {
		return false
	}
	req.Header.Set("Content-Type", contentType)
	req.Header.Set("X-FolioCast-Client-ID", tc.getClientID())
	req.Header.Set("X-FolioCast-Client-Version", Version)
	if fw := GetFirmwareVersion(); fw != "" {
		req.Header.Set("X-FolioCast-Firmware", fw)
	}
	req.Header.Set("X-FolioCast-Mode", strings.TrimSpace(currentModeName()))
	resp, err := tc.client.Do(req)
	if err != nil {
		return false
	}
	_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 4096))
	resp.Body.Close()
	return resp.StatusCode < http.StatusInternalServerError
}

func (tc *TrackerClient) handleNetworkError(ctx context.Context) {
	tc.recordPollFailure(ctx)
}
