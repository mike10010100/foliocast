package main

import (
	"context"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func TestArmSysfsWake_ClearThenSet(t *testing.T) {
	patchRuntime(t)
	var writes []string
	osWriteFile = func(path string, data []byte, perm os.FileMode) error {
		writes = append(writes, path+"="+string(data))
		return nil
	}
	tc := NewTrackerClient("http://127.0.0.1:8000", "auto")
	if !tc.armSysfsWake(600 * time.Second) {
		t.Fatal("expected armSysfsWake to succeed")
	}
	if len(writes) < 2 || writes[0] != sysfsWakeAlarmPath+"=0" || writes[1] != sysfsWakeAlarmPath+"=+600" {
		t.Errorf("unexpected writes: %v", writes)
	}
}

func TestArmSysfsWake_WriteFailure(t *testing.T) {
	patchRuntime(t)
	osWriteFile = func(path string, data []byte, perm os.FileMode) error {
		if string(data) == "0" {
			return nil
		}
		return os.ErrPermission
	}
	tc := NewTrackerClient("http://127.0.0.1:8000", "auto")
	if tc.armSysfsWake(600 * time.Second) {
		t.Error("expected armSysfsWake to fail when the alarm write fails")
	}
}

func TestSetWireless_TogglesValue(t *testing.T) {
	patchRuntime(t)
	var last string
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		if name == "lipc-set-prop" && len(arg) >= 4 && arg[2] == "wirelessEnable" {
			last = arg[3]
		}
		return exec.CommandContext(ctx, "true")
	}
	tc := NewTrackerClient("http://127.0.0.1:8000", "auto")
	tc.setWireless(false)
	if last != "0" {
		t.Errorf("expected wirelessEnable=0, got %q", last)
	}
	tc.setWireless(true)
	if last != "1" {
		t.Errorf("expected wirelessEnable=1, got %q", last)
	}
}

func TestEnterSuspend_ReportsElapsed(t *testing.T) {
	patchRuntime(t)
	osWriteFile = func(path string, data []byte, perm os.FileMode) error { return nil }
	tc := NewTrackerClient("http://127.0.0.1:8000", "auto")
	if _, err := tc.enterSuspend(); err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
}

func TestSleepModeHoldsScreensaverWhileRendering(t *testing.T) {
	patchRuntime(t)
	png := []byte{0x89, 0x50, 0x4E, 0x47}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/diag" || r.URL.Path == "/log" {
			w.WriteHeader(http.StatusOK)
			return
		}
		w.Header().Set("X-FolioCast-Poll-Interval", "1")
		w.WriteHeader(http.StatusOK)
		w.Write(png)
	}))
	defer srv.Close()
	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 88} }
	osCreate = tempFileCreate(t)
	osReadFile = func(string) ([]byte, error) { return nil, os.ErrNotExist }
	globInputs = func(string) ([]string, error) { return nil, nil }
	osOpen = func(string) (*os.File, error) { return nil, os.ErrNotExist }
	checkNetworkFn = func(context.Context) bool { return true }

	var heldAwake bool
	origCtx := execCommandContext
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		if name == "lipc-set-prop" && len(arg) >= 4 && arg[2] == "preventScreenSaver" && arg[3] == "1" {
			heldAwake = true
		}
		return exec.CommandContext(ctx, "true")
	}
	defer func() { execCommandContext = origCtx }()

	origArgs := os.Args
	os.Args = []string{"/tmp/tracker", "-sleep", "-server", srv.URL}
	defer func() { os.Args = origArgs }()

	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		run(ctx)
		close(done)
	}()
	time.Sleep(150 * time.Millisecond)
	cancel()
	select {
	case <-done:
	case <-time.After(3 * time.Second):
		t.Fatal("sleep run should exit on cancel")
	}
	if !heldAwake {
		t.Error("sleep mode should set preventScreenSaver=1 while rendering")
	}
}

func TestRunSleepLoop_WallClockKeepsRefreshing(t *testing.T) {
	patchRuntime(t)
	png := []byte{0x89, 0x50, 0x4E, 0x47}
	var fetches int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/diag" || r.URL.Path == "/log" {
			w.WriteHeader(http.StatusOK)
			return
		}
		atomic.AddInt32(&fetches, 1)
		w.Header().Set("X-FolioCast-Poll-Interval", "1")
		w.Header().Set("ETag", `"x"`)
		w.WriteHeader(http.StatusOK)
		w.Write(png)
	}))
	defer srv.Close()
	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 88} }
	osCreate = tempFileCreate(t)
	osReadFile = func(string) ([]byte, error) { return nil, os.ErrNotExist }
	checkNetworkFn = func(context.Context) bool { return true }

	orig := execCommand
	execCommand = func(name string, arg ...string) *exec.Cmd { return orig("true") }
	defer func() { execCommand = orig }()

	tc := NewTrackerClient(srv.URL, "auto")
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		tc.runSleepLoop(ctx, cancel, false) // safe mode: wall-clock only
		close(done)
	}()
	deadline := time.Now().Add(3 * time.Second)
	for atomic.LoadInt32(&fetches) < 2 && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	cancel()
	select {
	case <-done:
	case <-time.After(3 * time.Second):
		t.Fatal("runSleepLoop did not exit on cancel")
	}
	if atomic.LoadInt32(&fetches) < 2 {
		t.Errorf("expected at least 2 fetch cycles, got %d", atomic.LoadInt32(&fetches))
	}
}

func TestRunSleepLoop_SuspendArmsWifiAndSleeps(t *testing.T) {
	patchRuntime(t)
	png := []byte{0x89, 0x50, 0x4E, 0x47}
	var fetches int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/diag" || r.URL.Path == "/log" {
			w.WriteHeader(http.StatusOK)
			return
		}
		atomic.AddInt32(&fetches, 1)
		w.Header().Set("X-FolioCast-Poll-Interval", "600") // >= minSuspendInterval
		w.WriteHeader(http.StatusOK)
		w.Write(png)
	}))
	defer srv.Close()
	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 88} }
	osCreate = tempFileCreate(t)
	osReadFile = func(string) ([]byte, error) { return nil, os.ErrNotExist }
	checkNetworkFn = func(context.Context) bool { return true }

	var wifi []string
	var wifiMu sync.Mutex
	var suspendWritten int32
	osWriteFile = func(path string, data []byte, perm os.FileMode) error {
		if path == powerStatePath && string(data) == "mem" {
			atomic.StoreInt32(&suspendWritten, 1)
		}
		return nil
	}
	origCtx := execCommandContext
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		if name == "lipc-set-prop" && len(arg) >= 4 && arg[2] == "wirelessEnable" {
			wifiMu.Lock()
			wifi = append(wifi, arg[3])
			wifiMu.Unlock()
		}
		return exec.CommandContext(ctx, "true")
	}
	defer func() { execCommandContext = origCtx }()

	origSettle := suspendSettleDelay
	suspendSettleDelay = 0
	defer func() { suspendSettleDelay = origSettle }()

	tc := NewTrackerClient(srv.URL, "auto")
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		tc.runSleepLoop(ctx, cancel, true)
		close(done)
	}()
	// Wait for the first suspend, then stop.
	deadline := time.Now().Add(3 * time.Second)
	for atomic.LoadInt32(&suspendWritten) == 0 && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	cancel()
	select {
	case <-done:
	case <-time.After(3 * time.Second):
		t.Fatal("runSleepLoop did not exit on cancel")
	}
	if atomic.LoadInt32(&suspendWritten) == 0 {
		t.Error("expected /sys/power/state to be written with 'mem'")
	}
	// Wi-Fi should have been disabled for the suspend and re-enabled after.
	wifiMu.Lock()
	sawOff, sawOn := false, false
	for _, v := range wifi {
		if v == "0" {
			sawOff = true
		}
		if v == "1" {
			sawOn = true
		}
	}
	wifiMu.Unlock()
	if !sawOff || !sawOn {
		t.Errorf("expected wifi off then on (off=%v on=%v) got %v", sawOff, sawOn, wifi)
	}
}

func TestWaitForNetwork_SucceedsImmediately(t *testing.T) {
	patchRuntime(t)
	checkNetworkFn = func(context.Context) bool { return true }
	tc := NewTrackerClient("http://127.0.0.1:8000", "auto")
	if !tc.waitForNetwork(context.Background()) {
		t.Error("expected waitForNetwork to report true when the network is up")
	}
}

func TestArmSysfsWake_ClampsMinimum(t *testing.T) {
	patchRuntime(t)
	var last string
	osWriteFile = func(path string, data []byte, perm os.FileMode) error {
		last = string(data)
		return nil
	}
	tc := NewTrackerClient("http://127.0.0.1:8000", "auto")
	tc.armSysfsWake(0)
	if last != "+1" {
		t.Errorf("expected clamped +1, got %q", last)
	}
}

func TestRunSleepLoop_ArmFailureFallsBackToWallClock(t *testing.T) {
	patchRuntime(t)
	png := []byte{0x89, 0x50, 0x4E, 0x47}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/diag" || r.URL.Path == "/log" {
			w.WriteHeader(http.StatusOK)
			return
		}
		w.Header().Set("X-FolioCast-Poll-Interval", "600")
		w.WriteHeader(http.StatusOK)
		w.Write(png)
	}))
	defer srv.Close()
	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 88} }
	osCreate = tempFileCreate(t)
	osReadFile = func(string) ([]byte, error) { return nil, os.ErrNotExist }
	checkNetworkFn = func(context.Context) bool { return true }
	// Make the RTC alarm write always fail.
	osWriteFile = func(path string, data []byte, perm os.FileMode) error { return os.ErrPermission }

	orig := execCommand
	execCommand = func(name string, arg ...string) *exec.Cmd { return orig("true") }
	defer func() { execCommand = orig }()

	tc := NewTrackerClient(srv.URL, "auto")
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		tc.runSleepLoop(ctx, cancel, true)
		close(done)
	}()
	time.Sleep(200 * time.Millisecond)
	cancel()
	select {
	case <-done:
	case <-time.After(3 * time.Second):
		t.Fatal("runSleepLoop did not exit on cancel")
	}
}

func TestWaitForNetwork_TimesOut(t *testing.T) {
	patchRuntime(t)
	checkNetworkFn = func(context.Context) bool { return false }
	origSettle := suspendSettleDelay
	suspendSettleDelay = 0
	defer func() { suspendSettleDelay = origSettle }()
	// Short-circuit: with checkNetworkFn always false and a canceled context, it
	// returns promptly. Use a context that is already canceled.
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	tc := NewTrackerClient("http://127.0.0.1:8000", "auto")
	if tc.waitForNetwork(ctx) {
		t.Error("expected waitForNetwork to report false on canceled context")
	}
}

func TestStartPowerListener_CancelsOnEvent(t *testing.T) {
	patchRuntime(t)
	orig := execCommandContext
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		return orig(ctx, "true")
	}
	defer func() { execCommandContext = orig }()

	tc := NewTrackerClient("http://127.0.0.1:8000", "auto")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	done := make(chan struct{})
	go func() {
		tc.startPowerListener(ctx, cancel)
		close(done)
	}()

	select {
	case <-ctx.Done():
	case <-time.After(2 * time.Second):
		t.Fatal("power listener should cancel context on sleep event")
	}
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("power listener should return")
	}
}

func TestStartPowerListener_ReturnsOnContextCancel(t *testing.T) {
	patchRuntime(t)
	orig := execCommandContext
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		// Long-running command that is killed when ctx is cancelled.
		return orig(ctx, "sleep", "30")
	}
	defer func() { execCommandContext = orig }()

	tc := NewTrackerClient("http://127.0.0.1:8000", "auto")
	ctx, cancel := context.WithCancel(context.Background())

	done := make(chan struct{})
	go func() {
		tc.startPowerListener(ctx, cancel)
		close(done)
	}()
	cancel()
	select {
	case <-done:
	case <-time.After(2 * time.Second):
		t.Fatal("power listener should return after context cancel")
	}
}

func TestRTCAlarmStillArmed(t *testing.T) {
	patchRuntime(t)
	tc := NewTrackerClient("http://127.0.0.1:8000", "auto")

	cases := []struct {
		val  string
		want bool
	}{
		{"", false}, {"0", false}, {"1791565000", true}, {" 0\n", false}, {"12345\n", true},
	}
	for _, c := range cases {
		osReadFile = func(string) ([]byte, error) { return []byte(c.val), nil }
		if got := tc.rtcAlarmStillArmed(); got != c.want {
			t.Errorf("rtcAlarmStillArmed(%q) = %v, want %v", c.val, got, c.want)
		}
	}

	// Read error => not armed.
	osReadFile = func(string) ([]byte, error) { return nil, os.ErrNotExist }
	if tc.rtcAlarmStillArmed() {
		t.Error("read error should report not-armed")
	}
}

func TestInteractionAwake_TimesOutAndResets(t *testing.T) {
	patchRuntime(t)
	png := []byte{0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("X-FolioCast-Poll-Interval", "600")
		w.WriteHeader(http.StatusOK)
		w.Write(png)
	}))
	defer srv.Close()
	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 88} }
	osCreate = tempFileCreate(t)
	origCheck := checkNetworkFn
	checkNetworkFn = func(context.Context) bool { return true }
	defer func() { checkNetworkFn = origCheck }()
	execCommand = func(name string, arg ...string) *exec.Cmd { return exec.Command("true") }

	tc := NewTrackerClient(srv.URL, "auto")

	// A short hold returns true after it elapses.
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	start := time.Now()
	if !tc.interactionAwake(ctx, cancel, 60*time.Millisecond) {
		t.Fatal("interactionAwake should return true on timeout")
	}
	if time.Since(start) < 50*time.Millisecond {
		t.Error("interactionAwake returned too early")
	}

	// Cancelling the context returns false.
	ctx2, cancel2 := context.WithCancel(context.Background())
	done := make(chan bool, 1)
	go func() { done <- tc.interactionAwake(ctx2, cancel2, 5*time.Second) }()
	time.Sleep(20 * time.Millisecond)
	cancel2()
	select {
	case ok := <-done:
		if ok {
			t.Error("interactionAwake should return false on ctx cancel")
		}
	case <-time.After(time.Second):
		t.Fatal("interactionAwake did not return on cancel")
	}
}

func TestInteractionAwake_TouchKeepsAlive(t *testing.T) {
	patchRuntime(t)
	png := []byte{0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("X-FolioCast-Poll-Interval", "600")
		w.WriteHeader(http.StatusOK)
		w.Write(png)
	}))
	defer srv.Close()
	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 88} }
	osCreate = tempFileCreate(t)
	origCheck := checkNetworkFn
	checkNetworkFn = func(context.Context) bool { return true }
	defer func() { checkNetworkFn = origCheck }()
	execCommand = func(name string, arg ...string) *exec.Cmd { return exec.Command("true") }

	tc := NewTrackerClient(srv.URL, "auto")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan bool, 1)
	go func() { done <- tc.interactionAwake(ctx, cancel, 80*time.Millisecond) }()

	// Touches arriving well past the 80ms window must keep the session alive.
	for i := 0; i < 8; i++ {
		time.Sleep(30 * time.Millisecond)
		tc.noteTouch()
	}
	select {
	case <-done:
		t.Fatal("touches should have kept the interaction session alive")
	default:
	}
	cancel()
	<-done
}

func TestRunSleepLoop_PowerButtonWake(t *testing.T) {
	patchRuntime(t)
	png := []byte{0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("X-FolioCast-Poll-Interval", "600")
		w.WriteHeader(http.StatusOK)
		w.Write(png)
	}))
	defer srv.Close()

	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 88} }
	osCreate = tempFileCreate(t)
	origCheck := checkNetworkFn
	checkNetworkFn = func(context.Context) bool { return true }
	defer func() { checkNetworkFn = origCheck }()

	origSettle := suspendSettleDelay
	suspendSettleDelay = 0
	defer func() { suspendSettleDelay = origSettle }()

	origHold := interactionHoldDuration
	interactionHoldDuration = 10 * time.Millisecond
	defer func() { interactionHoldDuration = origHold }()

	var disarmed int32
	osReadFile = func(path string) ([]byte, error) {
		if path == sysfsWakeAlarmPath {
			return []byte("12345"), nil
		}
		return nil, os.ErrNotExist
	}
	osWriteFile = func(path string, data []byte, perm os.FileMode) error {
		if path == sysfsWakeAlarmPath && string(data) == "0" {
			atomic.AddInt32(&disarmed, 1)
		}
		return nil
	}
	origExec := execCommand
	execCommand = func(name string, arg ...string) *exec.Cmd { return origExec("true") }
	defer func() { execCommand = origExec }()

	tc := NewTrackerClient(srv.URL, "auto")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	done := make(chan struct{})
	go func() {
		tc.runSleepLoop(ctx, cancel, true)
		close(done)
	}()

	deadline := time.Now().Add(3 * time.Second)
	for atomic.LoadInt32(&disarmed) == 0 && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	cancel()
	<-done

	if atomic.LoadInt32(&disarmed) == 0 {
		t.Error("expected disarmRTC to be called on power button wake")
	}
}

func TestRunSleepLoop_SuspendFailureFallback(t *testing.T) {
	patchRuntime(t)
	png := []byte{0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("X-FolioCast-Poll-Interval", "600")
		w.WriteHeader(http.StatusOK)
		w.Write(png)
	}))
	defer srv.Close()

	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 88} }
	osCreate = tempFileCreate(t)
	origCheck := checkNetworkFn
	checkNetworkFn = func(context.Context) bool { return true }
	defer func() { checkNetworkFn = origCheck }()

	origSettle := suspendSettleDelay
	suspendSettleDelay = 0
	defer func() { suspendSettleDelay = origSettle }()

	var suspendAttempted int32
	osWriteFile = func(path string, data []byte, perm os.FileMode) error {
		if path == powerStatePath && string(data) == "mem" {
			atomic.StoreInt32(&suspendAttempted, 1)
			return os.ErrPermission
		}
		return nil
	}
	origExec := execCommand
	execCommand = func(name string, arg ...string) *exec.Cmd { return origExec("true") }
	defer func() { execCommand = origExec }()

	tc := NewTrackerClient(srv.URL, "auto")
	ctx, cancel := context.WithCancel(context.Background())

	done := make(chan struct{})
	go func() {
		tc.runSleepLoop(ctx, cancel, true)
		close(done)
	}()

	deadline := time.Now().Add(3 * time.Second)
	for atomic.LoadInt32(&suspendAttempted) == 0 && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	cancel()
	<-done

	if atomic.LoadInt32(&suspendAttempted) == 0 {
		t.Error("expected suspend attempt to fail and fall back to sleepWallClock")
	}
}

func TestRunSleepLoop_NetworkFailureAtStart(t *testing.T) {
	patchRuntime(t)
	origCheck := checkNetworkFn
	checkNetworkFn = func(context.Context) bool { return false }
	defer func() { checkNetworkFn = origCheck }()

	tc := NewTrackerClient("http://127.0.0.1:9999", "auto")
	ctx, cancel := context.WithCancel(context.Background())
	cancel()

	done := make(chan struct{})
	go func() {
		tc.runSleepLoop(ctx, cancel, true)
		close(done)
	}()

	select {
	case <-done:
	case <-time.After(2 * time.Second):
		t.Fatal("runSleepLoop should exit cleanly on network failure")
	}
}

func TestRunSleepLoop_ArmSysfsWakeFailure(t *testing.T) {
	patchRuntime(t)
	png := []byte{0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("X-FolioCast-Poll-Interval", "600")
		w.WriteHeader(http.StatusOK)
		w.Write(png)
	}))
	defer srv.Close()

	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 88} }
	osCreate = tempFileCreate(t)
	origCheck := checkNetworkFn
	checkNetworkFn = func(context.Context) bool { return true }
	defer func() { checkNetworkFn = origCheck }()

	var armFailed int32
	osWriteFile = func(path string, data []byte, perm os.FileMode) error {
		if path == sysfsWakeAlarmPath && strings.HasPrefix(string(data), "+") {
			atomic.StoreInt32(&armFailed, 1)
			return os.ErrPermission
		}
		return nil
	}
	origExec := execCommand
	execCommand = func(name string, arg ...string) *exec.Cmd { return origExec("true") }
	defer func() { execCommand = origExec }()

	tc := NewTrackerClient(srv.URL, "auto")
	ctx, cancel := context.WithCancel(context.Background())

	done := make(chan struct{})
	go func() {
		tc.runSleepLoop(ctx, cancel, true)
		close(done)
	}()

	deadline := time.Now().Add(3 * time.Second)
	for atomic.LoadInt32(&armFailed) == 0 && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	cancel()
	<-done
	if atomic.LoadInt32(&armFailed) == 0 {
		t.Error("expected armSysfsWake to fail")
	}
}

func TestInteractionAwake_RefreshChannelAndInitialCancel(t *testing.T) {
	patchRuntime(t)
	png := []byte{0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A}
	var fetchCount int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		atomic.AddInt32(&fetchCount, 1)
		w.Header().Set("X-FolioCast-Poll-Interval", "600")
		w.WriteHeader(http.StatusOK)
		w.Write(png)
	}))
	defer srv.Close()

	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 88} }
	osCreate = tempFileCreate(t)
	origCheck := checkNetworkFn
	checkNetworkFn = func(context.Context) bool { return true }
	defer func() { checkNetworkFn = origCheck }()
	execCommand = func(name string, arg ...string) *exec.Cmd { return exec.Command("true") }

	tc := NewTrackerClient(srv.URL, "auto")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	done := make(chan bool, 1)
	go func() {
		done <- tc.interactionAwake(ctx, cancel, 200*time.Millisecond)
	}()

	time.Sleep(30 * time.Millisecond)
	tc.refreshCh <- struct{}{}
	time.Sleep(30 * time.Millisecond)

	select {
	case res := <-done:
		if !res {
			t.Fatal("expected interactionAwake true upon timer completion")
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timeout waiting for interactionAwake")
	}

	if atomic.LoadInt32(&fetchCount) < 2 {
		t.Fatalf("expected at least 2 fetches (initial + refreshCh), got %d", atomic.LoadInt32(&fetchCount))
	}
}

func TestSleepWallClock_Branches(t *testing.T) {
	tc := NewTrackerClient("http://127.0.0.1:8000", "auto")

	// 1. Refresh channel wake
	go func() {
		tc.refreshCh <- struct{}{}
	}()
	if !tc.sleepWallClock(context.Background(), time.Hour) {
		t.Error("expected true when waking on refreshCh")
	}

	// 2. Context cancelled wake
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if tc.sleepWallClock(ctx, time.Hour) {
		t.Error("expected false when context cancelled")
	}
}

func TestRunSleepLoop_PolicySuspendFalseStaysAwake(t *testing.T) {
	patchRuntime(t)
	png := []byte{0x89, 0x50, 0x4E, 0x47}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("X-FolioCast-Poll-Interval", "600")
		w.Header().Set("X-FolioCast-Policy", "v=2;phase=peak;suspend=0;session=90;fast=600;hold=2700;sl=8,12")
		w.WriteHeader(http.StatusOK)
		w.Write(png)
	}))
	defer srv.Close()

	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 95} }
	osCreate = tempFileCreate(t)
	origCheck := checkNetworkFn
	checkNetworkFn = func(context.Context) bool { return true }
	defer func() { checkNetworkFn = origCheck }()

	var suspendAttempted int32
	osWriteFile = func(path string, data []byte, perm os.FileMode) error {
		if path == powerStatePath && string(data) == "mem" {
			atomic.StoreInt32(&suspendAttempted, 1)
		}
		return nil
	}

	tc := NewTrackerClient(srv.URL, "auto")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	done := make(chan struct{})
	go func() {
		tc.runSleepLoop(ctx, cancel, true) // allowSuspend=true, but policy says suspend=0
		close(done)
	}()

	// Give it enough time to fetch and decide to stay awake on wall clock
	time.Sleep(100 * time.Millisecond)
	tc.refreshCh <- struct{}{} // wake it once to confirm loop is alive
	time.Sleep(50 * time.Millisecond)
	cancel()

	select {
	case <-done:
	case <-time.After(2 * time.Second):
		t.Fatal("runSleepLoop timed out")
	}

	if atomic.LoadInt32(&suspendAttempted) != 0 {
		t.Error("expected suspend to be skipped when policy has suspend=0")
	}
}

func TestRunSleepLoop_BoundaryClampedWake(t *testing.T) {
	patchRuntime(t)
	png := []byte{0x89, 0x50, 0x4E, 0x47}
	untilEpoch := time.Now().Add(180 * time.Second).Unix()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("X-FolioCast-Poll-Interval", "600")
		w.Header().Set("X-FolioCast-Policy", fmt.Sprintf("v=2;phase=offpeak;until=%d;suspend=1;session=90;fast=600;hold=2700;sl=8,12", untilEpoch))
		w.WriteHeader(http.StatusOK)
		w.Write(png)
	}))
	defer srv.Close()

	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 90} }
	osCreate = tempFileCreate(t)
	origCheck := checkNetworkFn
	checkNetworkFn = func(context.Context) bool { return true }
	defer func() { checkNetworkFn = origCheck }()

	origSettle := suspendSettleDelay
	suspendSettleDelay = 0
	defer func() { suspendSettleDelay = origSettle }()

	var rtcArmedSec int
	var rtcArmedMu sync.Mutex
	osWriteFile = func(path string, data []byte, perm os.FileMode) error {
		if path == sysfsWakeAlarmPath && strings.HasPrefix(string(data), "+") {
			sec, _ := strconv.Atoi(string(data[1:]))
			rtcArmedMu.Lock()
			rtcArmedSec = sec
			rtcArmedMu.Unlock()
		}
		return nil
	}

	tc := NewTrackerClient(srv.URL, "auto")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	done := make(chan struct{})
	go func() {
		tc.runSleepLoop(ctx, cancel, true)
		close(done)
	}()

	deadline := time.Now().Add(3 * time.Second)
	for {
		rtcArmedMu.Lock()
		sec := rtcArmedSec
		rtcArmedMu.Unlock()
		if sec > 0 || time.Now().After(deadline) {
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	cancel()

	select {
	case <-done:
	case <-time.After(2 * time.Second):
		t.Fatal("runSleepLoop timed out")
	}

	rtcArmedMu.Lock()
	sec := rtcArmedSec
	rtcArmedMu.Unlock()

	// Should be clamped to ~180s instead of 600s
	if sec <= 0 || sec > 200 {
		t.Errorf("expected RTC alarm clamped to ~180s (near boundary), got +%ds", sec)
	}
}

func TestRunSleepLoop_NeverReleasesScreenSaverAcrossSuspendAndPeakTransition(t *testing.T) {
	patchRuntime(t)
	png := []byte{0x89, 0x50, 0x4E, 0x47}
	var pollCount int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/diag" || r.URL.Path == "/log" {
			w.WriteHeader(http.StatusOK)
			return
		}
		n := atomic.AddInt32(&pollCount, 1)
		if n == 1 {
			// Poll 1: offpeak (suspend=1)
			w.Header().Set("X-FolioCast-Poll-Interval", "600")
			w.Header().Set("X-FolioCast-Policy", "v=2;phase=offpeak;suspend=1;session=90;fast=600;hold=2700;sl=8,12")
		} else {
			// Poll 2+: morning commute peak (suspend=0)
			w.Header().Set("X-FolioCast-Poll-Interval", "60")
			w.Header().Set("X-FolioCast-Policy", "v=2;phase=peak;suspend=0;session=90;fast=600;hold=2700;sl=8,12")
		}
		w.WriteHeader(http.StatusOK)
		w.Write(png)
	}))
	defer srv.Close()

	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 72} }
	osCreate = tempFileCreate(t)
	osReadFile = func(string) ([]byte, error) { return nil, os.ErrNotExist }
	checkNetworkFn = func(context.Context) bool { return true }
	osWriteFile = func(path string, data []byte, perm os.FileMode) error { return nil }

	origSettle := suspendSettleDelay
	suspendSettleDelay = 0
	defer func() { suspendSettleDelay = origSettle }()

	var mu sync.Mutex
	var preventVals []string
	var inCleanup bool

	origCtx := execCommandContext
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		if name == "lipc-set-prop" && len(arg) >= 4 && arg[2] == "preventScreenSaver" {
			mu.Lock()
			if !inCleanup {
				preventVals = append(preventVals, arg[3])
			}
			mu.Unlock()
		}
		return origCtx(ctx, "true")
	}
	defer func() { execCommandContext = origCtx }()

	tc := NewTrackerClient(srv.URL, "auto")
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		tc.runSleepLoop(ctx, cancel, true)
		close(done)
	}()

	deadline := time.Now().Add(3 * time.Second)
	for atomic.LoadInt32(&pollCount) < 2 && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	time.Sleep(50 * time.Millisecond)

	mu.Lock()
	inCleanup = true
	recorded := append([]string(nil), preventVals...)
	mu.Unlock()

	cancel()
	select {
	case <-done:
	case <-time.After(2 * time.Second):
		t.Fatal("runSleepLoop timed out")
	}

	if len(recorded) < 4 {
		t.Fatalf("expected at least 4 preventScreenSaver assertions across 2 cycles (pre+post waitForNetwork), got %v", recorded)
	}
	for i, v := range recorded {
		if v != "1" {
			t.Errorf("preventScreenSaver[%d] = %q; must never be released to 0 inside runSleepLoop", i, v)
		}
	}
}

func TestInteractionAwake_ClearsFrontlightOnExit(t *testing.T) {
	patchRuntime(t)
	png := []byte{0x89, 0x50, 0x4E, 0x47}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("X-FolioCast-Poll-Interval", "600")
		w.WriteHeader(http.StatusOK)
		w.Write(png)
	}))
	defer srv.Close()

	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 85} }
	osCreate = tempFileCreate(t)
	origCheck := checkNetworkFn
	checkNetworkFn = func(context.Context) bool { return true }
	defer func() { checkNetworkFn = origCheck }()

	var mu sync.Mutex
	var currentIntensity = "0"
	var intensitySets []string

	origCtx := execCommandContext
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		mu.Lock()
		defer mu.Unlock()
		if name == "lipc-get-prop" && len(arg) >= 2 && arg[1] == "flIntensity" {
			return origCtx(ctx, "echo", currentIntensity)
		}
		if name == "lipc-set-prop" && len(arg) >= 4 && arg[2] == "flIntensity" {
			currentIntensity = arg[3]
			intensitySets = append(intensitySets, arg[3])
		}
		return origCtx(ctx, "true")
	}
	defer func() { execCommandContext = origCtx }()

	tc := NewTrackerClient(srv.URL, "auto")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	ok := tc.interactionAwake(ctx, cancel, 20*time.Millisecond)
	if !ok {
		t.Fatal("expected interactionAwake to expire normally")
	}

	mu.Lock()
	defer mu.Unlock()
	if currentIntensity != "0" {
		t.Errorf("expected frontlight to be cleared to 0 after interactionAwake exit, got %q (sets=%v)", currentIntensity, intensitySets)
	}
	if len(intensitySets) < 2 || intensitySets[0] != "8" || intensitySets[len(intensitySets)-1] != "0" {
		t.Errorf("expected session lighting on (8) then off (0), got %v", intensitySets)
	}
}

func TestRunSleepLoop_AwakeBranchClampsToBoundary(t *testing.T) {
	patchRuntime(t)
	png := []byte{0x89, 0x50, 0x4E, 0x47}
	// Phase ends in 10 seconds while poll interval is 600s; allowSuspend=false
	// (non-suspending sleep mode) must still clamp its wait to the phase boundary.
	untilEpoch := time.Now().Add(8 * time.Second).Unix()
	var pollCount int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/diag" || r.URL.Path == "/log" {
			w.WriteHeader(http.StatusOK)
			return
		}
		atomic.AddInt32(&pollCount, 1)
		w.Header().Set("X-FolioCast-Poll-Interval", "600")
		w.Header().Set("X-FolioCast-Policy", fmt.Sprintf("v=2;phase=offpeak;until=%d;suspend=0;session=90;fast=600;hold=2700;sl=8,12", untilEpoch))
		w.WriteHeader(http.StatusOK)
		w.Write(png)
	}))
	defer srv.Close()

	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 70} }
	osCreate = tempFileCreate(t)
	origCheck := checkNetworkFn
	checkNetworkFn = func(context.Context) bool { return true }
	defer func() { checkNetworkFn = origCheck }()

	tc := NewTrackerClient(srv.URL, "auto")
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	// Confirm boundaryDelay < 600s directly before exercising runSleepLoop
	done := make(chan struct{})
	go func() {
		tc.runSleepLoop(ctx, cancel, false)
		close(done)
	}()

	deadline := time.Now().Add(2 * time.Second)
	for atomic.LoadInt32(&pollCount) < 1 && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	if p := tc.currentPolicy(); p.clampToBoundary(time.Now(), 600*time.Second) >= 30*time.Second {
		t.Errorf("expected awake boundary clamp < 30s, got %v", p.clampToBoundary(time.Now(), 600*time.Second))
	}
	cancel()
	select {
	case <-done:
	case <-time.After(2 * time.Second):
		t.Fatal("runSleepLoop timed out")
	}
}

func TestEnterSuspend_UsesWallClockAcrossSuspend(t *testing.T) {
	patchRuntime(t)
	base := time.Date(2026, 12, 6, 10, 0, 0, 0, time.UTC)
	var calls int32
	wallNowFn = func() time.Time {
		if atomic.AddInt32(&calls, 1) == 1 {
			return base
		}
		return base.Add(10 * time.Minute)
	}
	osWriteFile = func(path string, data []byte, perm os.FileMode) error { return nil }
	tc := NewTrackerClient("http://127.0.0.1:8000", "auto")
	elapsed, err := tc.enterSuspend()
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if elapsed != 10*time.Minute {
		t.Fatalf("enterSuspend elapsed = %v, want 10m0s", elapsed)
	}
}

func TestRunSleepLoop_HTTP205StopExitsWithoutSuspending(t *testing.T) {
	patchRuntime(t)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/diag" || r.URL.Path == "/log" {
			w.WriteHeader(http.StatusOK)
			return
		}
		w.WriteHeader(205)
	}))
	defer srv.Close()

	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 85} }
	checkNetworkFn = func(context.Context) bool { return true }
	origSettle := suspendSettleDelay
	suspendSettleDelay = 0
	defer func() { suspendSettleDelay = origSettle }()

	var suspendCalled int32
	osWriteFile = func(path string, data []byte, perm os.FileMode) error {
		if path == powerStatePath && string(data) == "mem" {
			atomic.StoreInt32(&suspendCalled, 1)
		}
		return nil
	}
	origExec := execCommand
	execCommand = func(name string, arg ...string) *exec.Cmd { return origExec("true") }
	defer func() { execCommand = origExec }()
	origCtx := execCommandContext
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		return origCtx(ctx, "true")
	}
	defer func() { execCommandContext = origCtx }()

	tc := NewTrackerClient(srv.URL, "auto")
	tc.mu.Lock()
	tc.lastPollSec = 600
	tc.policy = Policy{Phase: "offpeak", Suspend: true, Until: time.Now().Add(time.Hour)}
	tc.mu.Unlock()

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan struct{})
	go func() {
		tc.runSleepLoop(ctx, cancel, true)
		close(done)
	}()

	select {
	case <-done:
	case <-time.After(2 * time.Second):
		t.Fatal("runSleepLoop did not exit immediately on HTTP 205 Stop")
	}
	if atomic.LoadInt32(&suspendCalled) != 0 {
		t.Error("HTTP 205 Stop must exit cleanly without writing to /sys/power/state")
	}
}

func TestRunSleepLoop_WaitsForActiveDiagnosticsBeforeArmingRTC(t *testing.T) {
	patchRuntime(t)
	png := []byte{0x89, 0x50, 0x4E, 0x47}
	diagDone := make(chan struct{})
	var diagUploaded int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/diag" {
			time.Sleep(40 * time.Millisecond)
			atomic.StoreInt32(&diagUploaded, 1)
			select {
			case <-diagDone:
			default:
				close(diagDone)
			}
			w.WriteHeader(http.StatusOK)
			return
		}
		if r.URL.Path == "/log" {
			w.WriteHeader(http.StatusOK)
			return
		}
		w.Header().Set("X-FolioCast-Poll-Interval", "600")
		w.Header().Set("X-FolioCast-Diag", "1")
		w.WriteHeader(http.StatusOK)
		w.Write(png)
	}))
	defer srv.Close()

	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 85} }
	osCreate = tempFileCreate(t)
	osReadFile = func(string) ([]byte, error) { return nil, os.ErrNotExist }
	checkNetworkFn = func(context.Context) bool { return true }
	origSettle := suspendSettleDelay
	suspendSettleDelay = 0
	defer func() { suspendSettleDelay = origSettle }()

	var armedBeforeDiag int32
	var suspendHit int32
	osWriteFile = func(path string, data []byte, perm os.FileMode) error {
		if path == sysfsWakeAlarmPath && strings.HasPrefix(string(data), "+") {
			if atomic.LoadInt32(&diagUploaded) == 0 {
				atomic.StoreInt32(&armedBeforeDiag, 1)
			}
		}
		if path == powerStatePath && string(data) == "mem" {
			atomic.StoreInt32(&suspendHit, 1)
		}
		return nil
	}
	origExec := execCommand
	execCommand = func(name string, arg ...string) *exec.Cmd { return origExec("true") }
	defer func() { execCommand = origExec }()
	origCtx := execCommandContext
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		return origCtx(ctx, "true")
	}
	defer func() { execCommandContext = origCtx }()

	tc := NewTrackerClient(srv.URL, "auto")
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		tc.runSleepLoop(ctx, cancel, true)
		close(done)
	}()

	deadline := time.Now().Add(3 * time.Second)
	for atomic.LoadInt32(&suspendHit) == 0 && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	cancel()
	<-done

	if atomic.LoadInt32(&suspendHit) == 0 {
		t.Fatal("expected suspend to run after diagnostics finished")
	}
	if atomic.LoadInt32(&armedBeforeDiag) != 0 {
		t.Error("RTC wakealarm was armed before pending diagnostics completed")
	}
}

func TestRunSleepLoop_PowerKeyWhileAwakeStartsSessionAndEndsEarly(t *testing.T) {
	patchRuntime(t)
	png := []byte{0x89, 0x50, 0x4E, 0x47}
	var interactiveReq int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/diag" || r.URL.Path == "/log" {
			w.WriteHeader(http.StatusOK)
			return
		}
		if r.URL.Query().Get("present") == "interactive" {
			atomic.AddInt32(&interactiveReq, 1)
			w.Header().Set("X-FolioCast-Presentation", "interactive")
		} else {
			w.Header().Set("X-FolioCast-Presentation", "idle")
		}
		w.Header().Set("X-FolioCast-Poll-Interval", "600")
		w.WriteHeader(http.StatusOK)
		w.Write(png)
	}))
	defer srv.Close()

	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 85} }
	osCreate = tempFileCreate(t)
	checkNetworkFn = func(context.Context) bool { return true }
	origHold := interactionHoldDuration
	interactionHoldDuration = 5 * time.Second
	defer func() { interactionHoldDuration = origHold }()

	origExec := execCommand
	execCommand = func(name string, arg ...string) *exec.Cmd { return origExec("true") }
	defer func() { execCommand = origExec }()
	origCtx := execCommandContext
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		return origCtx(ctx, "true")
	}
	defer func() { execCommandContext = origCtx }()

	tc := NewTrackerClient(srv.URL, "auto")
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		tc.runSleepLoop(ctx, cancel, false) // wall-clock -sleep mode
		close(done)
	}()

	time.Sleep(60 * time.Millisecond)
	// First power press wakes idle face into interactive session.
	tc.powerWakeCh <- struct{}{}
	deadline := time.Now().Add(2 * time.Second)
	for atomic.LoadInt32(&interactiveReq) == 0 && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	if atomic.LoadInt32(&interactiveReq) == 0 {
		t.Fatal("expected power press in -sleep idle mode to start interactive session")
	}
	// Second power press ends interactive session early (well before 5s).
	tc.powerWakeCh <- struct{}{}
	time.Sleep(40 * time.Millisecond)
	cancel()
	select {
	case <-done:
	case <-time.After(2 * time.Second):
		t.Fatal("runSleepLoop did not exit cleanly")
	}
}

func TestInteractionAwake_ClearsWarmthAndRestoresSuspend(t *testing.T) {
	patchRuntime(t)
	png := []byte{0x89, 0x50, 0x4E, 0x47}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("X-FolioCast-Poll-Interval", "600")
		w.Header().Set("X-FolioCast-Policy", "v=2;phase=overnight;suspend=0;session=90;fast=600;hold=2700;sl=8,12")
		w.Header().Set("X-FolioCast-Presentation", "interactive")
		w.WriteHeader(http.StatusOK)
		w.Write(png)
	}))
	defer srv.Close()

	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 85} }
	osCreate = tempFileCreate(t)
	checkNetworkFn = func(context.Context) bool { return true }

	var mu sync.Mutex
	var currentIntensity = "0"
	var currentWarmth = "0"
	origCtx := execCommandContext
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		mu.Lock()
		defer mu.Unlock()
		if name == "lipc-get-prop" && len(arg) >= 2 {
			if arg[1] == "flIntensity" {
				return origCtx(ctx, "echo", currentIntensity)
			}
			if arg[1] == "schedAmberLevel" {
				return origCtx(ctx, "echo", currentWarmth)
			}
		}
		if name == "lipc-set-prop" && len(arg) >= 4 {
			if arg[2] == "flIntensity" {
				currentIntensity = arg[3]
			}
			if arg[2] == "schedAmberLevel" {
				currentWarmth = arg[3]
			}
		}
		return origCtx(ctx, "true")
	}
	defer func() { execCommandContext = origCtx }()

	tc := NewTrackerClient(srv.URL, "auto")
	tc.applyResponsePolicy("v=2;phase=overnight;suspend=1;session=90;fast=600;hold=2700;sl=8,12", 3600)
	tc.setPresentation("dormant")

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if !tc.interactionAwake(ctx, cancel, 20*time.Millisecond) {
		t.Fatal("expected interactionAwake to finish normally")
	}

	mu.Lock()
	if currentIntensity != "0" || currentWarmth != "0" {
		t.Errorf("expected both intensity and warmth cleared to 0, got intensity=%q warmth=%q", currentIntensity, currentWarmth)
	}
	mu.Unlock()
	if !tc.currentPolicy().Suspend {
		t.Error("expected pre-session Suspend=true to be restored on session exit")
	}
	if tc.getPresentation() != "dormant" {
		t.Errorf("expected pre-session presentation 'dormant' restored, got %q", tc.getPresentation())
	}
}

func TestPR1DefensiveBranches_Coverage(t *testing.T) {
	patchRuntime(t)

	// 1. enterSuspend clamps negative wall-clock jumps to 0
	base := time.Date(2026, 12, 6, 10, 0, 0, 0, time.UTC)
	var calls int32
	wallNowFn = func() time.Time {
		if atomic.AddInt32(&calls, 1) == 1 {
			return base
		}
		return base.Add(-5 * time.Second)
	}
	osWriteFile = func(string, []byte, os.FileMode) error { return nil }
	tc := NewTrackerClient("http://127.0.0.1:8000", "auto")
	if elapsed, err := tc.enterSuspend(); err != nil || elapsed != 0 {
		t.Errorf("expected clamped 0 elapsed, got (%v, %v)", elapsed, err)
	}

	// 2. sleepWithContext cancels cleanly
	cctx, ccancel := context.WithCancel(context.Background())
	ccancel()
	if sleepWithContext(cctx, time.Second) {
		t.Error("expected sleepWithContext false on cancelled ctx")
	}

	// 3. flushLogs returns promptly on cancelled ctx & waitPendingDiagnostics returns false on cancel
	tc.logRunning.Store(true)
	tc.flushLogs(cctx)
	tc.logRunning.Store(false)
	tc.diagWg.Add(1)
	if tc.waitPendingDiagnostics(cctx) {
		t.Error("expected waitPendingDiagnostics false on cancelled ctx")
	}
	tc.diagWg.Done()

	// 4. fetchAndDrawDashboard records failure on HTTP 500
	srv500 := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusInternalServerError)
	}))
	defer srv500.Close()
	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 80} }
	tc500 := NewTrackerClient(srv500.URL, "auto")
	if got := tc500.fetchAndDrawDashboard(context.Background(), func() {}); got != 0 {
		t.Errorf("expected 0 poll sec on HTTP 500, got %d", got)
	}
	tc500.mu.Lock()
	fails := tc500.consecutiveFailures
	tc500.mu.Unlock()
	if fails != 1 {
		t.Errorf("expected consecutiveFailures=1 on HTTP 500, got %d", fails)
	}

	// 5. processControlHeaders oneshot switch from sleep-suspend calls cleanup before sysExec
	origMode := currentRunMode
	currentRunMode = ModeSleepSuspend
	defer func() { currentRunMode = origMode }()
	var execCalled bool
	sysExec = func(string, []string, []string) error {
		execCalled = true
		return nil
	}
	origExec := execCommand
	execCommand = func(name string, arg ...string) *exec.Cmd { return origExec("true") }
	defer func() { execCommand = origExec }()
	origCtx := execCommandContext
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		return origCtx(ctx, "true")
	}
	defer func() { execCommandContext = origCtx }()
	hdr := http.Header{}
	hdr.Set("X-FolioCast-Mode", "oneshot")
	tc500.processControlHeaders(context.Background(), hdr)
	if !execCalled {
		t.Error("expected sysExec on oneshot mode switch")
	}

	// 6. runLifecycleAction restart fallback cleans up and calls runAction
	origExit := osExit
	origDelay := exitDelay
	exitDelay = 0
	exitCh := make(chan int, 1)
	osExit = func(code int) { exitCh <- code }
	defer func() { osExit = origExit; exitDelay = origDelay }()
	sysExec = func(string, []string, []string) error { return os.ErrNotExist }
	if res, ok := tc500.runLifecycleAction(context.Background(), "restart"); !ok || !strings.Contains(res, "restarting") {
		t.Errorf("unexpected restart fallback: (%q, %v)", res, ok)
	}
	select {
	case <-exitCh:
	case <-time.After(time.Second):
		t.Error("timed out waiting for restart fallback exit")
	}
}

func TestSleepLoop_DefersWakeLogUntilAfterWaitForNetwork(t *testing.T) {
	patchRuntime(t)

	var mu sync.Mutex
	var netChecks int
	var netReady bool
	var wokeLogsWhileDown int
	var wokeLogsWhileUp int

	png := []byte{0x89, 0x50, 0x4E, 0x47}
	var dashHits int32
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/log" {
			b, _ := io.ReadAll(r.Body)
			msg := string(b)
			if strings.Contains(msg, "Sleep mode: woke after") {
				mu.Lock()
				if netReady {
					wokeLogsWhileUp++
				} else {
					wokeLogsWhileDown++
				}
				mu.Unlock()
			}
			w.WriteHeader(http.StatusOK)
			return
		}
		if atomic.AddInt32(&dashHits, 1) >= 2 {
			cancel()
		}
		w.Header().Set("X-FolioCast-Poll-Interval", "600")
		w.Header().Set("X-FolioCast-Policy", "v=2;phase=offpeak;suspend=1;session=90;fast=600;hold=2700;sl=8,12")
		w.Header().Set("X-FolioCast-Presentation", "idle")
		w.WriteHeader(http.StatusOK)
		w.Write(png)
	}))
	defer srv.Close()

	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 89} }
	osCreate = tempFileCreate(t)
	osReadFile = func(string) ([]byte, error) { return nil, os.ErrNotExist }
	osWriteFile = func(path string, data []byte, perm os.FileMode) error {
		if path == powerStatePath && string(data) == "mem" {
			mu.Lock()
			netReady = false
			mu.Unlock()
		}
		return nil
	}
	origSettle := suspendSettleDelay
	suspendSettleDelay = 0
	defer func() { suspendSettleDelay = origSettle }()
	origAttempts := networkWaitAttempts
	origInterval := networkWaitInterval
	networkWaitAttempts = 3
	networkWaitInterval = time.Millisecond
	defer func() {
		networkWaitAttempts = origAttempts
		networkWaitInterval = origInterval
	}()
	checkNetworkFn = func(context.Context) bool {
		mu.Lock()
		defer mu.Unlock()
		netChecks++
		netReady = true
		return true
	}
	origExec := execCommand
	execCommand = func(name string, arg ...string) *exec.Cmd { return origExec("true") }
	defer func() { execCommand = origExec }()
	origCtx := execCommandContext
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		return origCtx(ctx, "true")
	}
	defer func() { execCommandContext = origCtx }()

	tc := NewTrackerClient(srv.URL, "auto")
	tc.startLogSender(ctx)
	tc.runSleepLoop(ctx, cancel, true)
	tc.Wait()

	mu.Lock()
	defer mu.Unlock()
	if wokeLogsWhileDown != 0 {
		t.Errorf("expected 0 wake logs sent before waitForNetwork, got %d", wokeLogsWhileDown)
	}
	if wokeLogsWhileUp == 0 {
		t.Errorf("expected wake log delivered after waitForNetwork, got 0 (netChecks=%d)", netChecks)
	}

	// Verify waitForNetwork exhausts networkWaitAttempts cleanly when offline.
	checkNetworkFn = func(context.Context) bool { return false }
	if !tc.waitForNetwork(context.Background()) {
		t.Error("expected waitForNetwork to return true (bounded timeout, non-cancelled ctx)")
	}
}

func TestHasDefaultRouteFromProcNetRoute(t *testing.T) {
	patchRuntime(t)

	upRoute := []byte("Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\nwlan0\t00000000\t0101A8C0\t0003\t0\t0\t0\t00000000\n")
	if !hasDefaultRouteFromProcNetRoute(upRoute) {
		t.Error("expected UP default route to return true")
	}
	downRoute := []byte("Iface\tDestination\tGateway\tFlags\nwlan0\t00000000\t0101A8C0\t0000\n")
	if hasDefaultRouteFromProcNetRoute(downRoute) {
		t.Error("expected DOWN default route (flags=0) to return false")
	}
	noDefault := []byte("Iface\tDestination\tGateway\tFlags\nwlan0\t0001A8C0\t00000000\t0001\nmalformed\n")
	if hasDefaultRouteFromProcNetRoute(noDefault) {
		t.Error("expected non-default route table to return false")
	}

	// Default checkNetworkFn reads procNetRoutePath with zero subprocess forks.
	var execCalled bool
	origCtx := execCommandContext
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		execCalled = true
		return origCtx(ctx, "echo", "default via 192.168.1.1")
	}
	defer func() { execCommandContext = origCtx }()

	osReadFile = func(path string) ([]byte, error) {
		if path == procNetRoutePath {
			return upRoute, nil
		}
		return nil, os.ErrNotExist
	}
	if !checkNetworkFn(context.Background()) {
		t.Error("expected checkNetworkFn true via /proc/net/route")
	}
	if execCalled {
		t.Error("expected zero subprocess forks when /proc/net/route is readable")
	}

	// Falls back to `ip route` if /proc/net/route cannot be read.
	osReadFile = func(string) ([]byte, error) { return nil, os.ErrNotExist }
	if !checkNetworkFn(context.Background()) || !execCalled {
		t.Error("expected fallback to ip route when /proc/net/route fails")
	}
}

func TestSleepLoop_RetriesTransientSuspendFailure(t *testing.T) {
	patchRuntime(t)

	var mu sync.Mutex
	var suspendAttempts int
	var rtcArms int
	var logMsgs []string
	var dashHits int32
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/log" {
			b, _ := io.ReadAll(r.Body)
			mu.Lock()
			logMsgs = append(logMsgs, strings.Split(string(b), "\n")...)
			mu.Unlock()
			w.WriteHeader(http.StatusOK)
			return
		}
		if atomic.AddInt32(&dashHits, 1) >= 2 {
			cancel()
		}
		w.Header().Set("X-FolioCast-Poll-Interval", "600")
		w.Header().Set("X-FolioCast-Policy", "v=2;phase=offpeak;suspend=1;session=90;fast=600;hold=2700;sl=8,12")
		w.Header().Set("X-FolioCast-Presentation", "idle")
		w.WriteHeader(http.StatusOK)
		w.Write([]byte{0x89, 0x50, 0x4E, 0x47})
	}))
	defer srv.Close()

	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 80} }
	osCreate = tempFileCreate(t)
	osReadFile = func(string) ([]byte, error) { return nil, os.ErrNotExist }
	checkNetworkFn = func(context.Context) bool { return true }

	origSettle := suspendSettleDelay
	origRetryDelay := suspendRetryDelay
	suspendSettleDelay = 0
	suspendRetryDelay = time.Millisecond
	defer func() {
		suspendSettleDelay = origSettle
		suspendRetryDelay = origRetryDelay
	}()

	osWriteFile = func(path string, data []byte, perm os.FileMode) error {
		mu.Lock()
		defer mu.Unlock()
		if path == sysfsWakeAlarmPath && strings.HasPrefix(string(data), "+") {
			rtcArms++
		}
		if path == powerStatePath && string(data) == "mem" {
			suspendAttempts++
			if suspendAttempts == 1 {
				return os.ErrInvalid // transient EINVAL on first try
			}
		}
		return nil
	}

	origExec := execCommand
	execCommand = func(name string, arg ...string) *exec.Cmd { return origExec("true") }
	defer func() { execCommand = origExec }()
	origCtx := execCommandContext
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		return origCtx(ctx, "true")
	}
	defer func() { execCommandContext = origCtx }()

	tc := NewTrackerClient(srv.URL, "auto")
	tc.startLogSender(ctx)
	tc.runSleepLoop(ctx, cancel, true)
	tc.Wait()

	mu.Lock()
	defer mu.Unlock()
	if suspendAttempts != 2 {
		t.Errorf("suspendAttempts = %d, want 2 (1 transient EINVAL + 1 successful retry)", suspendAttempts)
	}
	if rtcArms < 2 {
		t.Errorf("rtcArms = %d, want >= 2 (re-armed before retry)", rtcArms)
	}
	joined := strings.Join(logMsgs, "\n")
	if strings.Contains(joined, "wall-clock wait") {
		t.Errorf("should not fall back to wall-clock wait when retry succeeds; logs:\n%s", joined)
	}
	if !strings.Contains(joined, "retries=1") {
		t.Errorf("expected wake log noting retries=1; logs:\n%s", joined)
	}
}

func TestSleepLoop_SkipsRedundantAwakeLogsAndLipcOnPeakTicks(t *testing.T) {
	patchRuntime(t)

	var mu sync.Mutex
	var awakeLogs int
	var wirelessSets int
	var preventSets int
	var dashHits int32
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/log" {
			b, _ := io.ReadAll(r.Body)
			if strings.Contains(string(b), "staying awake") {
				mu.Lock()
				awakeLogs++
				mu.Unlock()
			}
			w.WriteHeader(http.StatusOK)
			return
		}
		if atomic.AddInt32(&dashHits, 1) >= 3 {
			cancel()
		}
		w.Header().Set("X-FolioCast-Poll-Interval", "60")
		w.Header().Set("X-FolioCast-Policy", "v=2;phase=peak;suspend=0;session=90;fast=600;hold=2700;sl=8,12")
		w.Header().Set("X-FolioCast-Presentation", "interactive")
		w.Header().Set("X-FolioCast-Brightness", "0")
		w.Header().Set("X-FolioCast-Warmth", "0")
		w.WriteHeader(http.StatusOK)
		w.Write([]byte{0x89, 0x50, 0x4E, 0x47})
	}))
	defer srv.Close()

	GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 80} }
	osCreate = tempFileCreate(t)
	checkNetworkFn = func(context.Context) bool { return true }
	origExec := execCommand
	execCommand = func(name string, arg ...string) *exec.Cmd { return origExec("true") }
	defer func() { execCommand = origExec }()
	origCtx := execCommandContext
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		if name == "lipc-set-prop" && len(arg) >= 4 {
			mu.Lock()
			if arg[2] == "wirelessEnable" {
				wirelessSets++
			}
			if arg[2] == "preventScreenSaver" && arg[3] == "1" {
				preventSets++
			}
			mu.Unlock()
		}
		return origCtx(ctx, "true")
	}
	defer func() { execCommandContext = origCtx }()

	tc := NewTrackerClient(srv.URL, "auto")
	tc.startLogSender(ctx)
	// Fire refresh taps so the 3 peak cycles run instantly without waiting 60s.
	go func() {
		for i := 0; i < 10; i++ {
			time.Sleep(15 * time.Millisecond)
			select {
			case tc.refreshCh <- struct{}{}:
			default:
			}
			if ctx.Err() != nil {
				return
			}
		}
	}()
	tc.runSleepLoop(ctx, cancel, true)
	tc.Wait()

	mu.Lock()
	defer mu.Unlock()
	if awakeLogs != 1 {
		t.Errorf("awakeLogs = %d across 3 peak ticks, want 1 (state-transition only)", awakeLogs)
	}
	if wirelessSets != 1 {
		t.Errorf("wirelessEnable lipc calls = %d across 3 awake peak ticks, want 1", wirelessSets)
	}
	if preventSets != 2 {
		t.Errorf("preventScreenSaver lipc calls = %d across 3 awake peak ticks, want 2 (initial pre+post only)", preventSets)
	}

	// Verify sleepRetryBackoff handles power-wake and zero-delay cleanly.
	ok, pWake := tc.sleepRetryBackoff(context.Background(), 0)
	if !ok || pWake {
		t.Errorf("sleepRetryBackoff(0) = (%v, %v), want (true, false)", ok, pWake)
	}
	tc.powerWakeCh <- struct{}{}
	ok, pWake = tc.sleepRetryBackoff(context.Background(), time.Second)
	if !ok || !pWake {
		t.Errorf("sleepRetryBackoff(powerWake) = (%v, %v), want (true, true)", ok, pWake)
	}
	cctx, ccancel := context.WithCancel(context.Background())
	ccancel()
	if ok, _ := tc.sleepRetryBackoff(cctx, time.Second); ok {
		t.Error("expected sleepRetryBackoff false on cancelled ctx")
	}
}

func TestSleepLoop_SuspendRetryExhaustedAndInterrupts(t *testing.T) {
	patchRuntime(t)

	setupServer := func(t *testing.T, onHit func(int32)) (*httptest.Server, *[]string, *sync.Mutex) {
		t.Helper()
		var mu sync.Mutex
		var logs []string
		var hits int32
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.URL.Path == "/log" {
				b, _ := io.ReadAll(r.Body)
				mu.Lock()
				logs = append(logs, strings.Split(string(b), "\n")...)
				mu.Unlock()
				w.WriteHeader(http.StatusOK)
				return
			}
			n := atomic.AddInt32(&hits, 1)
			if onHit != nil {
				onHit(n)
			}
			w.Header().Set("X-FolioCast-Poll-Interval", "600")
			w.Header().Set("X-FolioCast-Policy", "v=2;phase=offpeak;suspend=1;session=90;fast=600;hold=2700;sl=8,12")
			w.Header().Set("X-FolioCast-Presentation", "idle")
			w.WriteHeader(http.StatusOK)
			w.Write([]byte{0x89, 0x50, 0x4E, 0x47})
		}))
		t.Cleanup(srv.Close)
		return srv, &logs, &mu
	}

	origSettle := suspendSettleDelay
	origRetryDelay := suspendRetryDelay
	origHold := interactionHoldDuration
	suspendSettleDelay = 0
	suspendRetryDelay = 10 * time.Millisecond
	interactionHoldDuration = 10 * time.Millisecond
	defer func() {
		suspendSettleDelay = origSettle
		suspendRetryDelay = origRetryDelay
		interactionHoldDuration = origHold
	}()

	origExec := execCommand
	execCommand = func(name string, arg ...string) *exec.Cmd { return origExec("true") }
	defer func() { execCommand = origExec }()
	origCtx := execCommandContext
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		return origCtx(ctx, "true")
	}
	defer func() { execCommandContext = origCtx }()

	// 1. Exhaust all suspend retries -> falls back to wall-clock wait
	t.Run("exhausted retries fall back to wall-clock wait", func(t *testing.T) {
		ctx, cancel := context.WithCancel(context.Background())
		defer cancel()
		srv, logs, mu := setupServer(t, func(n int32) {
			if n >= 2 {
				cancel()
			}
		})
		GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 80} }
		osCreate = tempFileCreate(t)
		osReadFile = func(string) ([]byte, error) { return nil, os.ErrNotExist }
		checkNetworkFn = func(context.Context) bool { return true }

		var attempts int32
		osWriteFile = func(path string, data []byte, perm os.FileMode) error {
			if path == powerStatePath && string(data) == "mem" {
				atomic.AddInt32(&attempts, 1)
				return os.ErrInvalid
			}
			return nil
		}

		tc := NewTrackerClient(srv.URL, "auto")
		tc.startLogSender(ctx)
		go func() {
			for i := 0; i < 20; i++ {
				time.Sleep(15 * time.Millisecond)
				if atomic.LoadInt32(&attempts) >= int32(suspendRetryLimit+1) {
					select {
					case tc.refreshCh <- struct{}{}:
					default:
					}
				}
				if ctx.Err() != nil {
					return
				}
			}
		}()
		tc.runSleepLoop(ctx, cancel, true)
		tc.Wait()

		if got := atomic.LoadInt32(&attempts); got < int32(suspendRetryLimit+1) {
			t.Errorf("suspend attempts = %d, want >= %d", got, suspendRetryLimit+1)
		}
		mu.Lock()
		joined := strings.Join(*logs, "\n")
		mu.Unlock()
		if !strings.Contains(joined, "wall-clock wait") {
			t.Errorf("expected wall-clock wait fallback log, got:\n%s", joined)
		}
	})

	// 2. Power button pressed during retry backoff enters interactive session
	t.Run("power wake during retry starts interactive session", func(t *testing.T) {
		ctx, cancel := context.WithCancel(context.Background())
		defer cancel()
		var tc *TrackerClient
		srv, logs, mu := setupServer(t, func(n int32) {
			if n >= 3 {
				cancel()
			}
		})
		GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 80} }
		osCreate = tempFileCreate(t)
		osReadFile = func(string) ([]byte, error) { return nil, os.ErrNotExist }
		checkNetworkFn = func(context.Context) bool { return true }

		var sentPower int32
		osWriteFile = func(path string, data []byte, perm os.FileMode) error {
			if path == powerStatePath && string(data) == "mem" {
				if atomic.CompareAndSwapInt32(&sentPower, 0, 1) {
					go func() {
						time.Sleep(2 * time.Millisecond)
						select {
						case tc.powerWakeCh <- struct{}{}:
						default:
						}
					}()
				}
				return os.ErrInvalid
			}
			return nil
		}

		tc = NewTrackerClient(srv.URL, "auto")
		tc.startLogSender(ctx)
		tc.runSleepLoop(ctx, cancel, true)
		tc.Wait()

		mu.Lock()
		joined := strings.Join(*logs, "\n")
		mu.Unlock()
		if !strings.Contains(joined, "Power-button wake during suspend retry") {
			t.Errorf("expected power-wake-during-retry log, got:\n%s", joined)
		}
	})

	// 3. Context cancel during retry backoff disarms RTC and cleans up
	t.Run("cancel during retry backoff cleans up cleanly", func(t *testing.T) {
		ctx, cancel := context.WithCancel(context.Background())
		defer cancel()
		srv, _, _ := setupServer(t, nil)
		GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 80} }
		osCreate = tempFileCreate(t)
		osReadFile = func(string) ([]byte, error) { return nil, os.ErrNotExist }
		checkNetworkFn = func(context.Context) bool { return true }

		osWriteFile = func(path string, data []byte, perm os.FileMode) error {
			if path == powerStatePath && string(data) == "mem" {
				go func() {
					time.Sleep(2 * time.Millisecond)
					cancel()
				}()
				return os.ErrInvalid
			}
			return nil
		}

		tc := NewTrackerClient(srv.URL, "auto")
		tc.runSleepLoop(ctx, cancel, true)
		tc.Wait()
	})
}

func TestRestoreDynamicCPUGovernor(t *testing.T) {
	patchRuntime(t)

	govs := map[string]string{
		"/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor": "powersave",
		"/sys/devices/system/cpu/cpu1/cpufreq/scaling_governor": "ondemand",
		"/sys/devices/system/cpu/cpu2/cpufreq/scaling_governor": "interactive",
	}
	writes := map[string]string{}
	globInputs = func(pattern string) ([]string, error) {
		return []string{
			"/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor",
			"/sys/devices/system/cpu/cpu1/cpufreq/scaling_governor",
			"/sys/devices/system/cpu/cpu2/cpufreq/scaling_governor",
			"/sys/devices/system/cpu/cpu3/cpufreq/scaling_governor",
		}, nil
	}
	osReadFile = func(p string) ([]byte, error) {
		if v, ok := govs[p]; ok {
			return []byte(v + "\n"), nil
		}
		return nil, os.ErrNotExist
	}
	osWriteFile = func(p string, data []byte, perm os.FileMode) error {
		writes[p] = string(data)
		govs[p] = string(data)
		return nil
	}

	tc := NewTrackerClient("http://127.0.0.1:8000", "auto")
	tc.restoreDynamicCPUGovernor()
	if govs["/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor"] != "ondemand" {
		t.Fatalf("cpu0 governor = %q, want ondemand", govs["/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor"])
	}
	if len(writes) != 1 {
		t.Errorf("expected exactly 1 governor write (only powersave core), got %v", writes)
	}
	if govs["/sys/devices/system/cpu/cpu2/cpufreq/scaling_governor"] != "interactive" {
		t.Errorf("interactive governor should remain untouched, got %q", govs["/sys/devices/system/cpu/cpu2/cpufreq/scaling_governor"])
	}
}

func TestParsePowerButtonIRQCount(t *testing.T) {
	pw5 := []byte(`           CPU0
 57:        590   mt-eint  29 Level     chg_det_int
 58:          1   mt-eint  30 Edge      hall_sensor
195:    1046379  MT_SYSIRQ 132 Level     wlan0
196:          4  bd71828_irq  17 Edge      gpio_keys
197:          0  bd71828_irq  14 Edge      bd71828-pwr-longpush
198:          0  bd71828_irq  15 Edge      bd71828-pwr-midpush
199:          5  bd71828_irq  16 Edge      bd71828-pwr-shortpush
200:         12  bd71828_irq  12 Edge      bd71828-pwr-dcin-in
201:         13  bd71828_irq  13 Edge      bd71828-pwr-dcin-out
`)
	got, ok := parsePowerButtonIRQCount(pw5)
	if !ok || got != 10 {
		t.Fatalf("PW5 parsePowerButtonIRQCount = (%d, %v), want (10, true) (must exclude dcin-in/out & chg_det_int)", got, ok)
	}

	smp := []byte(`           CPU0       CPU1
 42:          3          7  GICv3  12 Edge      gpio-keys
 43:          2          4  PMIC   15 Edge      max77696-onkey
`)
	got, ok = parsePowerButtonIRQCount(smp)
	if !ok || got != 16 {
		t.Fatalf("SMP parsePowerButtonIRQCount = (%d, %v), want (16, true)", got, ok)
	}

	unknown := []byte("           CPU0\n 19: 100 GICv3 27 Level arch_timer\n")
	if got, ok = parsePowerButtonIRQCount(unknown); ok || got != 0 {
		t.Fatalf("unknown hardware parsePowerButtonIRQCount = (%d, %v), want (0, false)", got, ok)
	}
}

func TestSleepLoop_SpuriousEarlyWakeAndRealPowerIRQ(t *testing.T) {
	patchRuntime(t)
	origSettle, origRetryDelay, origMinSuspend, origHold, origSpuriousLimit := suspendSettleDelay, suspendRetryDelay, minSuspendInterval, interactionHoldDuration, spuriousWakeLimit
	suspendSettleDelay = 0
	suspendRetryDelay = 1 * time.Millisecond
	minSuspendInterval = 120 * time.Second
	interactionHoldDuration = 20 * time.Millisecond
	spuriousWakeLimit = 2
	t.Cleanup(func() {
		suspendSettleDelay = origSettle
		suspendRetryDelay = origRetryDelay
		minSuspendInterval = origMinSuspend
		interactionHoldDuration = origHold
		spuriousWakeLimit = origSpuriousLimit
	})

	origCmd := execCommand
	origCmdCtx := execCommandContext
	execCommand = func(name string, arg ...string) *exec.Cmd { return exec.Command("true") }
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		return exec.CommandContext(ctx, "true")
	}
	t.Cleanup(func() {
		execCommand = origCmd
		execCommandContext = origCmdCtx
	})

	irqFixture := func(shortpush int) []byte {
		return []byte(fmt.Sprintf("           CPU0\n196:          4  bd71828_irq  17 Edge      gpio_keys\n199:          %d  bd71828_irq  16 Edge      bd71828-pwr-shortpush\n", shortpush))
	}

	setupOffpeakServer := func(t *testing.T, onDash func(n int32, present string)) (*httptest.Server, *[]string, *sync.Mutex) {
		t.Helper()
		var dashCount int32
		var logs []string
		var mu sync.Mutex
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			switch r.URL.Path {
			case "/dashboard.png":
				n := atomic.AddInt32(&dashCount, 1)
				if onDash != nil {
					onDash(n, r.URL.Query().Get("present"))
				}
				w.Header().Set("X-FolioCast-Poll-Interval", "3600")
				w.Header().Set("X-FolioCast-Policy", "v=2;phase=overnight;suspend=1;session=90;fast=600;hold=2700;sl=8,12;views=weather")
				w.Header().Set("X-FolioCast-Presentation", "dormant")
				_, _ = w.Write([]byte{0x89, 0x50, 0x4E, 0x47})
			case "/log":
				b, _ := io.ReadAll(r.Body)
				mu.Lock()
				for _, ln := range strings.Split(strings.TrimSpace(string(b)), "\n") {
					if ln != "" {
						logs = append(logs, ln)
					}
				}
				mu.Unlock()
				w.WriteHeader(http.StatusOK)
			default:
				w.WriteHeader(http.StatusOK)
			}
		}))
		t.Cleanup(srv.Close)
		return srv, &logs, &mu
	}

	// 1. Spurious OS wake (alarmtimer) with unchanged power-button IRQ stays dark & re-suspends
	t.Run("spurious early wake re-suspends without interactive session", func(t *testing.T) {
		ctx, cancel := context.WithCancel(context.Background())
		defer cancel()
		var interactiveReqs int32
		srv, logs, mu := setupOffpeakServer(t, func(n int32, present string) {
			if present == "interactive" {
				atomic.AddInt32(&interactiveReqs, 1)
			}
			if n >= 2 {
				cancel()
			}
		})
		GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 60} }
		osCreate = tempFileCreate(t)
		checkNetworkFn = func(context.Context) bool { return true }

		now := time.Date(2026, 12, 11, 0, 0, 0, 0, time.UTC)
		wallNowFn = func() time.Time { return now }

		var suspendCalls int32
		var alarmArmed atomic.Bool
		var rearmedSecs []string
		osReadFile = func(p string) ([]byte, error) {
			switch p {
			case sysfsWakeAlarmPath:
				if alarmArmed.Load() {
					return []byte("1796968800\n"), nil
				}
				return []byte("0\n"), nil
			case procInterruptsPath:
				return irqFixture(5), nil
			default:
				return nil, os.ErrNotExist
			}
		}
		osWriteFile = func(p string, data []byte, perm os.FileMode) error {
			if p == sysfsWakeAlarmPath {
				s := string(data)
				if s == "0" {
					alarmArmed.Store(false)
				} else if strings.HasPrefix(s, "+") {
					alarmArmed.Store(true)
					rearmedSecs = append(rearmedSecs, s)
				}
			}
			if p == powerStatePath && string(data) == "mem" {
				c := atomic.AddInt32(&suspendCalls, 1)
				if c == 1 {
					// Spurious 00:09 AM wake: 8m39s elapsed, RTC still armed, IRQ count unchanged
					now = now.Add(8*time.Minute + 39*time.Second)
				} else {
					// Real RTC wake for remaining time: hardware clears wakealarm
					now = now.Add(51*time.Minute + 21*time.Second)
					alarmArmed.Store(false)
				}
			}
			return nil
		}

		tc := NewTrackerClient(srv.URL, "auto")
		tc.startLogSender(ctx)
		tc.runSleepLoop(ctx, cancel, true)
		tc.Wait()

		if atomic.LoadInt32(&suspendCalls) != 2 {
			t.Errorf("suspend calls = %d, want 2 (re-suspend after spurious wake)", suspendCalls)
		}
		if atomic.LoadInt32(&interactiveReqs) != 0 {
			t.Errorf("spurious wake must not trigger interactive requests, got %d", interactiveReqs)
		}
		if len(rearmedSecs) < 2 {
			t.Errorf("expected RTC re-arm after spurious wake, got %v", rearmedSecs)
		}
		mu.Lock()
		joined := strings.Join(*logs, "\n")
		mu.Unlock()
		if strings.Contains(joined, "Power-button wake") {
			t.Errorf("spurious wake must not log Power-button wake:\n%s", joined)
		}
		if !strings.Contains(joined, "spurious=1") {
			t.Errorf("expected spurious=1 in wake log, got:\n%s", joined)
		}
	})

	// 2. Real human power-button wake increments IRQ count and enters interactive session
	t.Run("real power button IRQ delta triggers interactive session", func(t *testing.T) {
		ctx, cancel := context.WithCancel(context.Background())
		defer cancel()
		var interactiveReqs int32
		srv, logs, mu := setupOffpeakServer(t, func(n int32, present string) {
			if present == "interactive" {
				atomic.AddInt32(&interactiveReqs, 1)
			}
			if n >= 3 {
				cancel()
			}
		})
		GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 60} }
		osCreate = tempFileCreate(t)
		checkNetworkFn = func(context.Context) bool { return true }

		now := time.Date(2026, 12, 11, 0, 0, 0, 0, time.UTC)
		wallNowFn = func() time.Time { return now }

		var shortpush atomic.Int32
		shortpush.Store(5)
		osReadFile = func(p string) ([]byte, error) {
			switch p {
			case sysfsWakeAlarmPath:
				return []byte("1796968800\n"), nil
			case procInterruptsPath:
				return irqFixture(int(shortpush.Load())), nil
			default:
				return nil, os.ErrNotExist
			}
		}
		osWriteFile = func(p string, data []byte, perm os.FileMode) error {
			if p == powerStatePath && string(data) == "mem" {
				now = now.Add(5 * time.Minute)
				shortpush.Add(1) // Hardware power-button IRQ fired
			}
			return nil
		}

		tc := NewTrackerClient(srv.URL, "auto")
		tc.startLogSender(ctx)
		tc.runSleepLoop(ctx, cancel, true)
		tc.Wait()

		if atomic.LoadInt32(&interactiveReqs) == 0 {
			t.Errorf("real power-button IRQ wake must request interactive dashboard")
		}
		mu.Lock()
		joined := strings.Join(*logs, "\n")
		mu.Unlock()
		if !strings.Contains(joined, "Power-button wake after") {
			t.Errorf("expected Power-button wake log, got:\n%s", joined)
		}
	})

	// 3. Spurious wake exceeding spuriousWakeLimit exits cleanly without interactive session
	t.Run("spurious wake limit breaks out non-interactively", func(t *testing.T) {
		ctx, cancel := context.WithCancel(context.Background())
		defer cancel()
		var interactiveReqs int32
		srv, logs, mu := setupOffpeakServer(t, func(n int32, present string) {
			if present == "interactive" {
				atomic.AddInt32(&interactiveReqs, 1)
			}
			if n >= 2 {
				cancel()
			}
		})
		GetBatteryInfo = func() BatteryInfo { return BatteryInfo{Level: 60} }
		osCreate = tempFileCreate(t)
		checkNetworkFn = func(context.Context) bool { return true }

		now := time.Date(2026, 12, 11, 0, 0, 0, 0, time.UTC)
		wallNowFn = func() time.Time { return now }

		var suspendCalls int32
		osReadFile = func(p string) ([]byte, error) {
			switch p {
			case sysfsWakeAlarmPath:
				return []byte("1796968800\n"), nil
			case procInterruptsPath:
				return irqFixture(5), nil
			default:
				return nil, os.ErrNotExist
			}
		}
		osWriteFile = func(p string, data []byte, perm os.FileMode) error {
			if p == powerStatePath && string(data) == "mem" {
				atomic.AddInt32(&suspendCalls, 1)
				now = now.Add(5 * time.Minute)
			}
			return nil
		}

		tc := NewTrackerClient(srv.URL, "auto")
		tc.startLogSender(ctx)
		tc.runSleepLoop(ctx, cancel, true)
		tc.Wait()

		// spuriousWakeLimit=2 -> 3rd spurious wake breaks out without interactive session
		if atomic.LoadInt32(&suspendCalls) != 3 {
			t.Errorf("suspend calls = %d, want 3 (2 re-suspends + cap break)", suspendCalls)
		}
		if atomic.LoadInt32(&interactiveReqs) != 0 {
			t.Errorf("capped spurious wakes must not enter interactive session, got %d", interactiveReqs)
		}
		mu.Lock()
		joined := strings.Join(*logs, "\n")
		mu.Unlock()
		if !strings.Contains(joined, "spurious=3") {
			t.Errorf("expected spurious=3 in wake log, got:\n%s", joined)
		}
	})
}

func TestOfflineSecondaryCPUs_BluetoothAndStopPowerListener(t *testing.T) {
	patchRuntime(t)

	// 1. Secondary CPU hotplug offline + restore (including OTA-inherited offline cpu2)
	online := map[string]string{
		"/sys/devices/system/cpu/cpu1/online": "1",
		"/sys/devices/system/cpu/cpu2/online": "0",
		"/sys/devices/system/cpu/cpu3/online": "1",
		"/sys/devices/system/cpu/cpu5/online": "bad",
	}
	writes := map[string]int{}
	globInputs = func(pattern string) ([]string, error) {
		return []string{
			"/sys/devices/system/cpu/cpu1/online",
			"/sys/devices/system/cpu/cpu2/online",
			"/sys/devices/system/cpu/cpu3/online",
			"/sys/devices/system/cpu/cpu4/online",
			"/sys/devices/system/cpu/cpu5/online",
		}, nil
	}
	osReadFile = func(p string) ([]byte, error) {
		if v, ok := online[p]; ok {
			return []byte(v + "\n"), nil
		}
		return nil, os.ErrNotExist
	}
	osWriteFile = func(p string, data []byte, perm os.FileMode) error {
		if strings.Contains(p, "cpu3") {
			return os.ErrPermission
		}
		writes[p]++
		online[p] = string(data)
		return nil
	}

	tc := NewTrackerClient("http://127.0.0.1:8000", "auto")
	tc.offlineSecondaryCPUs()
	if online["/sys/devices/system/cpu/cpu1/online"] != "0" {
		t.Fatalf("cpu1 online = %q, want 0", online["/sys/devices/system/cpu/cpu1/online"])
	}
	if writes["/sys/devices/system/cpu/cpu2/online"] != 0 {
		t.Errorf("cpu2 was already offline and should not be written during offlineSecondaryCPUs")
	}
	if len(tc.offlinedCPUs) != 2 {
		t.Fatalf("offlinedCPUs = %v, want [cpu1, cpu2]", tc.offlinedCPUs)
	}
	tc.restoreSecondaryCPUs()
	if online["/sys/devices/system/cpu/cpu1/online"] != "1" || online["/sys/devices/system/cpu/cpu2/online"] != "1" {
		t.Errorf("cpus online after restore = %v, want cpu1=1 and cpu2=1", online)
	}

	// 2. Bluetooth disable (skip when connected or already off, disable+restore when idle/on)
	var btState, btConnected string
	var setCalls []string
	origCtx := execCommandContext
	execCommandContext = func(ctx context.Context, name string, arg ...string) *exec.Cmd {
		if name == "lipc-get-prop" && len(arg) >= 2 {
			if arg[1] == "BTconnectedDevName" {
				return origCtx(ctx, "echo", btConnected)
			}
			if arg[1] == "BTstate" {
				return origCtx(ctx, "echo", btState)
			}
		}
		if name == "lipc-set-prop" {
			setCalls = append(setCalls, strings.Join(arg, " "))
		}
		return origCtx(ctx, "true")
	}
	defer func() { execCommandContext = origCtx }()

	// Connected device -> must NOT disable BT
	btConnected = "Speaker"
	btState = "1"
	tc.disableBluetooth()
	if len(setCalls) != 0 || tc.disabledBluetooth {
		t.Errorf("must not disable BT while peripheral connected: calls=%v", setCalls)
	}

	// Already off -> no-op
	btConnected = ""
	btState = "0"
	tc.disableBluetooth()
	if len(setCalls) != 0 || tc.disabledBluetooth {
		t.Errorf("must not disable BT when already off: calls=%v", setCalls)
	}

	// Idle & on -> disables with -s com.lab126.btfd BTenable 0:1 and restores 1:1
	btState = "1"
	tc.disableBluetooth()
	if len(setCalls) != 1 || setCalls[0] != "-s com.lab126.btfd BTenable 0:1" || !tc.disabledBluetooth {
		t.Fatalf("unexpected disableBluetooth calls=%v disabled=%v", setCalls, tc.disabledBluetooth)
	}
	tc.restoreBluetooth()
	if len(setCalls) != 2 || setCalls[1] != "-s com.lab126.btfd BTenable 1:1" || tc.disabledBluetooth {
		t.Fatalf("unexpected restoreBluetooth calls=%v disabled=%v", setCalls, tc.disabledBluetooth)
	}

	// 3. stopPowerListener cancels once and clears
	canceled := 0
	tc.powerListenerCancel = func() { canceled++ }
	tc.stopPowerListener()
	tc.stopPowerListener()
	if canceled != 1 {
		t.Errorf("stopPowerListener called cancel %d times, want 1", canceled)
	}
}
