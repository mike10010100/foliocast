package main

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"strings"
)

func (tc *TrackerClient) logRemote(msg string) {
	select {
	case tc.logCh <- msg:
	default:
	}
}

func (tc *TrackerClient) startLogSender(ctx context.Context) {
	tc.logStarted.Do(func() {
		tc.wg.Add(1)
		go func() {
			defer tc.wg.Done()
			for {
				select {
				case <-ctx.Done():
					return
				case msg := <-tc.logCh:
					tc.postLog(ctx, msg)
				}
			}
		}()
	})
}

func (tc *TrackerClient) postLog(ctx context.Context, msg string) {
	tc.postText(ctx, "/log", msg)
}

const maxDiagReportBytes = 56000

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
	go func() {
		defer tc.wg.Done()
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
		tc.postPayload(ctx, "/diag", "application/json", payload)
	}()
}

func (tc *TrackerClient) postText(ctx context.Context, path, msg string) {
	tc.postPayload(ctx, path, "text/plain", []byte(msg))
}

func (tc *TrackerClient) postPayload(ctx context.Context, path, contentType string, body []byte) {
	server := tc.getServerURL()
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, server+path, bytes.NewReader(body))
	if err != nil {
		return
	}
	req.Header.Set("Content-Type", contentType)
	req.Header.Set("X-FolioCast-Client-ID", tc.getClientID())
	req.Header.Set("X-FolioCast-Client-Version", Version)
	if fw := GetFirmwareVersion(); fw != "" {
		req.Header.Set("X-FolioCast-Firmware", fw)
	}
	req.Header.Set("X-FolioCast-Mode", strings.TrimSpace(currentModeName()))
	resp, err := tc.client.Do(req)
	if err == nil {
		resp.Body.Close()
	}
}

func (tc *TrackerClient) handleNetworkError(ctx context.Context) {
	tc.recordPollFailure(ctx)
}
