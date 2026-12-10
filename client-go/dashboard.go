package main

import (
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/mike10010100/foliocast/client-go/internal/otasig"
)

var (
	certCacheMu sync.Mutex
	certCache   = make(map[string]ed25519.PublicKey)

	lastUntrustedLogMu sync.Mutex
	lastUntrustedLog   time.Time

	ownExeSHAMu   sync.Mutex
	ownExeSHAVals string

	otaBackoffMu sync.Mutex
	otaBackoffs  = make(map[string]*otaBackoffEntry)

	otaHTTPClient = &http.Client{
		Timeout: 180 * time.Second,
		Transport: &http.Transport{
			DialContext:           (&net.Dialer{Timeout: 5 * time.Second, KeepAlive: 15 * time.Second}).DialContext,
			ResponseHeaderTimeout: 30 * time.Second,
			IdleConnTimeout:       25 * time.Second,
			MaxIdleConns:          2,
		},
		CheckRedirect: func(req *http.Request, via []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}
)

type otaBackoffEntry struct {
	nextAttempt time.Time
	delay       time.Duration
}

func isOTABackoff(sha string) bool {
	otaBackoffMu.Lock()
	defer otaBackoffMu.Unlock()
	entry, ok := otaBackoffs[sha]
	if !ok {
		return false
	}
	return wallNowFn().Before(entry.nextAttempt.Round(0))
}

func clearOTABackoffs() {
	otaBackoffMu.Lock()
	otaBackoffs = make(map[string]*otaBackoffEntry)
	otaBackoffMu.Unlock()
}

func recordOTAFailure(sha string) {
	if sha == "" {
		return
	}
	otaBackoffMu.Lock()
	defer otaBackoffMu.Unlock()
	now := wallNowFn()
	entry, ok := otaBackoffs[sha]
	if !ok {
		delay := 5 * time.Minute
		otaBackoffs[sha] = &otaBackoffEntry{
			nextAttempt: now.Add(delay),
			delay:       delay,
		}
	} else {
		newDelay := entry.delay * 4
		if newDelay > 6*time.Hour {
			newDelay = 6 * time.Hour
		}
		entry.delay = newDelay
		entry.nextAttempt = now.Add(newDelay)
	}
}

func getOwnExeSHA() string {
	ownExeSHAMu.Lock()
	defer ownExeSHAMu.Unlock()
	if ownExeSHAVals != "" {
		return ownExeSHAVals
	}
	data, err := osReadFile("/proc/self/exe")
	if err != nil {
		if exePath, err := osExecutable(); err == nil {
			data, _ = osReadFile(exePath)
		}
	}
	if len(data) > 0 {
		ownExeSHAVals = otasig.SHA256Hex(data)
	}
	return ownExeSHAVals
}

func (tc *TrackerClient) logUntrustedResponse(err error) {
	lastUntrustedLogMu.Lock()
	defer lastUntrustedLogMu.Unlock()
	now := wallNowFn()
	if now.Sub(lastUntrustedLog.Round(0)) >= time.Minute {
		lastUntrustedLog = now
		tc.logRemote(fmt.Sprintf("WARNING: Untrusted response from %s: %v", tc.getServerURL(), err))
	}
}

// verifyResponseAuth authenticates a FolioCast v2 response strictly under foliocast-resp-v2.
func verifyResponseAuth(releasePub ed25519.PublicKey, nonce, path string, resp *http.Response, bodyBytes []byte) error {
	certHdr := resp.Header.Get(otasig.CertHeader)
	if certHdr == "" {
		return errors.New("missing X-FolioCast-Cert header")
	}
	certCacheMu.Lock()
	serverPub, cached := certCache[certHdr]
	certCacheMu.Unlock()
	if !cached {
		var err error
		serverPub, err = otasig.VerifyCertHeader(releasePub, certHdr)
		if err != nil {
			return fmt.Errorf("invalid cert: %w", err)
		}
		certCacheMu.Lock()
		certCache[certHdr] = serverPub
		certCacheMu.Unlock()
	}

	authHdr := resp.Header.Get(otasig.AuthHeader)
	if authHdr == "" {
		return errors.New("missing X-FolioCast-Auth header")
	}
	bodySHA := otasig.SHA256Hex(bodyBytes)
	return otasig.VerifyResponse(serverPub, nonce, path, resp.StatusCode, bodySHA, resp.Header, authHdr)
}

var (
	minPollIntervalSec = 30
	maxPollIntervalSec = 7200
	fullRefreshEvery   = 6
)

func (tc *TrackerClient) shouldFullRefresh(resolvedView, presentation string) bool {
	tc.mu.Lock()
	defer tc.mu.Unlock()
	if tc.forceFullRefresh || tc.rendersSinceFull >= fullRefreshEvery {
		return true
	}
	if resolvedView != "" && resolvedView != tc.lastDrawnView {
		return true
	}
	if presentation != "" && presentation != tc.lastDrawnPresent {
		return true
	}
	return false
}

func parsePollInterval(s string) int {
	if s == "" {
		return 0
	}
	v, err := strconv.Atoi(s)
	if err != nil || v <= 0 {
		return 0
	}
	if v < minPollIntervalSec {
		return minPollIntervalSec
	}
	if v > maxPollIntervalSec {
		return maxPollIntervalSec
	}
	return v
}

func stripModeFlags(origArgs []string) []string {
	if len(origArgs) == 0 {
		return nil
	}
	out := make([]string, 0, len(origArgs))
	out = append(out, origArgs[0])
	for i := 1; i < len(origArgs); i++ {
		switch strings.ToLower(strings.TrimSpace(origArgs[i])) {
		case "-resident", "--resident", "-oneshot", "--oneshot", "-sleep", "--sleep", "-suspend", "--suspend", "-sleep-suspend", "--sleep-suspend":
			continue
		default:
			out = append(out, origArgs[i])
		}
	}
	return out
}

func buildReexecArgs(origArgs []string, server, view string, manualViewActive bool) []string {
	var kept []string
	skipNext := false
	for i := 1; i < len(origArgs); i++ {
		if skipNext {
			skipNext = false
			continue
		}
		arg := origArgs[i]
		if arg == "-server" || arg == "--server" {
			skipNext = true
			continue
		}
		if strings.HasPrefix(arg, "-server=") || strings.HasPrefix(arg, "--server=") {
			continue
		}
		if arg == "-view" || arg == "--view" {
			skipNext = true
			continue
		}
		if strings.HasPrefix(arg, "-view=") || strings.HasPrefix(arg, "--view=") {
			continue
		}
		kept = append(kept, arg)
	}

	result := []string{BinaryPath, "-server", server}
	if view == "auto" || manualViewActive {
		result = append(result, "-view", view)
	}
	result = append(result, kept...)
	return result
}

func writeAtomicBackup(dst string, data []byte) {
	tmpBackup := dst + ".tmp"
	if err := osWriteFile(tmpBackup, data, 0755); err != nil {
		return
	}
	_ = osRename(tmpBackup, dst)
}

func updateBackup(src string) {
	data, err := osReadFile(src)
	if err != nil {
		return
	}
	writeAtomicBackup(BackupPath, data)
}

func (tc *TrackerClient) fetchOTAEndpoint(ctx context.Context, path string) (*http.Response, error) {
	req, err := http.NewRequestWithContext(ctx, "GET", tc.getServerURL()+path, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("X-FolioCast-Client-ID", tc.getClientID())
	req.Header.Set("X-FolioCast-Client-Version", Version)
	if fw := GetFirmwareVersion(); fw != "" {
		req.Header.Set("X-FolioCast-Firmware", fw)
	}
	return otaHTTPClient.Do(req)
}

// maybeUpdateBinary downloads and installs a verified foliocast-arm release binary.
func (tc *TrackerClient) maybeUpdateBinary(ctx context.Context, serverVer, serverSHA string) bool {
	if OTAPublicKey == "" {
		return false
	}
	releasePub, err := otasig.ParsePublicKey(OTAPublicKey)
	if err != nil || serverSHA == "" {
		return false
	}
	if serverVer != "" && !otasig.IsNewer(serverVer, Version) {
		return false
	}
	ownSHA := getOwnExeSHA()
	if ownSHA != "" && serverSHA == ownSHA {
		return false
	}
	if isOTABackoff(serverSHA) {
		return false
	}

	server := tc.getServerURL()

	resp, err := tc.fetchOTAEndpoint(ctx, "/foliocast-arm.manifest")
	if err != nil {
		recordOTAFailure(serverSHA)
		return false
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		recordOTAFailure(serverSHA)
		return false
	}
	manifestBytes, err := io.ReadAll(io.LimitReader(resp.Body, otasig.MaxManifestSize+1))
	if err != nil || int64(len(manifestBytes)) > otasig.MaxManifestSize {
		recordOTAFailure(serverSHA)
		return false
	}
	manifest, err := otasig.VerifyManifest(releasePub, manifestBytes)
	if err != nil {
		tc.logRemote(fmt.Sprintf("OTA manifest verification failed: %v", err))
		recordOTAFailure(serverSHA)
		return false
	}

	if !otasig.IsNewer(manifest.Version, Version) {
		tc.logRemote(fmt.Sprintf("OTA manifest version %s not newer than %s", manifest.Version, Version))
		recordOTAFailure(serverSHA)
		return false
	}
	if ownSHA != "" && VerifySHA256(manifest.SHA256, ownSHA) {
		recordOTAFailure(serverSHA)
		return false
	}
	if manifest.Size <= 0 || manifest.Size > otasig.MaxBinarySize {
		recordOTAFailure(serverSHA)
		return false
	}

	tc.logRemote(fmt.Sprintf("Downloading verified update v%s (size: %d)...", manifest.Version, manifest.Size))
	binResp, err := tc.fetchOTAEndpoint(ctx, "/foliocast-arm")
	if err != nil {
		recordOTAFailure(serverSHA)
		return false
	}
	defer binResp.Body.Close()
	if binResp.StatusCode != http.StatusOK {
		recordOTAFailure(serverSHA)
		return false
	}

	_ = ensurePrivateDir()
	tmpFile, err := osCreateTemp(PrivateDir, "foliocast-ota-*.tmp")
	if err != nil {
		recordOTAFailure(serverSHA)
		return false
	}
	tmpPath := tmpFile.Name()
	defer func() {
		if tmpFile != nil {
			tmpFile.Close()
			_ = osRemove(tmpPath)
		}
	}()

	hasher := sha256.New()
	written, err := io.Copy(io.MultiWriter(tmpFile, hasher), io.LimitReader(binResp.Body, manifest.Size+1))
	if err != nil || written != manifest.Size {
		tc.logRemote(fmt.Sprintf("OTA download size mismatch: wrote %d, want %d (err: %v)", written, manifest.Size, err))
		recordOTAFailure(serverSHA)
		return false
	}
	actualSHA := hex.EncodeToString(hasher.Sum(nil))
	if !VerifySHA256(manifest.SHA256, actualSHA) {
		tc.logRemote(fmt.Sprintf("OTA download checksum mismatch: %s != %s", actualSHA, manifest.SHA256))
		recordOTAFailure(serverSHA)
		return false
	}
	if err := tmpFile.Sync(); err != nil {
		recordOTAFailure(serverSHA)
		return false
	}
	if err := tmpFile.Close(); err != nil {
		recordOTAFailure(serverSHA)
		return false
	}
	tmpFile = nil

	if err := osChmod(tmpPath, 0755); err != nil {
		_ = osRemove(tmpPath)
		recordOTAFailure(serverSHA)
		return false
	}
	if err := osRename(tmpPath, BinaryPath); err != nil {
		_ = osRemove(tmpPath)
		recordOTAFailure(serverSHA)
		return false
	}

	updateBackup(BinaryPath)

	rebuiltArgs := buildReexecArgs(os.Args, server, tc.getViewMode(), tc.isManualViewActive())
	tc.logRemote(fmt.Sprintf("OTA update successful! Hot-reloading into v%s via syscall.Exec...", manifest.Version))
	tc.flushLogs(ctx)
	tc.stopPowerListener()
	if err := sysExec(BinaryPath, rebuiltArgs, os.Environ()); err != nil {
		tc.logRemote(fmt.Sprintf("syscall.Exec failed: %v", err))
		recordOTAFailure(serverSHA)
		return false
	}
	return true
}

// fetchAndDrawDashboard fetches the dashboard PNG, verifies FolioCast v2 auth,
// applies lighting/policy/control headers, and pushes to e-ink.
func (tc *TrackerClient) fetchAndDrawDashboard(ctx context.Context, exitCancel context.CancelFunc) int {
	batt := GetBatteryInfo()
	chargeVal := 0
	if batt.IsCharging {
		chargeVal = 1
	}

	viewMode := tc.getViewMode()
	server := tc.getServerURL()
	panel := tc.getPanelSize()
	url := fmt.Sprintf("%s/dashboard.png?kindle=pw5&w=%d&h=%d&batt=%d&charging=%d&view=%s&t=%d",
		server, panel.LandscapeW, panel.LandscapeH, batt.Level, chargeVal, viewMode, time.Now().Unix())
	if tc.isInteracting() {
		url += "&present=interactive"
	}

	req, err := http.NewRequestWithContext(ctx, "GET", url, nil)
	if err != nil {
		tc.handleNetworkError(ctx)
		return 0
	}

	nonce, err := otasig.NewNonce()
	if err != nil {
		tc.handleNetworkError(ctx)
		return 0
	}
	req.Header.Set(otasig.NonceHeader, nonce)
	req.Header.Set("X-FolioCast-Client-ID", tc.getClientID())
	req.Header.Set("X-FolioCast-Client-Version", Version)
	if fw := GetFirmwareVersion(); fw != "" {
		req.Header.Set("X-FolioCast-Firmware", fw)
	}
	req.Header.Set("X-FolioCast-Battery", strconv.Itoa(batt.Level))
	req.Header.Set("X-FolioCast-Charging", strconv.Itoa(chargeVal))
	req.Header.Set("X-FolioCast-View", viewMode)
	req.Header.Set("X-FolioCast-Mode", currentModeName())

	tc.mu.Lock()
	etag := tc.lastETag
	tc.mu.Unlock()
	if etag != "" {
		req.Header.Set("If-None-Match", etag)
	}

	resp, err := tc.client.Do(req)
	if err != nil {
		tc.handleNetworkError(ctx)
		return 0
	}
	defer resp.Body.Close()

	bodyBytes, err := io.ReadAll(io.LimitReader(resp.Body, 4<<20+1))
	if err != nil || len(bodyBytes) > 4<<20 {
		tc.handleNetworkError(ctx)
		return 0
	}

	if OTAPublicKey != "" {
		releasePub, err := otasig.ParsePublicKey(OTAPublicKey)
		if err != nil {
			tc.logRemote(fmt.Sprintf("Invalid OTAPublicKey: %v", err))
			tc.recordPollFailure(ctx)
			return 0
		}
		if errAuth := verifyResponseAuth(releasePub, nonce, "/dashboard.png", resp, bodyBytes); errAuth != nil {
			tc.logUntrustedResponse(errAuth)
			tc.recordPollFailure(ctx)
			return 0
		}
	}

	serverVer := resp.Header.Get("X-FolioCast-Version")
	serverSHA := resp.Header.Get("X-FolioCast-SHA256")

	if resp.StatusCode == 205 {
		tc.recordPollSuccess()
		tc.logRemote("Server sent HTTP 205 Stop signal. Exiting cleanly...")
		exitCancel()
		return 0
	}

	if resp.StatusCode == http.StatusNotModified {
		tc.recordPollSuccess()
		pollSec := parsePollInterval(resp.Header.Get("X-FolioCast-Poll-Interval"))
		tc.applyResponsePolicy(resp.Header.Get(PolicyHeader), pollSec)
		tc.processControlHeaders(ctx, resp.Header)
		if tc.maybeUpdateBinary(ctx, serverVer, serverSHA) {
			return 0
		}
		return pollSec
	}

	if resp.StatusCode != http.StatusOK {
		tc.recordPollFailure(ctx)
		return 0
	}

	tc.recordPollSuccess()

	serverPollSec := parsePollInterval(resp.Header.Get("X-FolioCast-Poll-Interval"))
	tc.applyResponsePolicy(resp.Header.Get(PolicyHeader), serverPollSec)

	if resView := resp.Header.Get("X-FolioCast-Resolved-View"); resView != "" {
		tc.mu.Lock()
		tc.lastRenderedView = resView
		tc.mu.Unlock()
	}

	tc.processControlHeaders(ctx, resp.Header)

	_ = ensurePrivateDir()
	tmpImg, err := osCreateTemp(PrivateDir, "dash-*.png")
	if err != nil {
		return serverPollSec
	}
	tmpImgPath := tmpImg.Name()
	if _, err := tmpImg.Write(bodyBytes); err != nil {
		tmpImg.Close()
		_ = osRemove(tmpImgPath)
		return serverPollSec
	}
	_ = tmpImg.Close()
	if err := osRename(tmpImgPath, ImagePath); err != nil {
		_ = osRemove(tmpImgPath)
		return serverPollSec
	}

	resView := resp.Header.Get("X-FolioCast-Resolved-View")
	if resView == "" {
		resView = viewMode
	}
	pres := tc.getPresentation()
	fullFlash := tc.shouldFullRefresh(resView, pres)
	eipsArgs := []string{"-g", ImagePath}
	if fullFlash {
		eipsArgs = []string{"-f", "-g", ImagePath}
	}
	cmd := execCommand("eips", eipsArgs...)
	cmd.Stdout = io.Discard
	cmd.Stderr = io.Discard
	if err := cmd.Run(); err == nil {
		tc.mu.Lock()
		if newTag := resp.Header.Get("ETag"); newTag != "" {
			tc.lastETag = newTag
		}
		tc.lastDrawnView = resView
		tc.lastDrawnPresent = pres
		if fullFlash {
			tc.forceFullRefresh = false
			tc.rendersSinceFull = 0
		} else {
			tc.rendersSinceFull++
		}
		tc.mu.Unlock()
	}

	if tc.maybeUpdateBinary(ctx, serverVer, serverSHA) {
		return 0
	}
	return serverPollSec
}

func (tc *TrackerClient) processControlHeaders(ctx context.Context, header http.Header) {
	tc.setPresentation(header.Get("X-FolioCast-Presentation"))

	// Diagnostics & quarantined hardware probes
	if diag := header.Get("X-FolioCast-Diag"); diag != "" {
		if strings.HasPrefix(diag, "probe:") {
			probeName := strings.TrimPrefix(diag, "probe:")
			result, known := runProbe(ctx, probeName)
			tc.waitForNetwork(ctx)
			tc.logRemote(fmt.Sprintf("Diagnostic probe %q ->\n%s", probeName, result))
			if !known {
				tc.logRemote(fmt.Sprintf("Unknown diagnostic probe %q ignored.", probeName))
			}
		} else {
			tc.postDiagnostics(ctx, diag == "full")
		}
	}

	// Lifecycle device action
	if action := header.Get("X-FolioCast-Action"); action != "" {
		result, known := tc.runLifecycleAction(ctx, action)
		tc.waitForNetwork(ctx)
		tc.logRemote(fmt.Sprintf("Device action %q ->\n%s", action, result))
		if !known {
			tc.logRemote(fmt.Sprintf("Unknown device action %q ignored.", action))
		}
	}

	// Mode switch request
	if want := strings.ToLower(strings.TrimSpace(header.Get("X-FolioCast-Mode"))); want != "" && want != currentModeName() {
		if flags := modeFlags(want); flags != nil {
			tc.logRemote(fmt.Sprintf("Server requested run mode %q; relaunching.", want))
			tc.flushLogs(ctx)
			if want == "oneshot" && (currentRunMode == ModeSleep || currentRunMode == ModeSleepSuspend) {
				tc.cleanup()
			}
			rebuiltArgs := buildReexecArgs(stripModeFlags(os.Args), tc.getServerURL(), tc.getViewMode(), tc.isManualViewActive())
			rebuiltArgs = append(rebuiltArgs, flags...)
			tc.stopPowerListener()
			if err := sysExec(BinaryPath, rebuiltArgs, os.Environ()); err != nil {
				tc.logRemote(fmt.Sprintf("Mode relaunch exec FAILED (%v); staying in %q.", err, currentModeName()))
			}
		}
	}

	// Schedule auto-lighting control
	if !tc.overlayNow().LightingHeld() {
		brightStr := header.Get("X-FolioCast-Brightness")
		warmStr := header.Get("X-FolioCast-Warmth")
		if brightStr != "" || warmStr != "" {
			tc.mu.Lock()
			unchanged := tc.lightingKnown && brightStr == tc.lastBrightness && warmStr == tc.lastWarmth
			tc.mu.Unlock()
			if !unchanged {
				currB := lipcGet("com.lab126.powerd", "flIntensity")
				currW := lipcGet("com.lab126.powerd", "schedAmberLevel")

				if brightVal, err := strconv.Atoi(brightStr); err == nil && brightVal >= 0 && brightVal <= 24 && brightStr != currB {
					lipcSet("com.lab126.powerd", "flIntensity", brightStr)
					tc.logRemote(fmt.Sprintf("Schedule lighting applied: brightness %s -> %s", currB, brightStr))
				}
				if warmVal, err := strconv.Atoi(warmStr); err == nil && warmVal >= 0 && warmVal <= 24 && warmStr != currW {
					lipcSet("com.lab126.powerd", "schedAmberLevel", warmStr)
					tc.logRemote(fmt.Sprintf("Schedule lighting applied: warmth %s -> %s", currW, warmStr))
				}
				tc.mu.Lock()
				tc.lightingKnown = true
				tc.lastBrightness = brightStr
				tc.lastWarmth = warmStr
				tc.mu.Unlock()
			}
		}
	}
}

// runPollLoop drives the fetch/OTA cycle until ctx is cancelled.
func (tc *TrackerClient) runPollLoop(ctx context.Context, cancel context.CancelFunc, interval time.Duration) {
	timer := time.NewTimer(tc.nextPollDelay(time.Now(), interval))
	defer timer.Stop()

	reschedule := func(serverPollSec int) {
		if !timer.Stop() {
			select {
			case <-timer.C:
			default:
			}
		}
		timer.Reset(tc.nextPollDelay(time.Now(), tc.getNextPollInterval(serverPollSec)))
	}

	for {
		select {
		case <-ctx.Done():
			tc.cleanup()
			return

		case <-tc.refreshCh:
			serverPollSec := tc.fetchAndDrawDashboard(ctx, cancel)
			reschedule(serverPollSec)

		case <-timer.C:
			serverPollSec := tc.fetchAndDrawDashboard(ctx, cancel)
			reschedule(serverPollSec)
		}
	}
}
