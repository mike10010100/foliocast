package main

import (
	"context"
	"fmt"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

// Version is injected at build time via -ldflags "-X main.Version=$(cat VERSION)".
var Version = "0.0.0"

// OTAPublicKey is the Ed25519 release public key (base64) injected at build time.
var OTAPublicKey = ""

const (
	BinaryPath = "/tmp/foliocast-arm"
	BackupPath = "/mnt/us/documents/foliocast_backup"
	PrivateDir = "/tmp/foliocast"
	ImagePath  = "/tmp/foliocast/dashboard.png"
)

// ensurePrivateDir creates /tmp/foliocast with 0700 permissions and verifies
// that it is a real directory owned by current uid (not a pre-planted symlink).
func ensurePrivateDir() error {
	info, err := osLstat(PrivateDir)
	if err == nil {
		if info.Mode()&os.ModeSymlink != 0 || !info.IsDir() {
			_ = osRemoveAll(PrivateDir)
		} else if stat, ok := info.Sys().(*syscall.Stat_t); ok {
			if int(stat.Uid) != osGetuid() {
				_ = osRemoveAll(PrivateDir)
			}
		}
	}
	if err := osMkdirAll(PrivateDir, 0700); err != nil {
		return err
	}
	_ = osChmod(PrivateDir, 0700)
	return nil
}

// TrackerClient coordinates e-ink display updates, power states, inputs, and server communication.
type TrackerClient struct {
	client         *http.Client
	refreshCh      chan struct{}
	touchCh        chan struct{}
	powerWakeCh    chan struct{}
	logCh          chan string
	logFlushCh     chan chan struct{}
	logRunning     atomic.Bool
	logStarted     sync.Once
	panelOnce      sync.Once
	panelSize      PanelSize
	exitOnPowerKey bool
	wg             sync.WaitGroup
	diagWg         sync.WaitGroup

	mu                  sync.Mutex
	clientID            string
	overlay             Overlay
	policy              Policy
	lastPollSec         int
	serverURL           string
	lastETag            string
	consecutiveFailures int
	lastDiscoveryTime   time.Time
	discoveryBackoff    time.Duration
	lastRenderedView    string
	presentation        string
	lightingKnown       bool
	lastBrightness      string
	lastWarmth          string
	forceFullRefresh    bool
	rendersSinceFull    int
	lastDrawnView       string
	lastDrawnPresent    string
	savedGovernors      map[string]string
	offlinedCPUs        []string
	disabledBluetooth   bool
	powerListenerCancel context.CancelFunc
}

// NewTrackerClient constructs an initialized TrackerClient with default channels and timeouts.
func NewTrackerClient(server string, initialView string) *TrackerClient {
	policy := defaultPolicy()
	var overlay Overlay
	if initialView != "" && initialView != "auto" {
		overlay = Overlay{}.Transition(InteractionEvent{Kind: EvViewTap, View: initialView}, wallNowFn(), policy)
		overlay.FastUntil = time.Time{}
	}
	transport := &http.Transport{
		DialContext:           (&net.Dialer{Timeout: 5 * time.Second, KeepAlive: 15 * time.Second}).DialContext,
		ResponseHeaderTimeout: 10 * time.Second,
		IdleConnTimeout:       25 * time.Second,
		MaxIdleConns:          4,
		MaxIdleConnsPerHost:   2,
	}
	return &TrackerClient{
		clientID:  GetClientID(),
		serverURL: server,
		overlay:   overlay,
		policy:    policy,
		client: &http.Client{
			Timeout:   15 * time.Second,
			Transport: transport,
			CheckRedirect: func(req *http.Request, via []*http.Request) error {
				return http.ErrUseLastResponse
			},
		},
		refreshCh:        make(chan struct{}, 1),
		touchCh:          make(chan struct{}, 1),
		powerWakeCh:      make(chan struct{}, 1),
		logCh:            make(chan string, 64),
		logFlushCh:       make(chan chan struct{}, 1),
		exitOnPowerKey:   true,
		presentation:     "interactive",
		discoveryBackoff: time.Minute,
		forceFullRefresh: true,
	}
}

func (tc *TrackerClient) invalidateLightingCache() {
	tc.mu.Lock()
	tc.lightingKnown = false
	tc.mu.Unlock()
}

func (tc *TrackerClient) requestFullRefresh() {
	tc.mu.Lock()
	tc.forceFullRefresh = true
	tc.mu.Unlock()
}

func (tc *TrackerClient) stopPowerListener() {
	tc.mu.Lock()
	fn := tc.powerListenerCancel
	tc.powerListenerCancel = nil
	tc.mu.Unlock()
	if fn != nil {
		fn()
	}
}

func (tc *TrackerClient) closeIdleConnections() {
	if tc.client != nil {
		tc.client.CloseIdleConnections()
	}
}

func (tc *TrackerClient) getViewMode() string {
	if v := tc.overlayNow().View; v != "" {
		return v
	}
	return "auto"
}

func (tc *TrackerClient) cycleViewMode() string {
	current := tc.overlayNow().View
	if current == "" {
		tc.mu.Lock()
		current = tc.lastRenderedView
		tc.mu.Unlock()
	}

	views := tc.activeButtonViews()
	idx := -1
	for i, v := range views {
		if v == current {
			idx = i
			break
		}
	}
	next := views[(idx+1)%len(views)]
	return tc.setExplicitViewMode(next)
}

func (tc *TrackerClient) setExplicitViewMode(target string) string {
	tc.interact(InteractionEvent{Kind: EvViewTap, View: target})
	return target
}

func (tc *TrackerClient) getServerURL() string {
	tc.mu.Lock()
	defer tc.mu.Unlock()
	return tc.serverURL
}

func (tc *TrackerClient) setServerURL(url string) {
	tc.mu.Lock()
	defer tc.mu.Unlock()
	tc.serverURL = url
}

func (tc *TrackerClient) getClientID() string {
	tc.mu.Lock()
	defer tc.mu.Unlock()
	if tc.clientID == "" {
		tc.clientID = GetClientID()
	}
	return tc.clientID
}

func (tc *TrackerClient) setClientID(id string) {
	tc.mu.Lock()
	defer tc.mu.Unlock()
	tc.clientID = id
}

func (tc *TrackerClient) setPresentation(p string) {
	if p == "" {
		return
	}
	tc.mu.Lock()
	tc.presentation = p
	tc.mu.Unlock()
}

func (tc *TrackerClient) getPresentation() string {
	tc.mu.Lock()
	defer tc.mu.Unlock()
	if tc.presentation == "" {
		return "interactive"
	}
	return tc.presentation
}

var interactionHoldDuration = 90 * time.Second

func (tc *TrackerClient) isInteracting() bool {
	return tc.inSession()
}

func (tc *TrackerClient) setInteracting(v bool) {
	if v {
		tc.interact(InteractionEvent{Kind: EvPowerWake})
	} else {
		tc.interact(InteractionEvent{Kind: EvSessionEnd})
	}
}

func (tc *TrackerClient) interactionAwake(ctx context.Context, cancel context.CancelFunc, d time.Duration) bool {
	prePolicy := tc.currentPolicy()
	prePresentation := tc.getPresentation()
	tc.interact(InteractionEvent{Kind: EvPowerWake})
	defer func() {
		tc.interact(InteractionEvent{Kind: EvSessionEnd})
		tc.restorePostSessionPolicy(prePolicy.Phase, prePolicy.Suspend, prePresentation)
		if !tc.overlayNow().LightingHeld() {
			if currB := lipcGet("com.lab126.powerd", "flIntensity"); currB != "" && currB != "0" {
				lipcSet("com.lab126.powerd", "flIntensity", "0")
				lipcSet("com.lab126.powerd", "schedAmberLevel", "0")
				tc.invalidateLightingCache()
				tc.logRemote(fmt.Sprintf("Interactive session ended: cleared frontlight (was %s).", currB))
			} else if currW := lipcGet("com.lab126.powerd", "schedAmberLevel"); currW != "" && currW != "0" {
				lipcSet("com.lab126.powerd", "schedAmberLevel", "0")
				tc.invalidateLightingCache()
			}
		}
	}()
	lipcSet("com.lab126.powerd", "preventScreenSaver", "1")
	tc.applySessionLighting()

	rendered := false
	for i := 0; i < 5 && !rendered; i++ {
		if !tc.waitForNetwork(ctx) {
			return false
		}
		if tc.fetchAndDrawDashboard(ctx, cancel) > 0 {
			tc.flushLogs(ctx)
			rendered = true
			break
		}
		if ctx.Err() != nil {
			return false
		}
		if !tc.sleepWallClock(ctx, 2*time.Second) {
			return false
		}
	}
	tc.logRemote(fmt.Sprintf("Interactive session: dashboard rendered=%v.", rendered))

	timer := time.NewTimer(d)
	defer timer.Stop()
	reset := func() {
		if !timer.Stop() {
			select {
			case <-timer.C:
			default:
			}
		}
		timer.Reset(d)
	}
	for {
		select {
		case <-ctx.Done():
			return false
		case <-timer.C:
			return true
		case <-tc.powerWakeCh:
			tc.logRemote("Interactive session ended early via power button.")
			return true
		case <-tc.touchCh:
			reset()
		case <-tc.refreshCh:
			tc.fetchAndDrawDashboard(ctx, cancel)
			if ctx.Err() != nil {
				return false
			}
			reset()
		}
	}
}

func (tc *TrackerClient) isManualViewActive() bool {
	return tc.overlayNow().View != ""
}

func (tc *TrackerClient) recordPollSuccess() {
	tc.mu.Lock()
	defer tc.mu.Unlock()
	tc.consecutiveFailures = 0
	tc.discoveryBackoff = time.Minute
}

func (tc *TrackerClient) recordPollFailure(ctx context.Context) {
	tc.mu.Lock()
	tc.consecutiveFailures++
	count := tc.consecutiveFailures
	now := wallNowFn()
	backoff := tc.discoveryBackoff
	if backoff < time.Minute {
		backoff = time.Minute
	}
	shouldRediscover := count >= 3 && now.Sub(tc.lastDiscoveryTime.Round(0)) >= backoff
	if shouldRediscover {
		tc.lastDiscoveryTime = now
		tc.discoveryBackoff = backoff * 2
		if tc.discoveryBackoff > 60*time.Minute {
			tc.discoveryBackoff = 60 * time.Minute
		}
	}
	tc.mu.Unlock()

	if shouldRediscover {
		tc.logRemote(fmt.Sprintf("3+ consecutive poll failures (count=%d). Running LAN rediscovery...", count))
		if discovered, err := autoDiscover(ctx); err == nil && discovered != "" {
			tc.setServerURL(discovered)
			tc.recordPollSuccess()
			_ = SaveServerURL(discovered)
			tc.logRemote(fmt.Sprintf("LAN Auto-discovery adopted verified server: %s", discovered))
		}
	}
}

func (tc *TrackerClient) Wait() {
	tc.wg.Wait()
}

func setupStderr() {
	_ = ensurePrivateDir()
	logPath := filepath.Join(PrivateDir, "client.log")
	flags := os.O_CREATE | os.O_WRONLY | os.O_APPEND
	if info, err := osStat(logPath); err == nil && info.Size() > 256*1024 {
		flags = os.O_CREATE | os.O_WRONLY | os.O_TRUNC
	}
	if f, err := osOpenFile(logPath, flags, 0600); err == nil {
		_ = syscallDup2(int(f.Fd()), int(os.Stderr.Fd()))
	} else if nullFile, err := osOpenFile(os.DevNull, os.O_WRONLY, 0); err == nil {
		_ = syscallDup2(int(nullFile.Fd()), int(os.Stderr.Fd()))
	}
}

func main() {
	setupStderr()
	run(context.Background())
}

func run(parent context.Context) {
	_ = ensurePrivateDir()

	mode := ResolveRunMode(os.Args)
	currentRunMode = mode

	serverURL := GetServerURL()
	initialView := ResolveViewMode(os.Args)
	sigCtx, sigStop := signal.NotifyContext(parent, os.Interrupt, syscall.SIGTERM, syscall.SIGHUP)
	defer sigStop()
	ctx, cancel := context.WithCancel(sigCtx)
	tc := NewTrackerClient(serverURL, initialView)
	defer func() {
		cancel()
		tc.Wait()
	}()

	tc.wg.Add(1)
	go func() {
		defer tc.wg.Done()
		<-ctx.Done()
		if sigCtx.Err() != nil && parent.Err() == nil {
			tc.logRemote("OS signal received. Exiting...")
		}
	}()

	tc.startLogSender(ctx)
	_ = osWriteFile(FallbackConfigFile, []byte(serverURL), 0644)

	launcherPath := resolveLauncherPath(os.Args)
	if err := selfUpdateLauncher(launcherPath); err != nil {
		tc.logRemote(fmt.Sprintf("Launcher self-update warning: %v", err))
	}

	if OTAPublicKey == "" {
		tc.logRemote("WARNING: OTAPublicKey is empty! Response verification and OTA updates are DISABLED.")
	} else {
		tc.logRemote("OTA release verification is ACTIVE.")
	}

	tc.logRemote(fmt.Sprintf("FolioCast v%s starting up (mode: %s, server: %s, view: %s)...", Version, currentModeName(), serverURL, initialView))
	if modes, err := osReadFile("/sys/class/graphics/fb0/modes"); err == nil {
		tc.logRemote("fb0/modes: " + strings.TrimSpace(string(modes)))
	}
	if vsize, err := osReadFile("/sys/class/graphics/fb0/virtual_size"); err == nil {
		tc.logRemote("fb0/virtual_size: " + strings.TrimSpace(string(vsize)))
	}
	p := tc.getPanelSize()
	tc.logRemote(fmt.Sprintf("Detected panel (landscape): %dx%d", p.LandscapeW, p.LandscapeH))

	tc.postDiagnostics(ctx, false)

	if mode == ModeOneshot {
		tc.logRemote("Oneshot mode: rendering once and exiting.")
		tc.fetchAndDrawDashboard(ctx, cancel)
		tc.flushLogs(ctx)
		return
	}

	if mode == ModeSleep || mode == ModeSleepSuspend {
		tc.exitOnPowerKey = false
		tc.startInputListeners(ctx, cancel)
		tc.runSleepLoop(ctx, cancel, mode == ModeSleepSuspend)
		return
	}

	lipcSet("com.lab126.powerd", "preventScreenSaver", "1")

	tc.startInputListeners(ctx, cancel)
	plCtx, plCancel := context.WithCancel(ctx)
	tc.mu.Lock()
	tc.powerListenerCancel = plCancel
	tc.mu.Unlock()
	defer tc.stopPowerListener()
	tc.wg.Add(1)
	go func() {
		defer tc.wg.Done()
		tc.startPowerListener(plCtx, cancel)
	}()

	initialPollSec := tc.fetchAndDrawDashboard(ctx, cancel)
	tc.runPollLoop(ctx, cancel, tc.getNextPollInterval(initialPollSec))
}
